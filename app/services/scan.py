"""Scan / upload / screen read (Features A and B).

A bill photo, a screenshot, a PDF or plain screen text goes through one pipeline:

1. `save_upload` stores the file (hash for duplicate detection; deleted after 30 days unless the
   owner keeps the result).
2. `extract` asks Gemini vision for STRUCTURED data only (doc_type, supplier, lines, a confidence
   per field). Without AI, screen text is still classified by rules.
3. `review` post-processes in code: units normalized, every amount recomputed (calc.purchase_check
   — Gemini's totals are kept only to compare), lines matched to the catalog, uncertain fields
   flagged, duplicate bill detected.
4. `confirm_purchase` books it in ONE batch after the owner's ✓: purchase + lines, stock in
   (through stock-register entries, so Undo reverses everything), last buy price, the supplier's
   payable (dena) unless paid, and the image kept.
"""

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.clock import now_ist
from app.core.config import get_settings
from app.models import Entry, Purchase, PurchaseLine, Scan
from app.services import calc, documents, gemini, ledger, profiles, store
from app.services.numbers import fmt_money, fmt_num
from app.services.sheets import NotFound, SheetError
from app.services.turnctx import C

log = logging.getLogger("speakbook")
settings = get_settings()

DOC_TYPES = ("supplier_bill", "customer_order", "payment_screenshot", "message", "pdf_document", "measurement_note",
             "other")
UNCERTAIN = 0.75
MAX_BYTES = 12 * 1024 * 1024
ALLOWED = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "application/pdf": "pdf",
           "image/heic": "heic"}

SYSTEM = (
    "You read photos, screenshots and PDFs for an Indian small-business bookkeeping app. Return ONLY JSON. "
    "Read exactly what is written; never invent a number. If a value is unreadable, use null and a low confidence. "
    "doc_type is one of: supplier_bill (a bill/invoice FROM a supplier for goods bought), customer_order (a "
    "customer asking for items), payment_screenshot (a UPI / bank payment confirmation), measurement_note (body "
    "measurements for tailoring), message (a chat or text), pdf_document (a letter, notice, form), other.\n"
    "Schema: {\"doc_type\": str, \"supplier\": {\"name\": str, \"phone\": str, \"gstin\": str}, \"bill_no\": str, "
    "\"bill_date\": \"YYYY-MM-DD\" or null, \"lines\": [{\"raw_text\": the line as printed, \"item\": short item "
    "name, \"qty\": number, \"unit\": str, \"rate\": price of ONE unit or null, \"amount\": line total as printed "
    "or null, \"confidence\": 0..1}], \"bill_total\": number or null, \"paid\": true/false/null, "
    "\"payment\": {\"amount\": number, \"payer\": str, \"payee\": str, \"app\": str, \"ref\": str} or null, "
    "\"measurements\": {\"name\": str, \"chest\": number, \"waist\": number, \"hip\": number, \"shoulder\": number, "
    "\"sleeve\": number, \"length\": number, \"neck\": number} or null, \"text\": the readable text (max 1500 "
    "chars), \"overall_confidence\": 0..1}"
)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def save_upload(c: C, data: bytes, mime: str, source: str = "upload") -> Scan:
    if len(data) > MAX_BYTES:
        raise SheetError("File too large (max 12 MB)")
    mime = (mime or "image/jpeg").split(";")[0].strip().lower()
    if mime not in ALLOWED:
        raise SheetError("Use a photo (JPG/PNG) or a PDF")
    h = _hash(data)
    scan = Scan(business_id=c.biz.id, mime=mime, image_hash=h, source=source)
    c.db.add(scan)
    await c.db.flush()
    scan.storage_path = await documents.store_bytes(f"scan-{scan.id}.{ALLOWED[mime]}", data, mime)
    return scan


