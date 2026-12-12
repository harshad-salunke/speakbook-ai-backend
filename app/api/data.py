"""Voice turns, entries, ledgers, people, calc, documents, export and notebook import."""

import io
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_ist
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business, Document, Entry, Import, Person
from app.services import ai, calc, documents, gemini, orchestrator, store, tools, turnctx
from app.services.calc import IST
from app.services.numbers import fmt_money, fmt_num

log = logging.getLogger("speakbook")
router = APIRouter(prefix="/v1")
public = APIRouter()


async def _ctx(db, biz, user, context=None, session_id="", source="app"):
    sid, session = await turnctx.open_session(db, biz.id, session_id)
    return sid, await turnctx.load(db, biz, user.id, context, session, source=source)


# ── voice turn ────────────────────────────────────────────────────────────────────────────
class TurnIn(BaseModel):
    transcript: str = Field("", max_length=2000)  # a spoken sentence; far longer is abuse
    session_id: str = Field("", max_length=64)
    context: dict = {}
    action: str = ""  # confirm | cancel | undo | option | skill | query
    value: str = ""
    confidence: float | None = None


@router.post("/turn")
async def turn(body: TurnIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
               db: AsyncSession = Depends(get_db)):
    return await orchestrator.handle_turn(db, biz, user.id, body.model_dump())


# ── entries ───────────────────────────────────────────────────────────────────────────────
class EntryIn(BaseModel):
    register_key: str = ""
    register_id: str = ""
    person: str = ""
    amount: float = 0.0
    delta: float = 0.0
    values: dict = {}
    occurred_at: datetime | None = None
    source: str = "voice"
    client_id: str = ""  # offline queue id, makes sync idempotent


class EntriesIn(BaseModel):
    entries: list[EntryIn]


