"""Bill / invoice agent (Feature D): check data → ask → preview → voice edit → print / share.

Every document is a `documents` row with `kind`, `status` (quotation | draft | final | cancelled),
`version`, `lines_json`, discount / advance / paid / due, and the batch of entries it booked
(`booked_batch`). Totals always come from calc.doc_totals.

Booking (sale, udhaar, stock out) happens ONCE per version, when the owner confirms — the
payment-status answer, Print, Share or "haan". Editing a booked document by voice
("tel 2 litre karo") soft-deletes the old batch and books the new lines, so stock and balances
move by exactly the difference. Documents made from existing activity (orders, udhaar entries,
milk collection, attendance) never book again: those entries are already in the books.
"""

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.models import Document, Entry, Person
from app.services import calc, documents, gemini, inventory, ledger, profiles, store
from app.services.calc import IST, MONTHS
from app.services.messages import base_lang, word
from app.services.numbers import fmt_money, fmt_num, numbers_in
from app.services.sheets import SheetError
from app.services.turnctx import C, Out

log = logging.getLogger("speakbook")

BOOKABLE = {"sale_bill", "buyer_bill", "client_bill"}
KIND_OF_LEGACY = {"bill": "sale_bill", "slip": "order_slip", "statement": "statement", "labour_bill": "labour_bill"}

W = {
    "discount": {"hi": "छूट", "mr": "सूट", "en": "Discount"},
    "advance": {"hi": "एडवांस", "mr": "ॲडव्हान्स", "en": "Advance"},
    "net": {"hi": "छूट के बाद", "mr": "सूटीनंतर", "en": "After discount"},
    "delivery": {"hi": "डिलीवरी", "mr": "डिलिव्हरी", "en": "Delivery"},
    "measure": {"hi": "नाप", "mr": "माप", "en": "Measurements"},
    "site": {"hi": "साइट", "mr": "साइट", "en": "Site"},
    "valid": {"hi": "यह कोटेशन 15 दिन के लिए है", "mr": "हे कोटेशन 15 दिवसांसाठी आहे", "en": "Valid for 15 days"},
    "items": {"hi": "सामान", "mr": "माल", "en": "items"},
    "goods": {"hi": "सामान", "mr": "माल", "en": "Goods"},
    "worker": {"hi": "मजदूर", "mr": "मजूर", "en": "Worker"},
    "days": {"hi": "दिन", "mr": "दिवस", "en": "Days"},
    "half": {"hi": "आधे दिन", "mr": "अर्धे दिवस", "en": "Half days"},
    "wage": {"hi": "मजदूरी", "mr": "मजुरी", "en": "Wage"},
    "pay": {"hi": "देना", "mr": "देणे", "en": "Pay"},
}

SAY = {
    "who": {"hi": "किसका बिल?", "mr": "कोणाचे बिल?", "en": "Whose bill?"},
    "found": {"hi": "{name} का {period} {summary}, कुल {amount}। इसी का बिल बनाऊँ?",
              "mr": "{name} चे {period} {summary}, एकूण {amount}. याचेच बिल बनवू?",
              "en": "{name}: {summary} {period}, total {amount}. Make the bill for this?"},
    "what": {"hi": "{name} ने क्या-क्या लिया था?", "mr": "{name} ने काय काय घेतले?", "en": "What did {name} take?"},
    "ready": {"hi": "{name} का {title} तैयार: कुल {amount}{due}", "mr": "{name} चे {title} तयार: एकूण {amount}{due}",
              "en": "{title} for {name} ready: total {amount}{due}"},
    "due_part": {"hi": ", बाकी {due}", "mr": ", बाकी {due}", "en": ", due {due}"},
    "edited": {"hi": "बदल दिया। नया कुल {amount}{due}", "mr": "बदलले. नवीन एकूण {amount}{due}",
               "en": "Changed. New total {amount}{due}"},
    "no_edit": {"hi": "क्या बदलूँ? जैसे: 'तेल 2 लीटर करो' या '20 रुपये छूट'",
                "mr": "काय बदलू? उदा: 'तेल 2 लिटर करा' किंवा '20 रुपये सूट'",
                "en": "What should I change? e.g. 'tel 2 litre karo' or '20 rupaye discount'"},
    "final": {"hi": "बिल पक्का हो गया।", "mr": "बिल पक्के झाले.", "en": "Bill finalised."},
    "no_orders": {"hi": "{name} का कोई बाकी ऑर्डर नहीं मिला। क्या-क्या सिला था?",
                  "mr": "{name} ची कोणती ऑर्डर बाकी नाही. काय शिवले होते?",
                  "en": "No pending order for {name}. What was stitched?"},
    "labour_none": {"hi": "{period} कोई हाज़िरी नहीं मिली।", "mr": "{period} कोणतीही हजेरी नाही.",
                    "en": "No attendance found {period}."},
    "quote_to_bill": {"hi": "कोटेशन से बिल बन गया: {amount}", "mr": "कोटेशनवरून बिल तयार: {amount}",
                      "en": "Bill made from the quotation: {amount}"},
}

