"""Finale routes: capabilities, scan + purchases, stock ledger, sites, the bill agent's
documents, Home insights, Sarkari Yojana, Paisa, payments inbox, reminders, notifications, jobs.

Every route takes the business from auth (get_business) and every query is scoped to it.
Numbers come from calc via the services; nothing here moves money or sends a message.
"""

import hmac
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business, Reminder
from app.services import (docflow, finance, insights_engine, inventory, ledger, profiles, scan, schemes, store,
                          tools, turnctx)
# Language-pack aware (config.text_in, D44): hi / mr / en as written, the other 20 languages from the
# reviewed business-term packs, so a Tamil owner's business tab reads Tamil, not English.
from app.services.analytics import title_in
from app.services.numbers import fmt_money
from app.services.sheets import NotFound, SheetError

settings = get_settings()
router = APIRouter(prefix="/v1")


async def _c(db, biz, user, source: str = "app"):
    _, session = await turnctx.open_session(db, biz.id, "")
    return await turnctx.load(db, biz, user.id, {"surface": "app"}, session, source=source)


def _err(e: Exception):
    from app.services.sheets import http_status

    raise HTTPException(http_status(e), str(e)) from e  # 404 for NotFound (rule 2), else 422


# ── capabilities (drives tabs, tiles, bubble actions) ─────────────────────────────────────
@router.get("/capabilities")
async def capabilities(biz: Business = Depends(get_business)):
    p = profiles.of(biz)
    lang = (biz.languages or ["hi"])[0]
    tab = p.get("business_tab") or {}
    return {"persona": biz.persona, "focus": profiles.is_focus(biz.persona), "capabilities": p["capabilities"],
            "business_tab": {**tab, "title": title_in(tab.get("label") or {"en": ""}, lang)} if tab else None,
            "words": {k: title_in(v, lang) for k, v in (p.get("words") or {}).items()},
            "people_roles": p.get("people_roles") or ["customer"], "doc_kinds": p.get("doc_kinds") or [],
            "default_doc": p.get("default_doc"), "units": sorted(profiles.units()),
            "examples": (p.get("examples") or {}).get(lang) or (p.get("examples") or {}).get("hi") or [],
            "rate_card": p.get("rate_card") or {}, "rate_chart": p.get("rate_chart") or []}


# ── bill design (U5, D43) ─────────────────────────────────────────────────────────────────
class BrandingIn(BaseModel):
    show_speakbook_footer: bool | None = None
    footer_note: str | None = Field(None, max_length=120)
    color: str | None = Field(None, max_length=10)  # a palette name or #RRGGBB, readable (contrast ≥ 4.5)
    gstin: str | None = Field(None, max_length=15)  # opt-in GST bills; "" removes it
    layout: str | None = None  # classic (default, today's look) | modern | minimal | compact | thermal
    font: str | None = None  # sans (default, today's look) | serif
    design_id: str | None = Field(None, max_length=20)  # make this saved design the default; "" = none


@router.get("/branding")
async def get_branding(biz: Business = Depends(get_business)):
    return {"branding": docflow.branding(biz)}