@router.post("/entries")
async def add_entries(body: EntriesIn, user: CurrentUser = Depends(get_current_user),
                      biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Entries already confirmed on the device (offline queue sync, manual edits)."""
    _, c = await _ctx(db, biz, user)
    saved = []
    batch = store.new_batch()
    for e in body.entries:
        reg = c.reg_by_id(e.register_id) if e.register_id else c.reg(e.register_key)
        if reg is None:
            continue
        if e.client_id:
            dup = (await db.execute(select(Entry).where(Entry.business_id == biz.id)
                                    .order_by(Entry.created_at.desc()).limit(200))).scalars()
            if any((x.values_json or {}).get("client_id") == e.client_id for x in dup):
                continue
        person = await store.get_or_create_person(db, biz, e.person, c.people) if e.person else None
        values = {**e.values, "batch": batch, **({"client_id": e.client_id} if e.client_id else {})}
        site_id = await store.own_site_id(db, biz.id, values.get("site_id"))
        if values.get("site_id") and not site_id:
            values = {k: v for k, v in values.items() if k not in ("site_id", "site")}
        row = Entry(business_id=biz.id, register_id=reg.id, person_id=person.id if person else None, site_id=site_id,
                    values_json=values, amount=e.amount, delta=e.delta, source=e.source, created_by=user.id,
                    occurred_at=e.occurred_at or now_ist())
        db.add(row)
        saved.append((row, reg, person))
    await db.commit()
    return {"entries": [store.entry_json(r, c.reg_models.get(r.register_id), p) for r, _, p in saved]}


@router.delete("/entries/last")
async def undo_last(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    victims = await store.undo_last_batch(db, biz)
    return {"undone": [v.id for v in victims]}


@router.delete("/entries/{entry_id}")
async def delete_entry(entry_id: str, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    e = await db.get(Entry, entry_id)
    if e is None or e.business_id != biz.id:
        raise HTTPException(404, "Entry not found")
    e.deleted_at = now_ist()
    await db.commit()
    return {"deleted": entry_id}


class EntryPatch(BaseModel):
    amount: float | None = None
    delta: float | None = None
    values: dict | None = None


@router.put("/entries/{entry_id}")
async def edit_entry(entry_id: str, body: EntryPatch, biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    e = await db.get(Entry, entry_id)
    if e is None or e.business_id != biz.id:
        raise HTTPException(404, "Entry not found")
    if body.amount is not None:
        if e.delta and e.amount:
            e.delta = body.amount if e.delta > 0 else -body.amount
        e.amount = body.amount
    if body.delta is not None:
        e.delta = body.delta
    if body.values is not None:
        e.values_json = {**(e.values_json or {}), **body.values}
    await db.commit()
    return {"id": e.id, "amount": e.amount, "delta": e.delta, "values": e.values_json}


@router.get("/registers/{reg_id}/entries")
async def ledger(reg_id: str, period: str = "all", person_id: str = "", user: CurrentUser = Depends(get_current_user),
                 biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Ledger view: rows grouped by day, totals pinned at the bottom."""
    _, c = await _ctx(db, biz, user)
    reg = c.reg_by_id(reg_id)
    if reg is None:
        raise HTTPException(404, "Register not found")
    start, end = calc.period_range(period if period in ("today", "yesterday", "week", "month") else "all")
    rows = await store.entries(db, biz.id, [reg_id], person_id=person_id or None, start=start, end=end)
    dicts = [store.as_dict(e) for e in rows]
    days: dict[str, list] = {}
    for e in rows:
        d = store.as_dict(e)["occurred_at"].astimezone(IST).strftime("%Y-%m-%d")
        line = tools.readback_line(c, {"register_id": e.register_id,
                                       "person": (c.person_by_id(e.person_id) or Person(name="")).name or None,
                                       "amount": e.amount, "delta": e.delta, "values": e.values_json})
        days.setdefault(d, []).append({**store.entry_json(e, c.reg_models.get(e.register_id), c.person_by_id(e.person_id)),
                                       "line": line})
    totals: dict = {"count": len(rows)}
    if reg.kind == "ledger":
        bal = calc.balance(dicts)
        totals.update(value=fmt_money(bal.value), working=bal.working)
    elif reg.kind in ("money", "order"):
        totals.update(value=fmt_money(calc.total(dicts).value))
    elif reg.kind == "collection":
        totals.update(value=f"{fmt_num(calc.total(dicts, 'litres').value)} L · {fmt_money(calc.total(dicts).value)}")
    elif reg.kind == "attendance":
        totals.update(value=fmt_num(calc.person_days(dicts)))
    elif reg.kind == "quantity":
        levels = calc.stock_levels(dicts)
        totals.update(levels={k: {"qty": v["qty"], "unit": v["unit"]} for k, v in levels.items()})
    people_ids = {e.person_id for e in rows if e.person_id}
    return {"register": {"id": reg.id, "key": reg.key, "kind": reg.kind, "title": c.title(reg),
                         "settings": reg.settings, "fields": reg.spec.get("fields", [])},
            "days": [{"date": d, "entries": v} for d, v in sorted(days.items(), reverse=True)],
            "totals": totals,
            "people": [{"id": p.id, "name": p.name} for p in c.people if p.id in people_ids]}


# ── people ────────────────────────────────────────────────────────────────────────────────
@router.get("/people")
async def people(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                 db: AsyncSession = Depends(get_db)):
    _, c = await _ctx(db, biz, user)
    bals = dict((p.id, v) for p, v in await tools.balances(c))
    return {"people": [{"id": p.id, "name": p.name, "phone": p.phone, "whatsapp": p.whatsapp,
                        "preferred_language": p.preferred_language, "aliases": p.aliases,
                        "balance": bals.get(p.id, 0.0)} for p in c.people]}


@router.get("/people/{person_id}")
async def person_page(person_id: str, user: CurrentUser = Depends(get_current_user),
                      biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    _, c = await _ctx(db, biz, user)
    p = c.person_by_id(person_id)
    if p is None:
        raise HTTPException(404, "Person not found")
    rows = await store.entries(db, biz.id, person_id=p.id, limit=200)
    bal = calc.balance([store.as_dict(e) for e in rows])
    timeline = []
    for e in rows:
        line = tools.readback_line(c, {"register_id": e.register_id, "person": None, "amount": e.amount,
                                       "delta": e.delta, "values": e.values_json})
        timeline.append({**store.entry_json(e, c.reg_models.get(e.register_id), p), "line": line})
    rlang = c.recipient_lang(p)
    from app.services.messages import say
    from app.services.lang import pack
    reminder = say("reply_reminder", rlang, greeting=pack(rlang.split("_")[0]).reply_greeting,
                   name=p.name.split()[0], amount=fmt_money(bal.value)) if bal.value > 0 else ""
    return {"person": {"id": p.id, "name": p.name, "phone": p.phone, "whatsapp": p.whatsapp,
                       "preferred_language": p.preferred_language, "aliases": p.aliases, "notes": p.notes,
                       "credit_limit": p.credit_limit},
            "balance": bal.value, "balance_text": fmt_money(abs(bal.value)), "working": bal.working,
            "timeline": timeline, "reminder_text": reminder,
            "reminder_actions": tools.send_actions(c, p, reminder) if reminder else []}


class PersonPatch(BaseModel):
    name: str | None = None
    phone: str | None = None
    whatsapp: str | None = None
    preferred_language: str | None = None
    aliases: list[str] | None = None
    notes: str | None = None
    role: str | None = None  # contact type: customer | supplier | client | worker | farmer | buyer
    credit_limit: float | None = Field(None, ge=0)  # 0 removes the limit


@router.put("/people/{person_id}")
async def update_person(person_id: str, body: PersonPatch, biz: Business = Depends(get_business),
                        db: AsyncSession = Depends(get_db)):
    p = await db.get(Person, person_id)
    if p is None or p.business_id != biz.id:
        raise HTTPException(404, "Person not found")
    from app.services.config import PERSON_ROLES

    if body.role is not None and body.role not in PERSON_ROLES:
        raise HTTPException(422, "Unknown role")
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(p, k, (v or None) if k == "credit_limit" else v)
    await db.commit()
    return {"id": p.id, "name": p.name, "phone": p.phone, "whatsapp": p.whatsapp,
            "preferred_language": p.preferred_language, "role": p.role or "", "credit_limit": p.credit_limit}


# ── calc ──────────────────────────────────────────────────────────────────────────────────
class CalcIn(BaseModel):
    kind: str  # balance | totals | wages | days
    person_id: str = ""
    register_id: str = ""
    period: str = "month"
    rate: float = 0.0
    rate_type: str = "day"


@router.post("/calc")
async def calc_endpoint(body: CalcIn, user: CurrentUser = Depends(get_current_user),
                        biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    start, end = calc.period_range(body.period)
    rows = [store.as_dict(e) for e in await store.entries(db, biz.id, [body.register_id] if body.register_id else None,
                                                          person_id=body.person_id or None, start=start, end=end)]
    if body.kind == "balance":
        r = calc.balance(rows)
    elif body.kind == "wages":
        r = calc.labour_wage(rows, body.rate, body.rate_type)
    elif body.kind == "days":
        r = calc.Result(calc.person_days(rows))
    else:
        r = calc.total(rows)
    return {"value": r.value, "working": r.working, "lines": r.lines, "formatted": fmt_money(r.value)}


# ── documents ─────────────────────────────────────────────────────────────────────────────
class DocIn(BaseModel):
    type: str  # bill | statement | labour_bill
    person_id: str = ""
    person: str = ""
    items: list[dict] = []
    paid: float = 0.0
    period: str = "month"


@router.post("/documents")
async def make_doc(body: DocIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    sid, c = await _ctx(db, biz, user)
    name = body.person or ((c.person_by_id(body.person_id) or Person(name="")).name if body.person_id else "")
    if body.type == "bill":
        out = await tools.make_bill(c, name or None, False, body.items, body.paid, {"settled": True})
    elif body.type == "labour_bill":
        out = await tools.labour_bill(c, name or None, False, body.period, None, {"everyone": not name})
    else:
        out = await tools.statement(c, name or None, False, body.period, None)
    if c.session.get("pending"):  # a follow-up ("price?") continues in the voice session
        await turnctx.save_session(db, biz.id, sid, c.session)
        await db.commit()
    return out.to_json(sid, c.lang)


@router.get("/documents/{doc_id}")
async def get_doc(doc_id: str, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    doc_id = doc_id.removesuffix(".pdf").removesuffix(".html")
    doc = await db.get(Document, doc_id)
    if doc is None or doc.business_id != biz.id:
        raise HTTPException(404, "Document not found")
    data, mime = await documents.load(doc.storage_path)
    return Response(data, media_type=mime)


@public.get("/d/{token}")
async def public_doc(token: str, db: AsyncSession = Depends(get_db)):
    """Short secure link carried in WhatsApp messages."""
    doc_id = documents.verify(token)
    doc = await db.get(Document, doc_id) if doc_id else None
    if doc is None:
        return HTMLResponse("<h3>Link expired</h3>", status_code=404)
    data, mime = await documents.load(doc.storage_path)
    return Response(data, media_type=mime, headers={"Content-Disposition": f'inline; filename="{doc.type}.{"pdf" if "pdf" in mime else "html"}"'})


@router.get("/export.xlsx")
async def export_xlsx(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    from openpyxl import Workbook

    _, c = await _ctx(db, biz, user)
    wb = Workbook()
    wb.remove(wb.active)
    rows = await store.entries(db, biz.id)
    for reg in c.regs:
        ws = wb.create_sheet(c.title(reg)[:28] or reg.key)
        field_keys = [f["key"] for f in reg.spec.get("fields", []) if f["key"] != "amount"]
        ws.append(["Date", "Person", "Amount", "Balance effect", *field_keys])
        for e in rows:
            if e.register_id != reg.id:
                continue
            v = e.values_json or {}
            p = c.person_by_id(e.person_id)
            ws.append([store.as_dict(e)["occurred_at"].astimezone(IST).strftime("%Y-%m-%d %H:%M"),
                       p.name if p else "", e.amount, e.delta, *[v.get(k, "") for k in field_keys]])
    ws = wb.create_sheet("People")
    ws.append(["Name", "Phone", "Balance"])
    bals = dict((p.id, v) for p, v in await tools.balances(c))
    for p in c.people:
        ws.append([p.name, p.phone, bals.get(p.id, 0.0)])
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="speakbook-export.xlsx"'})


# ── notebook import ───────────────────────────────────────────────────────────────────────
@router.post("/import/notebook")
async def import_notebook(image: UploadFile = File(...), register: str = Form(""),
                          user: CurrentUser = Depends(get_current_user),
                          biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Old register pages (photo or PDF) -> entries to review. `register`: the register the owner chose
    (Notebooks tab upload); every row goes there. Without it each row goes where the AI read it belongs."""
    data = await image.read(12 * 1024 * 1024 + 1)  # never buffer more than the limit
    if len(data) > 12 * 1024 * 1024:
        raise HTTPException(413, "Photo too large")
    _, c = await _ctx(db, biz, user)
    try:
        rows = await ai.notebook_rows(data, image.content_type or "image/jpeg", biz.persona,
                                      [r.key for r in c.regs])
    except gemini.AiKeyNotSet:
        raise HTTPException(503, "AI key not set")
    except gemini.GeminiError:
        raise HTTPException(502, "Could not read the photo, try again")
    chosen = c.reg(register) if register else None
    default_reg = chosen or (next(iter(c.kinds("ledger")), None) or (c.regs[0] if c.regs else None))
    clean = []
    for i, r in enumerate(rows):
        reg = chosen or c.reg(str(r.get("register") or "")) or default_reg
        amount = r.get("amount")
        try:
            amount = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount = None
        clean.append({"index": i, "name": str(r.get("name") or "").strip(), "amount": amount,
                      "values": r.get("values") if isinstance(r.get("values"), dict) else {},
                      "register_key": reg.key if reg else "", "confidence": float(r.get("confidence") or 0.5),
                      "raw": str(r.get("raw") or "")[:120],
                      "uncertain": float(r.get("confidence") or 0.5) < 0.7})
    imp = Import(business_id=biz.id, rows_json=clean, status="review")
    db.add(imp)
    await db.commit()
    names = ", ".join(f"{r['name']} {fmt_money(r['amount'])}" for r in clean[:5] if r["amount"])
    return {"id": imp.id, "rows": clean, "summary": names,
            "uncertain": [r for r in clean if r["uncertain"]]}


class ImportConfirm(BaseModel):
    rows: list[dict]


@router.post("/import/{import_id}/confirm")
async def import_confirm(import_id: str, body: ImportConfirm, user: CurrentUser = Depends(get_current_user),
                         biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    imp = await db.get(Import, import_id)
    if imp is None or imp.business_id != biz.id:
        raise HTTPException(404, "Import not found")
    _, c = await _ctx(db, biz, user, source="import")
    items = []
    for r in body.rows:
        reg = c.reg(r.get("register_key") or "")
        if reg is None or not r.get("name"):
            continue
        amount = float(r.get("amount") or 0)
        values = {k: v for k, v in (r.get("values") or {}).items() if isinstance(v, (int, float, str))}
        if reg.kind == "ledger":
            items.append({"register_id": reg.id, "person": r["name"], "amount": amount, "delta": amount,
                          "values": {"flow": "credit", "note": "opening balance"}})
        elif reg.kind in ("measure", "collection", "attendance", "order"):
            items.append({"register_id": reg.id, "person": r["name"], "amount": amount, "delta": 0.0,
                          "values": values})
        else:
            items.append({"register_id": reg.id, "person": None, "amount": amount, "delta": 0.0,
                          "values": {**values, "note": r["name"], "item": values.get("item") or r["name"]}})
    out = await tools.save_entries(c, items)
    imp.status = "imported"
    imp.rows_json = body.rows
    await db.commit()
    return {"imported": len(out.entries), "entries": out.entries}