PERIOD_WORDS = {"today": {"hi": "आज", "mr": "आज", "en": "today"},
                "yesterday": {"hi": "कल", "mr": "काल", "en": "yesterday"},
                "week": {"hi": "इस हफ्ते", "mr": "या आठवड्यात", "en": "this week"},
                "month": {"hi": "इस महीने", "mr": "या महिन्यात", "en": "this month"},
                "all": {"hi": "अब तक", "mr": "आत्तापर्यंत", "en": "so far"}}


def _w(key: str, lang: str) -> str:
    return word(W[key], lang)


def _s(key: str, lang: str, **kw) -> str:
    return word(SAY[key], lang).format(**kw)


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ── periods: "kal", "is hafte", "December", "1 se 15 tareekh" ─────────────────────────────
def parse_period(text: str, default: str = "today") -> dict:
    low = (text or "").lower()
    now = calc.now_ist()
    m = re.search(r"(\d{1,2})\s*(?:se|से|to|-|ते|पासून)\s*(\d{1,2})\s*(?:tareekh|tarikh|तारीख|date|tarik)?", low)
    if m and 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 31 and int(m.group(1)) <= int(m.group(2)):
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start = month_start.replace(day=int(m.group(1)))
        try:
            end = month_start.replace(day=int(m.group(2))) + timedelta(days=1)
        except ValueError:
            end = now
        return {"key": "range", "start": start, "end": end, "label": f"{m.group(1)}–{m.group(2)} {now.strftime('%b')}"}
    for name, num in MONTHS.items():
        if re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", low):
            start, end = calc.period_range("month", now, month=num)
            return {"key": f"month:{num}", "start": start, "end": end, "label": start.strftime("%b %Y")}
    for key, words in (("week", ["hafte", "hafta", "week", "हफ्ते", "आठवड"]), ("month", ["mahine", "month", "महीने", "महिन्या"]),
                       ("yesterday", ["kal", "yesterday", "कल", "काल"]), ("today", ["aaj", "today", "आज"])):
        if any(w in low for w in words):
            start, end = calc.period_range(key, now)
            return {"key": key, "start": start, "end": end, "label": key}
    start, end = calc.period_range(default, now)
    return {"key": default, "start": start, "end": end, "label": default}


def period_label(p: dict, lang: str) -> str:
    if p["key"] in PERIOD_WORDS:
        return word(PERIOD_WORDS[p["key"]], lang)
    return p["label"]


# ── pricing ───────────────────────────────────────────────────────────────────────────────
async def price_for(c: C, kind: str, name: str, stock: list[dict] | None = None) -> float | None:
    """Catalog sell price / rate card / milk sell rate. None = ask the owner once."""
    from app.services import tools

    if kind in ("tailor_bill", "order_slip") or (kind == "quotation" and profiles.can(c.biz, "orders_with_measurements")):
        orders = next(iter(c.kinds("order")), None)
        rates = ((orders.settings if orders else {}) or {}).get("rates") or {}
        card = profiles.rate_card(c.biz, rates)
        key = profiles.garment_key(c.biz, name)
        if key in card:
            return card[key]
    p = tools._item_price(c, name)
    if p is not None:
        return p
    stock = stock if stock is not None else await inventory.items(c)
    m = inventory.match(stock, name)
    if m and m.get("price"):
        return float(m["price"])
    if kind == "buyer_bill" and any(w in name.lower() for w in ("doodh", "milk", "दूध")):
        coll = next(iter(c.kinds("collection")), None)
        sell = ((coll.settings if coll else {}) or {}).get("sell_rate")
        if sell:
            return float(sell)
    return None


async def remember_price(c: C, kind: str, name: str, price: float) -> None:
    if kind in ("tailor_bill", "order_slip") and c.kinds("order"):
        reg = c.kinds("order")[0]
        m = c.reg_models[reg.id]
        rates = dict((m.settings_json or {}).get("rates") or {})
        rates[profiles.garment_key(c.biz, name)] = price
        m.settings_json = {**(m.settings_json or {}), "rates": rates}
        reg.settings = m.settings_json
        return
    if kind == "buyer_bill" and any(w in name.lower() for w in ("doodh", "milk", "दूध")) and c.kinds("collection"):
        reg = c.kinds("collection")[0]
        m = c.reg_models[reg.id]
        m.settings_json = {**(m.settings_json or {}), "sell_rate": price}
        reg.settings = m.settings_json
        return
    for reg in c.kinds("quantity")[:1]:
        m = c.reg_models[reg.id]
        prices = dict((m.settings_json or {}).get("prices") or {})
        prices[name.lower()] = price
        m.settings_json = {**(m.settings_json or {}), "prices": prices}
        reg.settings = m.settings_json
    it = await ledger.resolve_item(c, name, create=False)
    if it is not None:
        it.sell_price = price


# ── documents ─────────────────────────────────────────────────────────────────────────────
def default_kind(c: C) -> str:
    return profiles.of(c.biz).get("default_doc") or "sale_bill"


