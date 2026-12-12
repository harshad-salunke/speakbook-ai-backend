"""Inventory, invoices and the Business Health Guardian (the app's Stock, Bills and Health tabs).

Every route resolves the active business from auth (get_business). Numbers come from
services/inventory.py, calc.py and guardian.py (rule 1). Creating an invoice books the sale
(cash → sales register, credit → the customer's ledger) and takes the goods out of stock, in
one batch that Undo removes; nothing is sent to the customer on its own (rule 3).
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_ist
from app.agents import orchestrator as agents
from app.agents.base import AgentRequest
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business, Document, Person
from app.services import billing, documents, inventory, tools, turnctx
from app.services.calc import IST
from app.services.numbers import fmt_money
from app.services.sheets import SheetError
from app.services.sheets import http_status as sheet_status

router = APIRouter(prefix="/v1")


async def _c(db, biz, user):
    _, session = await turnctx.open_session(db, biz.id, "")
    return await turnctx.load(db, biz, user.id, {"surface": "app"}, session, source="app")


# ── inventory ─────────────────────────────────────────────────────────────────────────────
@router.get("/inventory")
async def inventory_list(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                         db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    items = await inventory.items(c)
    regs = inventory.stock_regs(c)
    s = inventory.summary(items)
    return {"items": items, "summary": {**s, "value_display": fmt_money(s["value"])},
            "registers": [{"id": r.id, "key": r.key, "title": c.title(r)} for r in regs]}


class StockIn(BaseModel):
    item: str = Field(..., min_length=1, max_length=120)
    qty: float = Field(0, ge=0, le=1_000_000)
    unit: str = Field("", max_length=20)
    price: float | None = Field(None, ge=0, le=10_000_000)
    mode: str = "add"  # add (stock came in) | remove (sold/used) | set (counted) | price (price only)
    register_id: str = ""


@router.post("/inventory")
async def inventory_save(body: StockIn, user: CurrentUser = Depends(get_current_user),
                         biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    regs = inventory.stock_regs(c)
    reg = next((r for r in regs if r.id == body.register_id), None) or (regs[0] if regs else None)
    if reg is None:
        raise HTTPException(422, "This business has no stock register. Add one by saying “naya register: stock”.")
    if body.mode not in ("add", "remove", "set", "price"):
        raise HTTPException(422, "Unknown mode")
    if body.mode == "price" and body.price is None:
        raise HTTPException(422, "Enter a price")
    if body.mode != "price" and body.qty <= 0 and body.mode != "set":
        raise HTTPException(422, "Enter a quantity")
    stock = await inventory.items(c)
    found = inventory.match(stock, body.item)
    name = found["name"] if found else body.item.strip()
    qty = -body.qty if body.mode == "remove" else (0.0 if body.mode == "price" else body.qty)
    values = {"item": name, "qty": qty, "unit": body.unit or (found["unit"] if found else "")}
    if body.mode == "set":
        values["set"] = True
    if body.price is not None:
        values["rate"] = body.price
    amount = round(abs(qty) * body.price, 2) if body.price and qty else 0.0
    await tools.save_entries(c, [{"register_id": reg.id, "amount": amount, "delta": 0, "values": values}])
    items = await inventory.items(c)
    return {"item": inventory.match(items, name), "summary": inventory.summary(items)}


# ── invoices ──────────────────────────────────────────────────────────────────────────────
class DraftIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)


@router.post("/invoices/draft")
async def invoice_draft(body: DraftIn, user: CurrentUser = Depends(get_current_user),
                        biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return await billing.draft(c, body.text)


class LineIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    qty: float = Field(1, gt=0, le=1_000_000)
    unit: str = Field("", max_length=20)
    price: float | None = Field(None, ge=0, le=10_000_000)


class InvoiceIn(BaseModel):
    customer: str = Field("", max_length=120)
    items: list[LineIn] = Field(..., min_length=1, max_length=100)
    payment: str = "cash"  # cash | upi | credit
    paid: float = Field(0, ge=0)  # part paid now on a credit bill


@router.post("/invoices")
async def invoice_create(body: InvoiceIn, user: CurrentUser = Depends(get_current_user),
                         biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if body.payment not in ("cash", "upi", "credit"):
        raise HTTPException(422, "Unknown payment type")
    c = await _c(db, biz, user)
    try:
        out = await tools.create_invoice(c, body.customer, [i.model_dump() for i in body.items],
                                         on_credit=body.payment == "credit", paid=body.paid, payment=body.payment)
    except SheetError as e:
        raise HTTPException(sheet_status(e), str(e)) from e
    if out.intent != "bill" or not out.document:
        raise HTTPException(422, out.speak_text or "Could not make the bill")
    await db.commit()
    return {"invoice": out.document, "card": out.card, "actions": out.actions, "speak_text": out.speak_text}


@router.get("/invoices")
async def invoice_list(limit: int = 50, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(Document).where(Document.business_id == biz.id,
                                                    Document.type.in_(("bill", "slip")))
                             .order_by(Document.created_at.desc()).limit(max(1, min(limit, 200))))).scalars().all()
    pids = {d.person_id for d in rows if d.person_id}
    names = {}
    if pids:
        names = {p.id: p.name for p in (await db.execute(select(Person).where(
            Person.business_id == biz.id, Person.id.in_(pids)))).scalars()}
    out = []
    today = now_ist().date()
    today_count, today_total = 0, 0.0
    for d in rows:
        data = d.data_json or {}
        gross = float(data.get("gross") if data.get("gross") is not None else d.total or 0)
        created = d.created_at if d.created_at.tzinfo else d.created_at.replace(tzinfo=IST)
        if created.astimezone(IST).date() == today:
            today_count += 1
            today_total += gross
        out.append({"id": d.id, "number": data.get("number") or "", "type": d.type,
                    "customer": names.get(d.person_id, ""), "person_id": d.person_id,
                    "gross": gross, "gross_display": fmt_money(gross), "due": d.total, "due_display": fmt_money(d.total),
                    "status": "credit" if (d.total or 0) > 0 else "paid", "items": len(data.get("items") or []),
                    "created_at": created.isoformat(), "url": documents.public_url(d.id)})
    return {"invoices": out, "today": {"count": today_count, "total": round(today_total, 2),
                                       "total_display": fmt_money(today_total)}}


# ── Business Health Guardian ──────────────────────────────────────────────────────────────
@router.get("/guardian")
async def guardian(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    out = await agents.route(db, biz, user.id, AgentRequest(intent="bi.guardian", agent="intelligence"))
    if not out["ok"]:
        raise HTTPException(422, out["error"])
    return out["data"]