@router.get("/branding/templates")
async def bill_templates(biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Bills › Bill designs: the built-in layouts (gallery order), the owner's saved designs and which
    one new bills use now (the default). `version` changes whenever a preview would look different
    (business details, bill design, language, type, latest bill), so the app can keep previews."""
    import hashlib
    import json

    from sqlalchemy import select

    from app.models import Document
    from app.services import documents

    b = docflow.branding(biz)
    latest = (await db.execute(select(Document.id, Document.updated_at).where(Document.business_id == biz.id)
                               .order_by(Document.created_at.desc()).limit(1))).first()
    version = hashlib.sha1(json.dumps([
        biz.name, biz.city, biz.state, biz.phone, biz.upi_id, biz.languages, biz.persona, b,
        [str(x) for x in latest] if latest else None, documents._TEMPLATE, documents.LAYOUTS, documents.FONTS,
    ], sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"version": version, "layouts": list(documents.LAYOUT_ORDER), "fonts": list(documents.FONTS), "colors": list(documents.PALETTE),
            "designs": [{**{k: v for k, v in docflow.design_look(d).items() if k != "logo_path"}, "id": d["id"],
                         "name": d.get("name", ""), "has_logo": bool(d.get("logo_path"))} for d in b.get("designs") or []],
            "has_logo": bool(b.get("logo_path")), "default": {"layout": b.get("layout") or "classic",
                                                           "color": b.get("color") or "turmeric",
                                                           "font": b.get("font") or "sans",
                                                           "design_id": b.get("design_id") or ""}}


class DesignIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    layout: str = "classic"
    color: str = Field("turmeric", max_length=10)
    font: str = "sans"
    footer_note: str | None = Field(None, max_length=120)  # None = the business's current note
    show_speakbook_footer: bool | None = None  # None = the business's current switch
    keep_logo: bool = False  # editing a saved design without touching the logo: it keeps its own logo
    make_default: bool = False


async def _save_branding(db, biz, b: dict) -> dict:
    biz.profile_json = {**(biz.profile_json or {}), "branding": b}
    await db.commit()
    return {"branding": b}


@router.post("/branding/designs")
async def design_add(body: DesignIn, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    try:
        b = docflow.save_design(docflow.branding(biz), body.name, body.model_dump())
        if body.make_default:
            b = docflow.use_design(b, b["designs"][-1]["id"])
    except SheetError as e:
        _err(e)
    return await _save_branding(db, biz, b)


@router.put("/branding/designs/{design_id}")
async def design_update(design_id: str, body: DesignIn, biz: Business = Depends(get_business),
                        db: AsyncSession = Depends(get_db)):
    try:
        b = docflow.save_design(docflow.branding(biz), body.name, body.model_dump(), design_id)
        if body.make_default or b.get("design_id") == design_id:
            b = docflow.use_design(b, design_id)
    except SheetError as e:
        _err(e)
    return await _save_branding(db, biz, b)


@router.delete("/branding/designs/{design_id}")
async def design_delete(design_id: str, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Bills already made keep their look (each keeps its own snapshot); new bills keep the business's
    current layout / colour even when the deleted design was the default."""
    try:
        b = docflow.delete_design(docflow.branding(biz), design_id)
    except SheetError as e:
        _err(e)
    return await _save_branding(db, biz, b)


class PreviewIn(BaseModel):
    layout: str | None = None
    color: str | None = Field(None, max_length=10)
    font: str | None = None
    footer_note: str | None = Field(None, max_length=120)
    show_speakbook_footer: bool | None = None
    design_id: str | None = Field(None, max_length=20)  # show this saved design's logo


@router.post("/branding/preview")
async def design_preview(body: PreviewIn, user: CurrentUser = Depends(get_current_user),
                         biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """A sample bill in a design that is not saved yet, made by the same renderer as every bill (so what
    the owner sees is what the customer gets). Lines: the business's latest bill, else two sample lines.
    Nothing is saved."""
    from fastapi.responses import Response

    from app.models import Document
    from app.services import calc, documents
    from app.services.pdf_words import pdf_lang
    from sqlalchemy import select

    style = body.model_dump(exclude_none=True)
    design_id = style.pop("design_id", None)
    b = docflow.branding(biz)
    try:
        docflow.check_style(style)
        if design_id:
            d = next((x for x in b.get("designs") or [] if x.get("id") == design_id), None)
            if d is None:
                raise NotFound("Design not found")
            b = {**b, "logo_path": d.get("logo_path") or ""}
    except SheetError as e:
        _err(e)
    c = await _c(db, biz, user)
    b = {**b, **style}
    lang = pdf_lang(c.lang)
    last = (await db.execute(select(Document).where(Document.business_id == biz.id, Document.lines_json.is_not(None))
                             .order_by(Document.created_at.desc()).limit(5))).scalars().all()
    lines = next(([{"name": l.get("name", ""), "qty": float(l.get("qty") or 1), "unit": l.get("unit") or "",
                    "rate": float(l.get("rate") or 0)} for l in d.lines_json[:6] if l.get("name")]
                  for d in last if d.lines_json), None)
    if not lines:
        item = documents._l(documents.LABELS["item"], lang)
        lines = [{"name": f"{item} 1", "qty": 2, "unit": "", "rate": 150}, {"name": f"{item} 2", "qty": 1, "unit": "", "rate": 240}]
    res = calc.doc_totals(lines, 0, 0, 0)
    s = res.lines[-1]
    headers, rows = documents.bill_table([{**l, "price": l["rate"]} for l in res.lines if "name" in l], lang)
    logo = await documents.logo_data_uri(b["logo_path"]) if b.get("logo_path") else ""
    html = documents.render_html(docflow.default_kind(c), lang, c.rtl, {
        "name": biz.name, "city": biz.city, "state": biz.state, "phone": biz.phone, "upi_id": biz.upi_id},
        word_sample(lang), "", headers, rows, s["gross"], 0.0, s["due"], res.working, number="INV-0000",
        logo=logo, **docflow.style_args(b))
    data, mime = documents.as_file(html)
    return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store"})


def word_sample(lang: str) -> str:
    from app.services.messages import word

    return word({"hi": "ग्राहक (नमूना)", "mr": "ग्राहक (नमुना)", "en": "Customer (sample)"}, lang)


@router.put("/branding")
async def put_branding(body: BrandingIn, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Settings › Bill design. Applies to new and draft bills; final bills keep their snapshot."""
    from app.services import documents

    if body.layout is not None and body.layout not in documents.LAYOUTS:
        raise HTTPException(422, "Unknown layout")
    if body.font is not None and body.font not in documents.FONTS:
        raise HTTPException(422, "Unknown font")
    if body.gstin is not None:
        body.gstin = body.gstin.strip().upper()
    if body.gstin and not docflow.valid_gstin(body.gstin):
        raise HTTPException(422, "This GSTIN does not look right: 15 characters, starting with your state code")
    if body.color is not None and not documents.valid_color(body.color):
        raise HTTPException(422, "Pick a colour from the list, or a darker / lighter one that text can be read on")
    cur = docflow.branding(biz)
    design_id = body.design_id
    cur.update({k: v for k, v in body.model_dump(exclude_none=True).items() if k != "design_id"})
    if design_id:  # a saved design becomes the default: its layout / colour / font are copied in
        try:
            cur = docflow.use_design(cur, design_id)
        except SheetError as e:
            _err(e)
    elif design_id == "":
        cur.pop("design_id", None)
    biz.profile_json = {**(biz.profile_json or {}), "branding": docflow.tidy_default(cur)}
    await db.commit()
    return {"branding": cur}


@router.post("/branding/logo")
async def put_logo(file: UploadFile = File(...), biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Bill design logo: PNG or JPEG up to 200 KB. A new file each time, so bills already final keep
    the logo of their branding snapshot."""
    import uuid as _uuid

    from app.services import documents

    data = await file.read(documents.LOGO_MAX + 1)
    if len(data) > documents.LOGO_MAX:
        raise HTTPException(413, "The logo is too big (200 KB at most)")
    kind = documents.logo_kind(data)
    if kind is None:
        raise HTTPException(422, "Use a PNG or JPEG picture")
    path = await documents.store_bytes(f"logo-{biz.id}-{_uuid.uuid4().hex[:8]}.{kind[0]}", data, kind[1])
    cur = docflow.tidy_default({**docflow.branding(biz), "logo_path": path})
    biz.profile_json = {**(biz.profile_json or {}), "branding": cur}
    await db.commit()
    return {"branding": cur}


@router.delete("/branding/logo")
async def delete_logo(biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    cur = docflow.tidy_default({k: v for k, v in docflow.branding(biz).items() if k != "logo_path"})
    biz.profile_json = {**(biz.profile_json or {}), "branding": cur}
    await db.commit()
    return {"branding": cur}


# ── scan / upload / screen read ───────────────────────────────────────────────────────────
@router.post("/scan")
async def scan_upload(file: UploadFile = File(...), source: str = Form("upload"),
                      user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    data = await file.read(scan.MAX_BYTES + 1)
    c = await _c(db, biz, user)
    try:
        s = await scan.save_upload(c, data, file.content_type or "image/jpeg",
                                   source if source in ("upload", "share", "bubble") else "upload")
    except SheetError as e:
        _err(e)
    ext = await scan.extract(c, s)
    review = await scan.review(c, ext, s.image_hash) if ext["doc_type"] in ("supplier_bill", "other") else None
    await db.commit()
    return {"scan_id": s.id, "extraction": ext, "review": review}


class TextScan(BaseModel):
    text: str = Field(..., min_length=1, max_length=6000)


@router.post("/scan/text")
async def scan_text(body: TextScan, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    ext = await scan.extract(c, None, body.text)
    review = await scan.review(c, ext) if ext["doc_type"] == "supplier_bill" else None
    return {"extraction": ext, "review": review}


@router.get("/scan/{scan_id}")
async def scan_get(scan_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    from app.models import Scan

    s = await db.get(Scan, scan_id)
    if s is None or s.business_id != biz.id:
        raise HTTPException(404, "Scan not found")
    c = await _c(db, biz, user)
    ext = s.extraction_json or {}
    return {"scan_id": s.id, "extraction": ext, "review": await scan.review(c, ext, s.image_hash) if ext else None}


class PurchaseIn(BaseModel):
    scan_id: str = ""
    supplier: str = Field("", max_length=120)
    bill_no: str = Field("", max_length=60)
    bill_date: str = Field("", max_length=10)
    site_id: str = ""
    site_name: str = Field("", max_length=120)
    lines: list[dict] = Field(..., min_length=1, max_length=200)
    bill_total: float | None = None
    paid: bool | None = None
    paid_amount: float = Field(0, ge=0)
    allow_duplicate: bool = False


@router.post("/purchases")
async def purchase_confirm(body: PurchaseIn, user: CurrentUser = Depends(get_current_user),
                           biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user, source="app")
    try:
        return await scan.confirm_purchase(c, body.model_dump())
    except SheetError as e:
        _err(e)


@router.get("/purchases")
async def purchase_list(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                        db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return {"purchases": await scan.purchases(c)}


@router.post("/purchases/{purchase_id}/undo")
async def purchase_undo(purchase_id: str, user: CurrentUser = Depends(get_current_user),
                        biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        return await scan.undo_purchase(c, purchase_id)
    except SheetError as e:
        _err(e)


# ── stock ledger ──────────────────────────────────────────────────────────────────────────
@router.get("/stock")
async def stock(site_id: str = "", user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    items = await ledger.levels(c, site_id=site_id or None) if ledger.stock_regs(c) else []
    await db.commit()
    s = ledger.summary(items)
    return {"items": items, "summary": {**s, "value_display": fmt_money(s["value"])}}


class AdjustIn(BaseModel):
    item: str = Field(..., min_length=1, max_length=120)
    set_to: float | None = Field(None, ge=-1_000_000, le=1_000_000)
    delta: float | None = Field(None, ge=-1_000_000, le=1_000_000)
    unit: str = Field("", max_length=20)
    reason: str = Field("", max_length=120)
    site_id: str = ""


@router.post("/stock/adjust")
async def stock_adjust(body: AdjustIn, user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if body.set_to is None and not body.delta:
        raise HTTPException(422, "Give set_to or delta")
    c = await _c(db, biz, user)
    try:
        out = await ledger.adjust(c, body.item, body.set_to, body.delta, body.unit, body.reason, body.site_id or None)
    except ValueError as e:
        _err(e)
    await db.commit()
    return {"item": out["item"]}


class MinIn(BaseModel):
    item: str = Field(..., min_length=1, max_length=120)
    min_qty: float = Field(..., ge=0, le=1_000_000)


@router.post("/stock/min")
async def stock_min(body: MinIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    await ledger.sync(c)
    it = await ledger.set_min(c, body.item, body.min_qty)
    if it is None:
        raise HTTPException(404, "Item not found")
    return {"id": it.id, "min_qty": it.min_qty}


@router.get("/stock/{item_id}/movements")
async def stock_moves(item_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    out = await ledger.history(c, item_id)
    if not out:
        raise HTTPException(404, "Item not found")
    await db.commit()
    return out


# ── sites (contractor) ────────────────────────────────────────────────────────────────────
class SiteIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    client: str = Field("", max_length=120)


class SitePatch(BaseModel):
    budget: float | None = Field(None, ge=0, le=1_000_000_000)


@router.put("/sites/{site_id}")
async def site_update(site_id: str, body: SitePatch, biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    from app.models import Site

    s = await db.get(Site, site_id)
    if s is None or s.business_id != biz.id:
        raise HTTPException(404, "Site not found")
    s.budget = body.budget
    await db.commit()
    return {"id": s.id, "name": s.name, "budget": s.budget}


@router.get("/sites")
async def sites(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    out = []
    for s in await ledger.all_sites(c):
        out.append({"id": s.id, "name": s.name, "status": s.status, "client_person_id": s.client_person_id,
                    "budget": s.budget,
                    "client": (c.person_by_id(s.client_person_id).name if c.person_by_id(s.client_person_id) else "")})
    return {"sites": out}


@router.post("/sites")
async def site_add(body: SiteIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    if not profiles.can(biz, "sites"):
        raise HTTPException(422, "Sites are for contractors")
    c = await _c(db, biz, user)
    s = await ledger.get_or_create_site(c, body.name)
    if body.client:
        p = await store.get_or_create_person(db, biz, body.client, c.people)
        p.role = p.role or "client"
        s.client_person_id = p.id
    await db.commit()
    return {"id": s.id, "name": s.name}


@router.get("/sites/{site_id}")
async def site_page(site_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    from app.models import Site
    from app.services import calc

    s = await db.get(Site, site_id)
    if s is None or s.business_id != biz.id:
        raise HTTPException(404, "Site not found")
    c = await _c(db, biz, user)
    stock_items = await ledger.levels(c, site_id=s.id)
    start, end = calc.period_range("week")
    att = next(iter(c.kinds("attendance")), None)
    labour_rows = []
    if att:
        rows = await store.entries(db, biz.id, [att.id], start=start, end=end)
        labour_rows = [store.entry_json(e, c.reg_models.get(e.register_id), c.person_by_id(e.person_id))
                       for e in rows if (e.values_json or {}).get("site_id") == s.id]
    exp = c.reg("expenses")
    expenses = []
    if exp:
        expenses = [store.entry_json(e, c.reg_models.get(e.register_id), None)
                    for e in await store.entries(db, biz.id, [exp.id]) if (e.values_json or {}).get("site_id") == s.id]
    docs = [d for d in await docflow.list_docs(c, 100) if d.get("kind") in ("client_bill", "quotation", "labour_bill")]
    await db.commit()
    return {"site": {"id": s.id, "name": s.name, "status": s.status}, "stock": stock_items,
            "labour_week": labour_rows, "labour_days": calc.person_days([{"values": r["values"]} for r in labour_rows]),
            "expenses": expenses[:50], "documents": docs[:30]}


# ── documents (bill agent) ────────────────────────────────────────────────────────────────
class DraftIn(BaseModel):
    kind: str = ""
    text: str = Field("", max_length=500)  # the spoken request ("Ramesh ke liye 2 biscuit ka bill"), read without AI too
    person: str = Field("", max_length=120)
    person_id: str = ""
    period: str = Field("", max_length=60)
    items: list[dict] = Field(default_factory=list, max_length=100)
    discount: float = Field(0, ge=0)
    advance: float = Field(0, ge=0)
    paid: float = Field(0, ge=0)
    payment: str = ""
    site: str = Field("", max_length=120)


@router.post("/documents/draft")
async def doc_draft(body: DraftIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    kind = body.kind or docflow.default_kind(c)
    allowed = set(profiles.of(biz).get("doc_kinds") or []) | {"sale_bill"}
    if kind not in allowed:
        raise HTTPException(422, "This document type is not used by this business")
    period = docflow.parse_period(body.period, "week" if kind == "labour_bill" else "today")
    if kind == "labour_bill":
        doc = await docflow.labour_week(c, period, body.site or None)
        if doc is None:
            raise HTTPException(422, docflow._s("labour_none", c.lang, period=docflow.period_label(period, c.lang)))
        return {"document": docflow.doc_json(c, doc), "missing_prices": []}
    if kind == "farmer_statement":
        out = await tools.statement(c, body.person or None, False, period["key"].split(":")[0] if period["key"] != "range" else "month",
                                    int(period["key"].split(":")[1]) if period["key"].startswith("month:") else None)
        if not out.document:
            raise HTTPException(422, out.speak_text or "Not found")
        doc = await docflow.get(c, out.document["id"])
        doc.kind = "farmer_statement"
        await db.commit()
        return {"document": {**docflow.doc_json(c, doc), "total": out.document["total"], "due": out.document["total"]},
                "missing_prices": []}
    items, who = list(body.items), body.person
    if body.text.strip() and not items:
        from app.services import billing
        heard = await billing.draft(c, body.text)  # same reader as /v1/invoices/draft (AI, else rules)
        items = [{"name": l["name"], "qty": l["qty"], "unit": l["unit"], "price": l["price"]} for l in heard["items"]]
        who = who or heard["customer"] or ""
    person = None
    if body.person_id:
        person = c.person_by_id(body.person_id)
    elif who:
        found = store.match_people(who, c.people)
        person = found[0] if found else await store.get_or_create_person(db, biz, who, c.people)
    lines, advance, notes = items, body.advance, []
    if not lines and person:
        act = await docflow.find_activity(c, person, period, kind)
        lines, notes = act["lines"], act["notes"]
        advance = advance or act["advance"]
    if not lines:
        raise HTTPException(422, docflow._s("what", c.lang, name=person.name) if person else docflow._s("what_noname", c.lang))
    stock = await inventory.items(c)
    missing = []
    for l in lines:
        l["rate"] = l.get("rate") if l.get("rate") is not None else l.get("price")
        if l.get("rate") is None:
            p = await docflow.price_for(c, kind, str(l.get("name") or ""), stock)
            if p is None:
                missing.append(l.get("name"))
            l["rate"] = p
    if missing:
        return {"document": None, "missing_prices": missing}
    status = "quotation" if kind == "quotation" else "draft"
    doc = await docflow.create(c, kind, person, lines, status, discount=body.discount, advance=advance, paid=body.paid,
                               data={"payment": body.payment, "notes": notes,
                                     "period_label": docflow.period_label(period, c.lang) if not items else ""})
    await db.commit()
    return {"document": docflow.doc_json(c, doc), "missing_prices": []}


@router.get("/documents")
async def doc_list(kind: str = "", user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return {"documents": await docflow.list_docs(c, 200, kind)}


@router.get("/documents/{doc_id}/info")
async def doc_info(doc_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        doc = await docflow.get(c, doc_id)
    except SheetError:
        raise HTTPException(404, "Document not found")
    return {"document": docflow.doc_json(c, doc)}


class EditIn(BaseModel):
    text: str = Field("", max_length=500)
    ops: list[dict] | None = None


async def _edit(doc_id, body, user, biz, db):
    c = await _c(db, biz, user)
    try:
        doc = await docflow.get(c, doc_id)
        doc, missing = await docflow.edit(c, doc, body.text, body.ops)
    except SheetError as e:
        _err(e)
    j = docflow.doc_json(c, doc)
    return {"document": j, "missing_prices": missing, "speak_text": docflow.edited_text(c, doc) if not missing else
            word_missing(c, missing[0])}


def word_missing(c, name: str) -> str:
    from app.services.messages import say
    return say("ask_rate", c.lang, item=name)


@router.patch("/documents/{doc_id}")
async def doc_patch(doc_id: str, body: EditIn, user: CurrentUser = Depends(get_current_user),
                    biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    return await _edit(doc_id, body, user, biz, db)


@router.post("/documents/{doc_id}/edit")
async def doc_edit(doc_id: str, body: EditIn, user: CurrentUser = Depends(get_current_user),
                   biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    return await _edit(doc_id, body, user, biz, db)


class FinalizeIn(BaseModel):
    how: str = "share"  # print | share | confirm
    payment: str = ""   # credit | cash | upi


@router.post("/documents/{doc_id}/finalize")
async def doc_finalize(doc_id: str, body: FinalizeIn, user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        doc = await docflow.get(c, doc_id)
        doc = await docflow.finalize(c, doc, body.how, body.payment or None)
    except SheetError as e:
        _err(e)
    out = docflow.doc_card(c, doc, docflow.ready_text(c, doc))
    return {"document": docflow.doc_json(c, doc), "actions": out.actions}


@router.post("/documents/{doc_id}/cancel")
async def doc_cancel(doc_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        doc = await docflow.cancel(c, await docflow.get(c, doc_id))
    except SheetError as e:
        _err(e)
    return {"document": docflow.doc_json(c, doc)}


@router.post("/documents/{doc_id}/to-bill")
async def doc_to_bill(doc_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        q = await docflow.get(c, doc_id)
    except SheetError:
        raise HTTPException(404, "Document not found")
    if q.status != "quotation":
        raise HTTPException(422, "Only a quotation can become a bill")
    doc = await docflow.from_quotation(c, q)
    return {"document": docflow.doc_json(c, doc)}


# ── Home insights ─────────────────────────────────────────────────────────────────────────
@router.get("/home/insights")
async def home_insights(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                        db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return {"insights": await insights_engine.current(c)}


@router.post("/insights/rebuild")
async def insights_rebuild(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                           db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return {"insights": await insights_engine.current(c, force=True)}


# ── Sarkari Yojana ────────────────────────────────────────────────────────────────────────
@router.get("/schemes")
async def schemes_list(filter: str = "mine", user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return await schemes.listing(c, filter if filter in ("mine", "state", "new", "all") else "mine")


@router.post("/schemes/{scheme_id}/explain")
async def schemes_explain(scheme_id: str, user: CurrentUser = Depends(get_current_user),
                          biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return await schemes.explain(c, scheme_id)


class EligIn(BaseModel):
    scheme_id: str = ""
    age: int | None = Field(None, ge=10, le=110)
    state: str | None = None
    yearly_sales: float | None = Field(None, ge=0)
    monthly_income: float | None = Field(None, ge=0)
    street_vendor: bool | None = None
    artisan: bool | None = None


@router.post("/schemes/eligibility")
async def schemes_elig(body: EligIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                       db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    answers = body.model_dump(exclude={"scheme_id"}, exclude_none=True)
    return await schemes.eligibility(c, answers, body.scheme_id)


class StatusIn(BaseModel):
    status: str


@router.post("/schemes/{scheme_id}/status")
async def schemes_status(scheme_id: str, body: StatusIn, user: CurrentUser = Depends(get_current_user),
                         biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if body.status not in ("seen", "saved", "applied"):
        raise HTTPException(422, "Unknown status")
    c = await _c(db, biz, user)
    await schemes.set_status(c, scheme_id, body.status)
    return {"ok": True}


def _job_ok(token: str) -> None:
    if settings.jobs_token and hmac.compare_digest(token or "", settings.jobs_token):
        return
    if settings.is_dev and not settings.jobs_token:
        return
    raise HTTPException(403, "Forbidden")


class JobIn(BaseModel):
    test_items: list[dict] | None = None


@router.post("/jobs/schemes-daily")
async def job_schemes(body: JobIn | None = None, x_jobs_token: str = Header(""), db: AsyncSession = Depends(get_db)):
    _job_ok(x_jobs_token)
    items = body.test_items if body and settings.is_dev else None
    return await schemes.daily_job(db, items)


@router.post("/jobs/daily")
async def job_daily(x_jobs_token: str = Header(""), db: AsyncSession = Depends(get_db)):
    """Morning job for every business: rebuild insights, run due reminders, purge old scans."""
    _job_ok(x_jobs_token)
    n_ins = n_rem = 0
    for biz in await finance.all_businesses(db):
        c = await turnctx.load(db, biz, "job", None, turnctx.scratch_session(), source="app")
        try:
            n_ins += len(await insights_engine.build(c))
            n_rem += await finance.run_due_reminders(c)
        except Exception:  # one business never stops the job for the others
            await db.rollback()
    removed = await scan.purge_old(db, settings.scan_retention_days)
    await db.commit()
    return {"insights": n_ins, "reminders": n_rem, "scans_removed": removed}


# ── Paisa ─────────────────────────────────────────────────────────────────────────────────
@router.get("/finance/summary")
async def fin_summary(period: str = "today", user: CurrentUser = Depends(get_current_user),
                      biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if period not in ("today", "week", "month", "yesterday", "all"):
        raise HTTPException(422, "Unknown period")
    c = await _c(db, biz, user)
    out = await finance.summary(c, period)
    await db.commit()
    return out


@router.get("/finance/receivables")
async def fin_recv(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    return await finance.receivables(await _c(db, biz, user))


@router.get("/finance/payables")
async def fin_pay(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                  db: AsyncSession = Depends(get_db)):
    return await finance.payables(await _c(db, biz, user))


class GallaIn(BaseModel):
    counted: float = Field(..., ge=0, le=100_000_000)
    opening: float | None = Field(None, ge=0, le=100_000_000)


@router.post("/finance/galla")
async def fin_galla(body: GallaIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    return await finance.galla(await _c(db, biz, user), body.counted, body.opening)


class ReportIn(BaseModel):
    month: int | None = Field(None, ge=1, le=12)


@router.post("/finance/report")
async def fin_report(body: ReportIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    doc = await finance.monthly_report(c, body.month)
    from app.services import documents
    return {"document": {"id": doc.id, "kind": "monthly_report", "url": documents.public_url(doc.id),
                         "pdf_path": f"/v1/documents/{doc.id}.pdf", "figures": doc.data_json.get("figures"),
                         "number": doc.data_json.get("number"), "period": doc.data_json.get("period_label")}}


class InboxIn(BaseModel):
    source_app: str = Field("", max_length=120)
    text: str = Field(..., min_length=1, max_length=600)
    received_at: datetime | None = None


@router.post("/payments/inbox")
async def pay_inbox_add(body: InboxIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                        db: AsyncSession = Depends(get_db)):
    """From the phone's opt-in notification listener (allow-listed UPI / bank apps only)."""
    c = await _c(db, biz, user)
    row = await finance.inbox_add(c, body.source_app, body.text, body.received_at)
    if row is None:
        return {"stored": False}
    return {"stored": True, "payment": finance.inbox_json(c, row)}


@router.get("/payments/inbox")
async def pay_inbox(status: str = "", user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return {"payments": await finance.inbox(c, status)}


class ApplyIn(BaseModel):
    person_id: str = ""


@router.post("/payments/inbox/{inbox_id}/apply")
async def pay_apply(inbox_id: str, body: ApplyIn, user: CurrentUser = Depends(get_current_user),
                    biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        return await finance.inbox_apply(c, inbox_id, body.person_id or None)
    except SheetError as e:
        _err(e)


@router.post("/payments/inbox/{inbox_id}/ignore")
async def pay_ignore(inbox_id: str, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        await finance.inbox_ignore(c, inbox_id)
    except SheetError as e:
        _err(e)
    return {"ok": True}


class ReminderIn(BaseModel):
    person: str = Field(..., min_length=1, max_length=120)
    schedule: str = Field(..., min_length=1, max_length=120)


@router.post("/reminders")
async def reminder_add(body: ReminderIn, user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        r = await finance.reminder_add(c, body.person, body.schedule)
    except SheetError as e:
        _err(e)
    return {"reminder": finance.reminder_json(c, r)}


@router.get("/reminders")
async def reminder_list(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                        db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    return {"reminders": await finance.reminders(c)}


@router.delete("/reminders/{rid}")
async def reminder_del(rid: str, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    r = await db.get(Reminder, rid)
    if r is None or r.business_id != biz.id:
        raise HTTPException(404, "Reminder not found")
    r.active = 0
    await db.commit()
    return {"ok": True}


# ── notifications ─────────────────────────────────────────────────────────────────────────
@router.get("/notifications")
async def notif_list(unread: bool = False, user: CurrentUser = Depends(get_current_user),
                     biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    await finance.run_due_reminders(c)  # a reminder that is due shows up on the next check
    return {"notifications": await finance.notifications(c, unread)}


class ReadIn(BaseModel):
    ids: list[str] = Field(..., max_length=100)


@router.post("/notifications/read")
async def notif_read(body: ReadIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    await finance.mark_read(await _c(db, biz, user), body.ids)
    return {"ok": True}


class TokenIn(BaseModel):
    token: str = Field(..., min_length=10, max_length=400)


@router.post("/push/token")
async def push_token(body: TokenIn, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    prof = dict(biz.profile_json or {})
    toks = [t for t in prof.get("push_tokens") or [] if t != body.token]
    prof["push_tokens"] = [body.token, *toks][:5]
    biz.profile_json = prof
    await db.commit()
    return {"ok": True}


# ── demo data (dev / demo only) ───────────────────────────────────────────────────────────
class DemoIn(BaseModel):
    persona: str = "kirana"
    days: int = Field(30, ge=1, le=60)


@router.post("/demo/seed")
async def demo_seed(body: DemoIn, user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if settings.is_prod:
        raise HTTPException(404, "Not found")
    if body.persona not in profiles.ACTIVE:
        raise HTTPException(422, "Unknown persona")
    from app.services import demo
    biz = await demo.seed(db, user.id, body.persona, body.days)
    from app.services import home
    return {"business": home.business_json(biz)}