async def _number(c: C, kind: str) -> str:
    prefix = {"quotation": "QT", "labour_bill": "LB", "farmer_statement": "ST", "monthly_report": "RP"}.get(kind, "INV")
    if prefix == "INV":
        count = (await c.db.execute(select(func.count(Document.id)).where(
            Document.business_id == c.biz.id, Document.type.in_(("bill", "slip"))))).scalar() or 0
        return f"INV-{count + 1:04d}"
    count = (await c.db.execute(select(func.count(Document.id)).where(
        Document.business_id == c.biz.id, Document.kind == kind))).scalar() or 0
    return f"{prefix}-{count + 1:04d}"


def legacy_type(kind: str) -> str:
    return {"sale_bill": "bill", "buyer_bill": "bill", "client_bill": "bill", "tailor_bill": "slip",
            "order_slip": "slip", "quotation": "quotation", "labour_bill": "labour_bill",
            "farmer_statement": "statement", "monthly_report": "report"}.get(kind, "bill")


def totals(doc: Document) -> calc.Result:
    return calc.doc_totals(doc.lines_json or [], doc.discount or 0, doc.advance or 0, doc.paid or 0)


async def render(c: C, doc: Document) -> None:
    """(Re)build the PDF for the current version. Headers, rows and every figure from calc."""
    lang = base_lang(c.lang)
    data = dict(doc.data_json or {})
    person = c.person_by_id(doc.person_id)
    pname = data.get("customer_name") or (person.name if person else "")
    biz = {"name": c.biz.name, "city": c.biz.city, "state": c.biz.state, "phone": c.biz.phone, "upi_id": c.biz.upi_id}
    notes = list(data.get("notes") or [])
    extras = []
    if doc.kind == "labour_bill":
        rows_in = data.get("workers") or []
        headers = [_w("worker", lang), _w("days", lang), _w("half", lang), _w("wage", lang), _w("advance", lang),
                   _w("pay", lang)]
        rows = [[r["worker"], fmt_num(r.get("full", 0)), fmt_num(r.get("half", 0)), fmt_money(r["wage"]),
                 fmt_money(r.get("advance", 0)), fmt_money(r["pay"])] for r in rows_in]
        total = float(doc.total or 0)
        html = documents.render_html("labour_bill", lang, c.rtl, biz, pname, data.get("period_label", ""), headers,
                                     rows, round(sum(r["gross"] for r in rows_in), 2), 0.0, total,
                                     data.get("formula", ""), number=data.get("number", ""),
                                     extras=[(_w("advance", lang), fmt_money(sum(r.get("advance", 0) for r in rows_in)))],
                                     notes=notes)
    else:
        res = totals(doc)
        s = res.lines[-1]
        lines = [l for l in res.lines if "name" in l]
        headers, rows = documents.bill_table([{**l, "price": l["rate"]} for l in lines], lang)
        if s["discount"]:
            extras.append((_w("discount", lang), "− " + fmt_money(s["discount"])))
        if s["advance"]:
            extras.append((_w("advance", lang), "− " + fmt_money(s["advance"])))
        number = data.get("number", "")
        if (doc.version or 1) > 1:
            number = f"{number} v{doc.version}".strip()
        html = documents.render_html(doc.kind or "sale_bill", lang, c.rtl, biz, pname, data.get("period_label", ""),
                                     headers, rows, s["gross"], s["paid"], s["due"], res.working, number=number,
                                     extras=extras, notes=notes)
    old = doc.storage_path
    doc.storage_path = await documents.store(f"{doc.id}-v{doc.version or 1}", html)
    if old and old != doc.storage_path:
        await documents.remove([old])


def doc_json(c: C, doc: Document) -> dict:
    person = c.person_by_id(doc.person_id)
    data = doc.data_json or {}
    if doc.kind == "labour_bill":
        s = {"gross": round(sum(r["gross"] for r in data.get("workers") or []), 2), "discount": 0,
             "advance": round(sum(r.get("advance", 0) for r in data.get("workers") or []), 2), "paid": 0,
             "due": float(doc.total or 0)}
        lines = []
    else:
        res = totals(doc)
        s = res.lines[-1]
        lines = [l for l in res.lines if "name" in l]
    url = documents.public_url(doc.id)
    phone = (person.whatsapp or person.phone) if person else ""
    return {"id": doc.id, "kind": doc.kind, "type": doc.type, "status": doc.status or "final", "version": doc.version or 1,
            "number": data.get("number", ""), "person_id": doc.person_id,
            "customer": data.get("customer_name") or (person.name if person else ""), "phone_known": bool(phone),
            "phone": phone, "customer_language": (person.preferred_language if person else "") or "",
            "lines": lines, "workers": data.get("workers") or [], "gross": s["gross"], "discount": s["discount"],
            "advance": s["advance"], "paid": s["paid"], "due": s["due"], "total": s["due"],
            "gross_display": fmt_money(s["gross"]), "due_display": fmt_money(s["due"]),
            "payment": data.get("payment", ""), "period": data.get("period_label", ""), "notes": data.get("notes") or [],
            "url": url, "pdf_path": f"/v1/documents/{doc.id}.pdf",
            "format": "pdf" if (doc.storage_path or "").endswith(".pdf") else "html",
            "created_at": _aware(doc.created_at).astimezone(IST).isoformat(), "booked": bool(doc.booked_batch),
            "parent_id": doc.parent_id}