def classify_text(text: str) -> str:
    """Rules for screen text when no image is read (and the no-AI path)."""
    low = (text or "").lower()
    if not low.strip():
        return "other"
    if re.search(r"(received|credited|paid|payment|upi|transaction|txn|प्राप्त|जमा)", low) and re.search(r"(₹|rs\.?|inr)\s?\d", low):
        return "payment_screenshot"
    if re.search(r"(chest|waist|chhati|kamar|छाती|कमर|कंबर|sleeve|baah|बाँह)\s*[:\-]?\s*\d", low):
        return "measurement_note"
    if re.search(r"(invoice|tax invoice|bill no|gstin|qty|rate|amount)", low) and re.search(r"\d", low):
        return "supplier_bill"
    if re.search(r"\d+\s*(kg|kilo|किलो|litre|liter|लीटर|packet|pkt|bori|बोरी|meter|मीटर|pcs|piece)", low):
        return "customer_order"
    return "message"


def _num(v) -> float | None:
    if v in (None, "") or isinstance(v, bool):
        return None
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return None


def normalize(raw: dict) -> dict:
    """Make whatever the model returned safe to work with (types, ranges, known doc types)."""
    raw = raw if isinstance(raw, dict) else {}
    doc_type = raw.get("doc_type") if raw.get("doc_type") in DOC_TYPES else "other"
    sup = raw.get("supplier") if isinstance(raw.get("supplier"), dict) else {}
    lines = []
    for l in raw.get("lines") or []:
        if not isinstance(l, dict):
            continue
        item = str(l.get("item") or l.get("raw_text") or "").strip()[:120]
        if not item:
            continue
        conf = _num(l.get("confidence"))
        lines.append({"raw_text": str(l.get("raw_text") or item)[:200], "item": item,
                      "qty": _num(l.get("qty")) or 0.0, "unit": profiles.unit_of(l.get("unit") or ""),
                      "rate": _num(l.get("rate")), "amount": _num(l.get("amount")),
                      "confidence": max(0.0, min(1.0, conf if conf is not None else 0.5))})
    date = str(raw.get("bill_date") or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        date = ""
    pay = raw.get("payment") if isinstance(raw.get("payment"), dict) else None
    if pay:
        pay = {"amount": _num(pay.get("amount")), "payer": str(pay.get("payer") or "")[:120],
               "payee": str(pay.get("payee") or "")[:120], "app": str(pay.get("app") or "")[:40],
               "ref": str(pay.get("ref") or "")[:60]}
    meas = raw.get("measurements") if isinstance(raw.get("measurements"), dict) else None
    if meas:
        meas = {k: (_num(v) if k != "name" else str(v or "")[:60]) for k, v in meas.items()}
    paid = raw.get("paid")
    return {"doc_type": doc_type,
            "supplier": {"name": str(sup.get("name") or "")[:120], "phone": str(sup.get("phone") or "")[:20],
                         "gstin": str(sup.get("gstin") or "")[:20]},
            "bill_no": str(raw.get("bill_no") or "")[:60], "bill_date": date, "lines": lines,
            "bill_total": _num(raw.get("bill_total")), "paid": paid if isinstance(paid, bool) else None,
            "payment": pay, "measurements": meas, "text": str(raw.get("text") or "")[:1500],
            "overall_confidence": max(0.0, min(1.0, _num(raw.get("overall_confidence")) or 0.5))}


async def extract(c: C, scan: Scan | None, text: str = "") -> dict:
    """Structured read of a file (Gemini vision) or of screen text. Never numbers from nowhere:
    the model only reads; review() recomputes."""
    if scan is not None:
        data = await documents.load_raw(scan.storage_path)
        try:
            raw = await gemini.vision_json(SYSTEM, "Read this and return the JSON.", data, scan.mime)
            out = normalize(raw)
            out["ai"] = True
        except gemini.AiKeyNotSet:
            out = normalize({"doc_type": "other"})
            out.update({"ai": False, "needs_ai": True})
        except gemini.GeminiError as e:
            log.warning("scan read failed: %s", e)
            out = normalize({"doc_type": "other"})
            out.update({"ai": False, "read_failed": True})
        scan.doc_type = out["doc_type"]
        scan.extraction_json = out
        return out
    out = normalize({"doc_type": classify_text(text), "text": text[:1500]})
    out["ai"] = False
    if settings.ai_enabled and text.strip() and out["doc_type"] in ("supplier_bill", "customer_order", "payment_screenshot",
                                                                      "measurement_note"):
        try:
            raw = await gemini.json_call(SYSTEM, f"TEXT ON SCREEN:\n{text[:4000]}\nReturn the JSON.", max_tokens=2048)
            got = normalize(raw)
            got["ai"] = True
            out = got
        except gemini.GeminiError as e:
            log.warning("screen read failed: %s", e)
    return out


async def find_duplicate(c: C, supplier_id: str | None, bill_no: str, bill_date: str, image_hash: str) -> Purchase | None:
    q = select(Purchase).where(Purchase.business_id == c.biz.id, Purchase.status == "confirmed")
    for p in (await c.db.execute(q)).scalars():
        if image_hash and p.image_hash == image_hash:
            return p
        if bill_no and p.bill_no.strip().lower() == bill_no.strip().lower() and p.bill_date == bill_date \
                and (p.supplier_person_id == supplier_id or not supplier_id):
            return p
    return None


async def review(c: C, ext: dict, image_hash: str = "") -> dict:
    """What the review screen shows: recomputed lines matched to the catalog, uncertain fields,
    totals check, duplicate warning and (contractor) which site."""
    checked = calc.purchase_check(ext.get("lines") or [], ext.get("bill_total"))
    items = await ledger.all_items(c)
    out_lines = []
    for l in checked["lines"]:
        it = ledger.match_item(items, l["item"]) or (ledger.match_item(items, l["raw_text"]) if l.get("raw_text") else None)
        cat = (ledger.catalog_entry(c, l["item"]) or ledger.catalog_guess(c, l["item"])
               or ledger.catalog_guess(c, l.get("raw_text") or "")) if it is None else None
        if it is None and cat is not None:
            it = ledger.match_item(items, cat["name"], threshold=0.99)
        uncertain = [k for k in ("item", "qty", "rate") if l["confidence"] < UNCERTAIN]
        if l["amount_mismatch"]:
            uncertain.append("amount")
        if not l["qty"]:
            uncertain.append("qty")
        if not l["rate"]:
            uncertain.append("rate")
        out_lines.append({**l, "item_id": it.id if it else None,
                          "match": it.name if it else (cat["name"] if cat else None),
                          "new_item": it is None, "unit": l["unit"] or (it.unit if it else (cat or {}).get("unit", "")),
                          "uncertain": sorted(set(uncertain))})
    sup_name = (ext.get("supplier") or {}).get("name") or ""
    found = store.match_people(sup_name, c.people) if sup_name else []
    supplier_id = found[0].id if len(found) == 1 else None
    dup = await find_duplicate(c, supplier_id, ext.get("bill_no") or "", ext.get("bill_date") or "", image_hash)
    sites = []
    if profiles.can(c.biz, "sites"):
        sites = [{"id": s.id, "name": s.name} for s in await ledger.all_sites(c, active_only=True)]
    return {
        "doc_type": ext.get("doc_type"), "supplier": {**(ext.get("supplier") or {}), "person_id": supplier_id,
                                                      "known": bool(found), "choices": [p.name for p in found[:3]]},
        "bill_no": ext.get("bill_no") or "", "bill_date": ext.get("bill_date") or "",
        "lines": out_lines, "total": checked["total"], "total_display": fmt_money(checked["total"]),
        "bill_total": checked["bill_total"], "difference": checked["difference"],
        "total_mismatch": checked["total_mismatch"], "paid": ext.get("paid"),
        "duplicate": {"id": dup.id, "bill_no": dup.bill_no, "date": dup.bill_date} if dup else None,
        "ask_site": bool(profiles.can(c.biz, "sites")), "sites": sites,
        "uncertain_count": sum(1 for l in out_lines if l["uncertain"]),
        "overall_confidence": ext.get("overall_confidence"),
    }


def _supplier_ledger(c: C):
    return c.reg("udhaar") or next(iter(c.kinds("ledger")), None)


async def confirm_purchase(c: C, body: dict) -> dict:
    """Book a reviewed purchase bill in one batch (Undo removes all of it)."""
    from app.services import tools

    lines_in = [l for l in body.get("lines") or [] if str(l.get("item") or "").strip() and _num(l.get("qty"))]
    if not lines_in:
        raise SheetError("Add at least one line with an item and quantity")
    reg = ledger.default_reg(c)
    if reg is None:
        raise SheetError("This business has no stock register")
    scan = None
    if body.get("scan_id"):
        scan = await c.db.get(Scan, body["scan_id"])
        if scan is None or scan.business_id != c.biz.id:
            raise NotFound("Scan not found")
    image_hash = scan.image_hash if scan else str(body.get("image_hash") or "")
    site = None
    if profiles.can(c.biz, "sites"):
        if body.get("site_id"):
            site = next((s for s in await ledger.all_sites(c) if s.id == body["site_id"]), None)
        elif body.get("site_name"):
            site = await ledger.get_or_create_site(c, str(body["site_name"]))
        if site is None:
            raise SheetError("Kis site ka maal? / Which site is this material for?")
    sup_name = str(body.get("supplier") or "").strip()
    supplier = await store.get_or_create_person(c.db, c.biz, sup_name, c.people) if sup_name else None
    if supplier and not supplier.role:
        supplier.role = "supplier"
    dup = await find_duplicate(c, supplier.id if supplier else None, str(body.get("bill_no") or ""),
                               str(body.get("bill_date") or ""), image_hash)
    if dup and not body.get("allow_duplicate"):
        raise SheetError("Ye bill pehle se daala hua hai. / This bill is already entered.")
    checked = calc.purchase_check([{"item": l["item"], "qty": _num(l.get("qty")), "rate": _num(l.get("rate")),
                                    "amount": _num(l.get("amount")), "unit": l.get("unit") or "",
                                    "raw_text": l.get("raw_text") or "", "confidence": _num(l.get("confidence")) or 1.0}
                                   for l in lines_in], _num(body.get("bill_total")))
    total = checked["total"]
    paid_flag = body.get("paid")
    paid_amount = total if paid_flag is True else max(0.0, min(_num(body.get("paid_amount")) or 0.0, total))
    batch = store.new_batch()
    purchase = Purchase(business_id=c.biz.id, supplier_person_id=supplier.id if supplier else None,
                        site_id=site.id if site else None, bill_no=str(body.get("bill_no") or "")[:60],
                        bill_date=str(body.get("bill_date") or "")[:10] or calc.now_ist().date().isoformat(),
                        total_computed=total, total_on_bill=_num(body.get("bill_total")), paid_amount=paid_amount,
                        image_path=scan.storage_path if scan else "", image_hash=image_hash, batch=batch)
    c.db.add(purchase)
    await c.db.flush()
    items = await ledger.all_items(c)
    entries = []
    for l in checked["lines"]:
        it = await ledger.resolve_item(c, l["item"], l.get("unit") or "", reg.id, items)
        c.db.add(PurchaseLine(purchase_id=purchase.id, business_id=c.biz.id, item_id=it.id, raw_text=l["raw_text"][:200],
                              qty=l["qty"], unit=profiles.unit_of(l.get("unit") or "") or it.unit, rate=l["rate"],
                              amount=l["amount"], confidence=float(l.get("confidence") or 1.0)))
        # `rate` fills the stock notebook's Rate column (ledger.sync never reads it as a selling price for
        # a purchase); supplier and bill tie each notebook row to the bill it came from.
        v = {"item": it.name, "qty": l["qty"], "unit": profiles.unit_of(l.get("unit") or "") or it.unit,
             "rate": l["rate"], "buy_rate": l["rate"], "purchase_id": purchase.id, "source": "purchase",
             "note": f"purchase {purchase.bill_no}".strip(), "bill_no": purchase.bill_no,
             "bill_date": purchase.bill_date, "supplier": supplier.name if supplier else ""}
        if site:
            v.update({"site_id": site.id, "site": site.name})
        entries.append({"register_id": reg.id, "amount": l["amount"], "delta": 0, "values": v})
    ledger_reg = _supplier_ledger(c)
    owed = round(total - paid_amount, 2)
    if supplier and ledger_reg and total:
        # The business owes the supplier: delta < 0 (dena). A payment made now cancels part of it.
        entries.append({"register_id": ledger_reg.id, "person": supplier.name, "amount": total, "delta": -total,
                        "values": {"flow": "purchase", "note": f"purchase {purchase.bill_no}".strip(),
                                   "purchase_id": purchase.id}})
        if paid_amount:
            entries.append({"register_id": ledger_reg.id, "person": supplier.name, "amount": paid_amount,
                            "delta": paid_amount, "values": {"flow": "out", "note": "paid on purchase",
                                                            "purchase_id": purchase.id}})
    c.ctx.chat_title = ""  # never learn an alias from a bill
    for e in entries:
        e["confidence"] = 1.0
    saved = await tools.save_entries(c, entries)  # one batch: voice "galat ho gaya" undoes it all
    if saved.entries:
        first = await c.db.get(Entry, saved.entries[0]["id"])
        purchase.batch = ((first.values_json or {}).get("batch") if first else "") or batch
    if scan:
        scan.kept = 1
    await ledger.sync(c)
    await c.db.commit()
    n = len(checked["lines"])
    who = supplier.name if supplier else ""
    lang = c.lang
    if lang == "en":
        speak = f"{n} items{' from ' + who if who else ''}, {fmt_money(total)}. Stock updated."
        if owed and supplier:
            speak += f" {fmt_money(owed)} to pay."
    elif lang == "mr":
        speak = f"{who + ' कडून ' if who else ''}{n} वस्तू, {fmt_money(total)}. स्टॉक अपडेट झाला."
        if owed and supplier:
            speak += f" {fmt_money(owed)} देणे बाकी."
    else:
        speak = f"{who + ' से ' if who else ''}{n} चीज़ें, {fmt_money(total)}. स्टॉक अपडेट हो गया."
        if owed and supplier:
            speak += f" {fmt_money(owed)} देना बाकी."
    return {"purchase_id": purchase.id, "total": total, "total_display": fmt_money(total), "owed": owed,
            "lines": n, "site": site.name if site else None, "supplier": who, "speak_text": speak,
            "working": " + ".join(f"{fmt_num(l['qty'])} × {fmt_num(l['rate'])}" for l in checked["lines"][:8])}


async def undo_purchase(c: C, purchase_id: str) -> dict:
    p = await c.db.get(Purchase, purchase_id)
    if p is None or p.business_id != c.biz.id:
        raise NotFound("Purchase not found")
    if p.status != "confirmed":
        return {"undone": 0}
    now = now_ist()
    n = 0
    for e in (await c.db.execute(select(Entry).where(Entry.business_id == c.biz.id, Entry.deleted_at.is_(None)))).scalars():
        if (e.values_json or {}).get("purchase_id") == p.id:
            e.deleted_at = now
            n += 1
    p.status = "undone"
    await c.db.commit()
    return {"undone": n}


async def purchases(c: C, limit: int = 50) -> list[dict]:
    rows = (await c.db.execute(select(Purchase).where(Purchase.business_id == c.biz.id)
                               .order_by(Purchase.created_at.desc()).limit(limit))).scalars().all()
    return [{"id": p.id, "supplier": (c.person_by_id(p.supplier_person_id).name if c.person_by_id(p.supplier_person_id) else ""),
             "bill_no": p.bill_no, "bill_date": p.bill_date, "total": p.total_computed,
             "total_display": fmt_money(p.total_computed), "paid": p.paid_amount, "status": p.status,
             "site_id": p.site_id} for p in rows]


async def purge_old(db, days: int) -> int:
    """Privacy: files of scans the owner never saved are deleted after `days` days."""
    cutoff = now_ist() - timedelta(days=days)
    rows = (await db.execute(select(Scan).where(Scan.kept == 0, Scan.created_at < cutoff))).scalars().all()
    removed = await documents.remove([s.storage_path for s in rows if s.storage_path])
    for s in rows:
        await db.delete(s)
    return removed