async def create(c: C, kind: str, person: Person | None, lines: list[dict], status: str = "draft", *,
                 discount: float = 0, advance: float = 0, paid: float = 0, data: dict | None = None,
                 parent_id: str | None = None, site_id: str | None = None) -> Document:
    data = dict(data or {})
    data.setdefault("number", await _number(c, kind))
    clean = [{"name": str(l.get("name") or "").strip(), "qty": float(l.get("qty") or 1), "unit": l.get("unit") or "",
              "rate": float(l["rate"] if l.get("rate") is not None else l.get("price") or 0),
              **({"source_entry_id": l["source_entry_id"]} if l.get("source_entry_id") else {})}
             for l in lines if str(l.get("name") or "").strip()]
    doc = Document(business_id=c.biz.id, type=legacy_type(kind), kind=kind, status=status, version=1,
                   person_id=person.id if person else None, lines_json=clean, discount=discount or 0,
                   advance=advance or 0, paid=paid or 0, data_json=data, parent_id=parent_id, site_id=site_id,
                   updated_at=datetime.now(timezone.utc))
    res = calc.doc_totals(clean, discount, advance, paid)
    doc.total = res.value
    doc.due = res.value
    c.db.add(doc)
    await c.db.flush()
    await render(c, doc)
    return doc


async def get(c: C, doc_id: str) -> Document:
    doc = await c.db.get(Document, doc_id)
    if doc is None or doc.business_id != c.biz.id:
        raise SheetError("Document not found")
    adopt(doc)
    return doc


def adopt(doc: Document) -> None:
    """Documents made before the finale (legacy bill/slip rows): give them lines so the same
    preview / edit / share flow works."""
    if doc.kind:
        return
    data = doc.data_json or {}
    doc.kind = KIND_OF_LEGACY.get(doc.type, doc.type)
    doc.status = doc.status or "final"
    doc.version = doc.version or 1
    items = data.get("items") or []
    doc.lines_json = [{"name": i.get("name", ""), "qty": float(i.get("qty") or 1), "unit": i.get("unit") or "",
                       "rate": float(i.get("price") or i.get("rate") or 0)} for i in items if i.get("name")]
    doc.paid = float(data.get("paid") or 0)
    doc.booked_batch = data.get("booked_batch")


# ── booking ───────────────────────────────────────────────────────────────────────────────
async def book(c: C, doc: Document, payment: str | None = None) -> str | None:
    """Book a bookable document once: credit → the customer's ledger (+ part payment),
    cash / upi → sales; every catalog item leaves the stock. Returns the batch id."""
    from app.services import tools

    if doc.kind not in BOOKABLE or doc.booked_batch:
        return doc.booked_batch
    payment = payment or (doc.data_json or {}).get("payment") or "credit"
    res = totals(doc)
    s = res.lines[-1]
    person = c.person_by_id(doc.person_id)
    pname = person.name if person else None
    ledger_reg = c.reg("udhaar") or next(iter(c.kinds("ledger")), None)
    sales = c.reg("sales") or next((r for r in c.kinds("money") if r.key != "expenses"), None)
    batch: list[dict] = []
    tag = {"doc_id": doc.id, "note": (doc.data_json or {}).get("number") or "bill"}
    if payment == "credit" and ledger_reg and pname:
        if s["net"]:
            batch.append({"register_id": ledger_reg.id, "person": pname, "amount": s["net"], "delta": s["net"],
                          "values": {"flow": "credit", **tag}})
        received = round(s["paid"] + s["advance"], 2) if doc.kind != "client_bill" else s["paid"]
        if received:
            batch.append({"register_id": ledger_reg.id, "person": pname, "amount": received, "delta": -received,
                          "values": {"flow": "in", **tag}})
    elif sales and s["net"]:
        batch.append({"register_id": sales.id, "person": None, "amount": s["net"], "delta": 0,
                      "values": {"payment": payment, **tag, "note": f"{tag['note']} {pname or ''}".strip()}})
    if profiles.can(c.biz, "sale_deducts_stock") or doc.kind in ("sale_bill", "buyer_bill"):
        stock = await inventory.items(c)
        for line in [l for l in res.lines if "name" in l]:
            if line.get("source_entry_id"):
                continue
            m = inventory.match(stock, line["name"])
            if m:
                batch.append({"register_id": m["register_id"], "amount": 0, "delta": 0,
                              "values": {"item": m["name"], "qty": -float(line["qty"]), "unit": m["unit"] or line.get("unit", ""),
                                         "sale": True, "source": "document", **tag}})
    if not batch:
        doc.booked_batch = "none"
        return None
    for b in batch:
        b["confidence"] = 1.0
    out = await tools.save_entries(c, batch)
    first = await c.db.get(Entry, out.entries[0]["id"]) if out.entries else None
    doc.booked_batch = ((first.values_json or {}).get("batch") if first else None) or "none"
    data = dict(doc.data_json or {})
    data["payment"] = payment
    doc.data_json = data
    await ledger.sync(c)
    return doc.booked_batch


async def unbook(c: C, doc: Document) -> int:
    """Take a booked version's entries out (soft delete): its stock and balance effects go."""
    if not doc.booked_batch or doc.booked_batch == "none":
        doc.booked_batch = None
        return 0
    now = datetime.now(timezone.utc)
    n = 0
    rows = (await c.db.execute(select(Entry).where(Entry.business_id == c.biz.id, Entry.deleted_at.is_(None)))).scalars()
    for e in rows:
        v = e.values_json or {}
        if v.get("batch") == doc.booked_batch and (v.get("doc_id") in (None, doc.id)):
            e.deleted_at = now
            n += 1
    doc.booked_batch = None
    return n


async def finalize(c: C, doc: Document, how: str = "share", payment: str | None = None) -> Document:
    """Print / Share / 'haan' makes the document final and books it — once (idempotent)."""
    if doc.status == "cancelled":
        raise SheetError("This document was cancelled")
    if doc.status != "quotation":
        await book(c, doc, payment)
        doc.status = "final"
    data = dict(doc.data_json or {})
    data.setdefault("finalized_by", how)
    doc.data_json = data
    doc.updated_at = datetime.now(timezone.utc)
    await c.db.commit()
    return doc


async def cancel(c: C, doc: Document) -> Document:
    await unbook(c, doc)
    doc.status = "cancelled"
    await c.db.commit()
    return doc


# ── voice edits ───────────────────────────────────────────────────────────────────────────
EDIT_SET = r"(?:karo|kar do|kardo|karna|kar|करो|कर दो|करा|कर|set|make it|ho|chahiye)"
REMOVE = ("hata do", "hatao", "hata", "nikalo", "nikal do", "remove", "delete", "हटा दो", "हटाओ", "हटा", "काढा",
          "काढून टाका", "mat likho")
DISCOUNT = ("discount", "chhoot", "chhut", "छूट", "सूट", "kam karo", "less")
ADVANCE = ("advance", "एडवांस", "ॲडव्हान्स", "पेशगी", "agrim")
PAID_W = ("mil gaye", "mile", "mila", "jama", "paid", "de diye", "diye", "मिले", "जमा", "मिळाले", "दिले")
NAME_W = re.compile(r"(?:naam|name|नाम|नाव)\s+(.+?)\s*(?:likho|karo|kar do|लिखो|करो|लिहा|hai|है)?$", re.IGNORECASE)
ADD_W = ("add", "aur", "jodo", "jod do", "daalo", "dalo", "जोड़ो", "डालो", "और", "आणि", "टाका")
RATE_W = ("rate", "rupaye", "rupay", "rs", "₹", "daam", "रेट", "रुपये", "दर", "किमत", "का भाव", "bhav")
PAYMENT_W = {"credit": ("udhaar", "udhar", "उधार", "उधारी", "credit", "khate"), "cash": ("cash", "nakad", "नकद", "रोख"),
             "upi": ("upi", "gpay", "phonepe", "paytm", "online")}


def _line_for(lines: list[dict], text: str) -> int:
    low = text.lower()
    best, idx = 0.0, -1
    for i, l in enumerate(lines):
        n = l["name"].lower()
        if n and re.search(rf"(?<![\wऀ-ॿ]){re.escape(n)}(?![\wऀ-ॿ])", low):
            return i
    stop = {"the", "thi", "tha", "hai", "ne", "ko", "ka", "ki", "ke", "se", "pe", "par", "aur", "kal", "aaj", "karo", "kar",
            "do", "diye", "diya", "rupaye", "rupay"}
    for i, l in enumerate(lines):
        n = l["name"].lower()
        first = n.split()[0] if n.split() else n
        for w in re.findall(r"[\wऀ-ॿ-]+", low):
            if len(w) < 3 or w in stop or w.isdigit():
                continue
            sc = store.name_score(w, first)
            if sc > best:
                best, idx = sc, i
    return idx if best >= 0.9 else -1


def parse_edit(text: str, lines: list[dict]) -> list[dict]:
    """Rule-based edit ops: set_qty, set_rate, remove, add, discount, advance, paid, name, payment."""
    low = " ".join((text or "").lower().replace(",", " ").split())
    nums = numbers_in(low)
    ops: list[dict] = []
    m = NAME_W.search(text.strip())
    if m and not nums:
        return [{"op": "name", "value": m.group(1).strip(" .")}]
    if any(w in low for w in DISCOUNT) and nums:
        return [{"op": "discount", "value": nums[0]}]
    short = len(low.split()) <= 5  # "advance 300 tha", "300 mil gaye" — not "Suresh ne 300 diye"
    if any(w in low for w in ADVANCE) and nums and short:
        return [{"op": "advance", "value": nums[0]}]
    idx = _line_for(lines, low)
    if idx >= 0 and any(w in low for w in REMOVE):
        return [{"op": "remove", "index": idx}]
    if idx >= 0 and nums and any(w in low for w in RATE_W) and not re.search(r"\b(kilo|kg|litre|liter|packet|meter)\b", low):
        return [{"op": "set_rate", "index": idx, "value": nums[-1]}]
    if idx >= 0 and nums and (re.search(EDIT_SET, low) or len(low.split()) <= 4) and not any(w in low for w in ADD_W):
        unit = re.search(r"\d+(?:\.\d+)?\s*([^\d\s]+)", low)
        return [{"op": "set_qty", "index": idx, "value": nums[0],
                 "unit": profiles.unit_of(unit.group(1)) if unit and profiles.unit_of(unit.group(1)) in profiles.units() else ""}]
    if any(w in low for w in PAID_W) and nums and idx < 0 and short and len(low.split()) <= 4:
        return [{"op": "paid", "value": nums[0]}]
    for mode, words in PAYMENT_W.items():
        if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low) for w in words) and not nums:
            return [{"op": "payment", "value": mode}]
    if nums and any(w in low for w in ADD_W):
        # "Parle-G 2 packet aur add karo" -> name = words that are not numbers/units/edit words
        stop = set(ADD_W) | {"karo", "kar", "do", "bhi", "also", "करो", "भी"}
        words = [w for w in re.findall(r"[^\s\d]+", low) if w not in stop and not profiles.unit_of(w) in profiles.units()]
        name = " ".join(words[:3]).strip()
        unit = next((profiles.unit_of(w) for w in low.split() if profiles.unit_of(w) in profiles.units()), "")
        if name:
            ops.append({"op": "add", "name": name, "qty": nums[0], "unit": unit})
    return ops


async def parse_edit_ai(text: str, lines: list[dict]) -> list[dict]:
    """Gemini only maps the sentence to ops; every number must be one the owner said."""
    said = set(numbers_in(text))
    try:
        data = await gemini.json_call(
            "You turn an Indian shop owner's spoken change to a bill into JSON ops. Ops: set_qty{index,value,unit}, "
            "set_rate{index,value}, remove{index}, add{name,qty,unit}, discount{value}, advance{value}, paid{value}, "
            "name{value}, payment{value: credit|cash|upi}. index = position in LINES. Never invent numbers. "
            "Return {\"ops\": [...]}",
            f"LINES: {[l['name'] for l in lines]}\nOWNER SAID: {text}", max_tokens=400)
    except gemini.GeminiError:
        return []
    ops = []
    for op in (data or {}).get("ops") or []:
        if not isinstance(op, dict):
            continue
        v = op.get("value", op.get("qty"))
        if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) not in said:
            continue  # a number nobody said is dropped (rule 1)
        ops.append(op)
    return ops


def apply_ops(doc: Document, ops: list[dict]) -> bool:
    lines = [dict(l) for l in doc.lines_json or []]
    data = dict(doc.data_json or {})
    changed = False
    for op in ops:
        kind = op.get("op")
        i = op.get("index", -1)
        if kind in ("set_qty", "set_rate", "remove") and not (isinstance(i, int) and 0 <= i < len(lines)):
            continue
        if kind == "set_qty" and float(op["value"]) > 0:
            lines[i]["qty"] = float(op["value"])
            if op.get("unit"):
                lines[i]["unit"] = op["unit"]
            changed = True
        elif kind == "set_rate":
            lines[i]["rate"] = float(op["value"])
            changed = True
        elif kind == "remove":
            lines.pop(i)
            changed = True
        elif kind == "add" and op.get("name"):
            lines.append({"name": str(op["name"]), "qty": float(op.get("qty") or 1), "unit": op.get("unit") or "",
                          "rate": float(op["rate"]) if op.get("rate") is not None else None})
            changed = True
        elif kind == "discount":
            doc.discount = float(op["value"])
            changed = True
        elif kind == "advance":
            doc.advance = float(op["value"])
            changed = True
        elif kind == "paid":
            doc.paid = float(op["value"])
            changed = True
        elif kind == "name" and op.get("value"):
            data["customer_name"] = str(op["value"])[:80]
            changed = True
        elif kind == "payment" and op.get("value") in ("credit", "cash", "upi"):
            data["payment"] = op["value"]
            changed = True
    doc.lines_json = lines
    doc.data_json = data
    return changed


async def edit(c: C, doc: Document, text: str = "", ops: list[dict] | None = None) -> tuple[Document, list[str]]:
    """Apply a voice / tap edit: new version, recomputed totals, re-booked if it was booked,
    new PDF. Returns the document and the names of lines still missing a price."""
    if doc.status == "cancelled":
        raise SheetError("This document was cancelled")
    if ops is None:
        ops = parse_edit(text, doc.lines_json or [])
        if not ops and text:
            ops = await parse_edit_ai(text, doc.lines_json or [])
    if not ops:
        return doc, []
    was_booked = bool(doc.booked_batch and doc.booked_batch != "none")
    payment = (doc.data_json or {}).get("payment")
    if not apply_ops(doc, ops):
        return doc, []
    if any(op.get("op") == "name" for op in ops):
        name = (doc.data_json or {}).get("customer_name")
        found = store.match_people(name, c.people) if name else []
        if len(found) == 1:
            doc.person_id = found[0].id
    stock = await inventory.items(c)
    missing = []
    lines = [dict(l) for l in doc.lines_json or []]
    for l in lines:
        if l.get("rate") is None:
            p = await price_for(c, doc.kind or "sale_bill", l["name"], stock)
            if p is None:
                missing.append(l["name"])
            else:
                l["rate"] = p
    doc.lines_json = lines
    if missing:
        await c.db.commit()
        return doc, missing
    if was_booked:
        await unbook(c, doc)
    doc.version = (doc.version or 1) + 1
    res = totals(doc)
    doc.total = doc.due = res.value
    if was_booked:
        await book(c, doc, payment)
    doc.updated_at = datetime.now(timezone.utc)
    await render(c, doc)
    await c.db.commit()
    return doc, []


# ── activity (check existing data first) ──────────────────────────────────────────────────
async def find_activity(c: C, person: Person, period: dict, kind: str) -> dict:
    """What is already in the books for this person and period, as bill lines (not re-booked)."""
    rows = await store.entries(c.db, c.biz.id, person_id=person.id)
    lines, advance, notes = [], 0.0, []
    if kind in ("tailor_bill", "order_slip"):
        orders = {r.id for r in c.kinds("order")}
        meas = {r.id for r in c.kinds("measure")}
        stock = None
        for e in sorted(rows, key=lambda x: x.occurred_at):
            v = e.values_json or {}
            if e.register_id in orders and v.get("status") != "delivered":
                rate = v.get("price")
                if not rate:
                    stock = stock if stock is not None else []
                    rate = await price_for(c, kind, v.get("item", ""), stock)
                lines.append({"name": v.get("item", ""), "qty": float(v.get("qty") or 1), "unit": "",
                              "rate": float(rate) if rate is not None else None, "source_entry_id": e.id})
                if v.get("due"):
                    notes.append(f"{_w('delivery', base_lang(c.lang))}: {v['due']}")
        paid_in = sum(-float(e.delta or 0) for e in rows if float(e.delta or 0) < 0)
        advance = round(paid_in, 2)
        m = next((e for e in rows if e.register_id in meas), None)
        if m:
            parts = [f"{k} {fmt_num(v)}" for k, v in (m.values_json or {}).items() if isinstance(v, (int, float))]
            if parts:
                notes.append(f"{_w('measure', base_lang(c.lang))}: " + ", ".join(parts[:6]))
        return {"lines": lines, "advance": advance, "notes": list(dict.fromkeys(notes))}
    start, end = period["start"], period["end"]
    in_period = [e for e in rows if start <= _aware(e.occurred_at).astimezone(IST) < end]
    for e in sorted(in_period, key=lambda x: x.occurred_at):
        v = e.values_json or {}
        if v.get("doc_id"):
            continue  # already on a bill
        reg = c.reg_by_id(e.register_id)
        if reg and reg.kind == "ledger" and float(e.delta or 0) > 0:
            label = v.get("item") or v.get("note") or word(W["goods"], c.lang)
            qty = float(v.get("qty") or 1) if v.get("item") else 1.0
            rate = round(float(e.amount or e.delta) / qty, 2) if qty else float(e.amount or 0)
            lines.append({"name": label, "qty": qty, "unit": v.get("unit") or "", "rate": rate, "source_entry_id": e.id})
        elif reg and reg.kind == "ledger" and float(e.delta or 0) < 0:
            advance += -float(e.delta)
    return {"lines": lines, "advance": round(advance, 2), "notes": notes}


# ── labour bill (contractor, weekly) ──────────────────────────────────────────────────────
async def labour_week(c: C, period: dict, site_name: str | None = None) -> Document | None:
    reg = next(iter(c.kinds("attendance")), None)
    if reg is None:
        return None
    rows = await store.entries(c.db, c.biz.id, [reg.id], start=period["start"], end=period["end"])
    site = None
    if site_name:
        site = ledger.find_site_in(site_name, await ledger.all_sites(c))
        if site:
            rows = [e for e in rows if (e.values_json or {}).get("site_id") == site.id]
    settings = c.reg_models[reg.id].settings_json or {}
    wage = float(settings.get("wage") or profiles.of(c.biz).get("default_wage") or 0)
    per: dict[str, dict] = {}
    for e in rows:
        v = e.values_json or {}
        p = c.person_by_id(e.person_id)
        name = p.name if p else word({"hi": "मजदूर (गिनती)", "mr": "मजूर (संख्या)", "en": "Workers (count)"}, c.lang)
        r = per.setdefault(name, {"worker": name, "full": 0.0, "half": 0.0, "person_id": e.person_id})
        if v.get("count"):
            r["full"] += float(v["count"])
        elif v.get("status") == "present":
            r["full"] += 1
        elif v.get("status") == "half":
            r["half"] += 1
    if not per:
        return None
    advances: dict[str, float] = {}
    for name, r in per.items():
        if r["person_id"]:
            paid = await store.entries(c.db, c.biz.id, person_id=r["person_id"], start=period["start"], end=period["end"])
            advances[name] = round(sum(float(e.delta) for e in paid if float(e.delta or 0) > 0), 2)
    res = calc.weekly_labour(list(per.values()), wage, advances)
    lang = base_lang(c.lang)
    notes = [f"{_w('site', lang)}: {site.name}"] if site else []
    data = {"workers": res.lines, "formula": res.working, "period_label": period_label(period, lang), "notes": notes,
            "wage": wage}
    doc = Document(business_id=c.biz.id, type="labour_bill", kind="labour_bill", status="final", version=1,
                   lines_json=[], data_json={**data, "number": await _number(c, "labour_bill")}, total=res.value,
                   due=res.value, site_id=site.id if site else None, updated_at=datetime.now(timezone.utc))
    c.db.add(doc)
    await c.db.flush()
    await render(c, doc)
    await c.db.commit()
    return doc


# ── quotation -> bill ─────────────────────────────────────────────────────────────────────
async def from_quotation(c: C, quote: Document) -> Document:
    person = c.person_by_id(quote.person_id)
    kind = "tailor_bill" if profiles.can(c.biz, "orders_with_measurements") else "client_bill"
    doc = await create(c, kind, person, quote.lines_json or [], "draft", discount=quote.discount or 0,
                       data={"customer_name": (quote.data_json or {}).get("customer_name", ""),
                             "notes": (quote.data_json or {}).get("notes", [])}, parent_id=quote.id,
                       site_id=quote.site_id)
    await c.db.commit()
    return doc


async def latest(c: C, person_id: str | None, kind: str) -> Document | None:
    q = select(Document).where(Document.business_id == c.biz.id, Document.kind == kind)
    if person_id:
        q = q.where(Document.person_id == person_id)
    return (await c.db.execute(q.order_by(Document.created_at.desc()).limit(1))).scalar_one_or_none()


async def list_docs(c: C, limit: int = 100, kind: str = "") -> list[dict]:
    q = select(Document).where(Document.business_id == c.biz.id)
    if kind:
        q = q.where(Document.kind == kind)
    rows = (await c.db.execute(q.order_by(Document.created_at.desc()).limit(limit))).scalars().all()
    out = []
    for d in rows:
        adopt(d)
        try:
            out.append(doc_json(c, d))
        except Exception:  # an odd legacy row never breaks the list
            log.warning("document %s could not be listed", d.id)
    return out


# ── the card every document turn returns: Preview · Print · Share ────────────────────────
def doc_card(c: C, doc: Document, speak: str) -> Out:
    from app.services import tools

    j = doc_json(c, doc)
    person = c.person_by_id(doc.person_id)
    rlang = c.recipient_lang(person)
    from app.services.messages import say as _say
    msg = _say("reply_bill", rlang, greeting=tools._greeting(c, rlang), name=(j["customer"].split()[0] if j["customer"] else ""),
               amount=fmt_money(j["due"] if j["due"] > 0 else j["gross"]), link=j["url"])
    share = tools.send_actions(c, person, msg, j["url"])
    acts = [{"id": "preview", "label": word({"hi": "देखें", "mr": "पहा", "en": "Preview"}, c.lang), "document_id": doc.id},
            {"id": "print", "label": word({"hi": "प्रिंट", "mr": "प्रिंट", "en": "Print"}, c.lang), "document_id": doc.id},
            *[{**a, "document_id": doc.id} for a in share]]
    lines = [{"label": f"{fmt_num(l['qty'])} {l.get('unit') or ''} × {l['name']}".replace("  ", " "),
              "value": fmt_money(l["amount"])} for l in j["lines"][:12]]
    if doc.kind == "labour_bill":
        lines = [{"label": f"{w['worker']} · {fmt_num(w['full'])}" + (f" + {fmt_num(w['half'])}/2" if w.get("half") else ""),
                  "value": fmt_money(w["pay"])} for w in j["workers"][:12]]
    card = {"title": j["customer"] or speak, "value": fmt_money(j["due"]), "caption": j["number"] + (f" v{j['version']}" if j["version"] > 1 else ""),
            "working": (totals(doc).working if doc.kind != "labour_bill" else (doc.data_json or {}).get("formula", "")),
            "tone": "owed" if j["due"] > 0 else "received", "document_id": doc.id, "lines": lines,
            "kind": "document", "gross": j["gross"], "due": j["due"]}
    c.session["doc"] = doc.id
    return Out("document", output_mode="card", speak_text=speak, card=card, actions=acts, document=j, chime=True)


def ready_text(c: C, doc: Document) -> str:
    j = doc_json(c, doc)
    title = documents._l(documents.TITLES.get(doc.kind or "bill", documents.TITLES["bill"]), base_lang(c.lang))
    due = _s("due_part", c.lang, due=fmt_money(j["due"])) if 0 < j["due"] != j["gross"] else ""
    return _s("ready", c.lang, name=j["customer"] or "", title=title, amount=fmt_money(j["gross"]), due=due).strip()


def edited_text(c: C, doc: Document) -> str:
    j = doc_json(c, doc)
    due = _s("due_part", c.lang, due=fmt_money(j["due"])) if 0 < j["due"] != j["gross"] else ""
    return _s("edited", c.lang, amount=fmt_money(j["gross"]), due=due)
