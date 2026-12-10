"""Paisa (Feature G): read and calculate only — SpeakBook never moves money or gives loans.

Summary (money in / out, profit = sales − cost of goods sold − expenses, cash vs UPI), Lena
(receivables with ageing, payments applied oldest first), Dena (supplier payables), galla milao
(end-of-day cash), monthly report PDF, the UPI payments inbox and scheduled reminders.

Every figure comes from calc over stored entries and stock movements, with its working
("kaise nikla?").

Ledger sign convention (personas.py): delta > 0 = the person owes the business more; delta < 0 =
the person paid, or the business owes them (a purchase on credit has flow "purchase").
"""

import hashlib
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.clock import now_ist
from app.models import Business, Document, Entry, Notification, PaymentInbox, Purchase, Reminder
from app.services import calc, documents, ledger, store
from app.services.calc import IST
from app.services.messages import base_lang, word
from app.services.numbers import fmt_money, fmt_num
from app.services.sheets import NotFound, SheetError
from app.services.turnctx import C

T = {
    "sales": {"hi": "बिक्री", "mr": "विक्री", "en": "Sales"},
    "purchases": {"hi": "खरीद", "mr": "खरेदी", "en": "Purchases"},
    "expenses": {"hi": "खर्चा", "mr": "खर्च", "en": "Expenses"},
    "cogs": {"hi": "बिके माल की लागत", "mr": "विकलेल्या मालाची किंमत", "en": "Cost of goods sold"},
    "profit": {"hi": "मुनाफ़ा", "mr": "नफा", "en": "Profit"},
    "collected": {"hi": "वसूली", "mr": "वसुली", "en": "Collected"},
    "dues": {"hi": "बाकी (लेना)", "mr": "बाकी (येणे)", "en": "Dues to collect"},
    "payables": {"hi": "देना", "mr": "देणे", "en": "To pay"},
    "on_time": {"hi": "समय पर भुगतान", "mr": "वेळेवर भरणा", "en": "On-time payment rate"},
    "money_in": {"hi": "पैसे आए", "mr": "पैसे आले", "en": "Money in"},
    "money_out": {"hi": "पैसे गए", "mr": "पैसे गेले", "en": "Money out"},
}


def _w(k: str, lang: str) -> str:
    return word(T[k], lang)


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=IST)


def _flow(e: Entry) -> str:
    return str((e.values_json or {}).get("flow") or "")


def _payment(e: Entry) -> str:
    p = str((e.values_json or {}).get("payment") or "").lower()
    return "upi" if p == "upi" else "cash"


async def _all(c: C, start: datetime | None = None, end: datetime | None = None) -> list[Entry]:
    return await store.entries(c.db, c.biz.id, start=start, end=end)


def _classify(c: C, e: Entry) -> str:
    """sale_cash | sale_credit | received | paid_out | expense | purchase_credit | milk_cost | other."""
    reg = c.reg_by_id(e.register_id)
    if reg is None:
        return "other"
    if reg.kind == "money":
        return "expense" if reg.key == "expenses" else "sale_cash"
    if reg.kind == "ledger":
        d = float(e.delta or 0)
        f = _flow(e)
        if f == "purchase":
            return "purchase_credit"
        if d > 0 and f == "out":
            return "paid_out"
        if d > 0:
            return "sale_credit"
        if d < 0:
            return "received"
    if reg.kind == "order" and float(e.delta or 0) > 0:
        return "sale_credit"
    if reg.kind == "collection":
        return "milk_cost"
    return "other"


async def summary(c: C, period: str = "today") -> dict:
    start, end = calc.period_range(period)
    rows = await _all(c, start, end)
    lang = base_lang(c.lang)
    sales_cash = sales_credit = received = paid_out = expenses = milk_cost = 0.0
    cash_in = upi_in = 0.0
    for e in rows:
        k = _classify(c, e)
        amt = float(e.amount or 0)
        if k == "sale_cash":
            sales_cash += amt
            if _payment(e) == "upi":
                upi_in += amt
            else:
                cash_in += amt
        elif k == "sale_credit":
            sales_credit += abs(float(e.delta))
        elif k == "received":
            received += -float(e.delta)
            if _payment(e) == "upi":
                upi_in += -float(e.delta)
            else:
                cash_in += -float(e.delta)
        elif k == "paid_out":
            paid_out += float(e.delta)
        elif k == "expense":
            expenses += amt
        elif k == "milk_cost":
            milk_cost += amt
    # Cost of goods sold: what left the stock on a sale / bill × its last purchase price.
    items = {i["id"]: i for i in await ledger.levels(c)} if ledger.stock_regs(c) else {}
    sold = []
    if items:
        for m in await ledger.live_moves(c):
            if m["type"] == "out" and m["source"] in ("sale", "document") and start <= m["occurred_at"].astimezone(IST) < end:
                sold.append({"qty": m["qty"], "buy_price": (items.get(m["item_id"]) or {}).get("buy_price")})
    cg = calc.cogs(sold)
    purchases = sum(p.total_computed for p in (await c.db.execute(select(Purchase).where(
        Purchase.business_id == c.biz.id, Purchase.status == "confirmed"))).scalars()
        if start.date().isoformat() <= (p.bill_date or "") < end.date().isoformat() or
        start <= _aware(p.created_at).astimezone(IST) < end)
    sales = round(sales_cash + sales_credit, 2)
    costs = round(expenses + milk_cost, 2)
    pr = calc.profit(sales, cg.value, costs)
    money_in = round(sales_cash + received, 2)
    money_out = round(expenses + paid_out, 2)
    return {
        "period": period,
        "money_in": money_in, "money_in_display": fmt_money(money_in),
        "money_in_how": f"{_w('sales', lang)} {fmt_num(sales_cash)} + {_w('collected', lang)} {fmt_num(received)}",
        "money_out": money_out, "money_out_display": fmt_money(money_out),
        "money_out_how": f"{_w('expenses', lang)} {fmt_num(expenses)} + {_w('payables', lang)} {fmt_num(paid_out)}",
        "sales": sales, "sales_display": fmt_money(sales),
        "sales_how": f"cash/UPI {fmt_num(sales_cash)} + udhaar {fmt_num(sales_credit)}",
        "cogs": cg.value, "cogs_missing": cg.lines[0]["missing_cost"],
        "expenses": round(costs, 2), "purchases": round(purchases, 2), "purchases_display": fmt_money(purchases),
        "profit": pr.value, "profit_display": fmt_money(pr.value),
        "profit_how": f"{_w('sales', lang)} − {_w('cogs', lang)} − {_w('expenses', lang)}: {pr.working}",
        "profit_complete": cg.lines[0]["missing_cost"] == 0,
        "cash": round(cash_in, 2), "upi": round(upi_in, 2),
        "cash_display": fmt_money(cash_in), "upi_display": fmt_money(upi_in),
    }


async def _by_person(c: C) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for e in await _all(c):
        if e.person_id and float(e.delta or 0):
            out.setdefault(e.person_id, []).append(store.as_dict(e))
    return out


async def receivables(c: C) -> dict:
    people = []
    buckets = {"0-7": 0.0, "8-30": 0.0, "30+": 0.0}
    for pid, rows in (await _by_person(c)).items():
        bal = round(sum(r["delta"] for r in rows), 2)
        p = c.person_by_id(pid)
        if p is None or bal <= 0.5:
            continue
        ag = calc.ageing(rows)
        for k in buckets:
            buckets[k] = round(buckets[k] + ag["buckets"][k], 2)
        people.append({"person_id": pid, "name": p.name, "due": bal, "due_display": fmt_money(bal),
                       "oldest_days": ag["oldest_days"], "buckets": ag["buckets"], "open": ag["open"][:10],
                       "phone": p.whatsapp or p.phone or ""})
    people.sort(key=lambda x: (-x["oldest_days"], -x["due"]))
    total = round(sum(p["due"] for p in people), 2)
    return {"total": total, "total_display": fmt_money(total), "count": len(people), "buckets": buckets,
            "people": people}


async def payables(c: C) -> dict:
    people = []
    for pid, rows in (await _by_person(c)).items():
        bal = round(sum(r["delta"] for r in rows), 2)
        p = c.person_by_id(pid)
        if p is None or bal >= -0.5:
            continue
        flipped = [{**r, "delta": -r["delta"]} for r in rows]
        ag = calc.ageing(flipped)
        people.append({"person_id": pid, "name": p.name, "role": p.role or "", "due": -bal, "due_display": fmt_money(-bal),
                       "oldest_days": ag["oldest_days"], "buckets": ag["buckets"], "phone": p.whatsapp or p.phone or ""})
    people.sort(key=lambda x: (-x["oldest_days"], -x["due"]))
    total = round(sum(p["due"] for p in people), 2)
    return {"total": total, "total_display": fmt_money(total), "count": len(people), "people": people}


# ── galla milao ───────────────────────────────────────────────────────────────────────────
GALLA = {
    "ok": {"hi": "गल्ला मिल गया: {counted}। हिसाब से भी {expected}।", "mr": "गल्ला जुळला: {counted}.",
           "en": "Cash matches: {counted}."},
    "short": {"hi": "{diff} कम है। हिसाब से {expected} होने चाहिए थे। क्या किसी ने कैश दिया था जो लिखा नहीं?",
              "mr": "{diff} कमी आहेत. हिशोबाने {expected} असायला हवे. कोणी रोख दिले होते जे लिहिले नाही?",
              "en": "{diff} short. Expected {expected}. Did someone pay cash that was not written?"},
    "extra": {"hi": "{diff} ज़्यादा है। हिसाब से {expected}। कोई बिक्री या वसूली लिखना रह गया?",
              "mr": "{diff} जास्त आहेत. हिशोबाने {expected}. एखादी विक्री लिहायची राहिली?",
              "en": "{diff} extra. Expected {expected}. Was a sale or payment not written?"},
}


async def galla(c: C, counted: float, opening: float | None = None) -> dict:
    """Expected cash = opening + cash sales + cash received − cash expenses (today)."""
    today = calc.now_ist().date().isoformat()
    prof = dict(c.biz.profile_json or {})
    last = prof.get("galla") or {}
    if opening is None:
        opening = float(last.get("closing") or 0) if last.get("date") and last.get("date") != today else \
            float(last.get("opening") or 0)
    s = await summary(c, "today")
    start, end = calc.period_range("today")
    cash_exp = sum(float(e.amount or 0) for e in await _all(c, start, end) if _classify(c, e) == "expense")
    cash_sales = s["cash"] - sum(-float(e.delta) for e in await _all(c, start, end)
                                 if _classify(c, e) == "received" and _payment(e) != "upi")
    cash_recv = s["cash"] - cash_sales
    res = calc.galla(opening, cash_sales, cash_recv, cash_exp, counted)
    info = res.lines[0]
    lang = c.lang
    key = "ok" if abs(res.value) < 1 else "short" if res.value < 0 else "extra"
    text = word(GALLA[key], lang).format(diff=fmt_money(abs(res.value)), expected=fmt_money(info["expected"]),
                                         counted=fmt_money(counted))
    prof["galla"] = {"date": today, "opening": opening, "closing": counted}
    c.biz.profile_json = prof
    await c.db.commit()
    return {"expected": info["expected"], "counted": counted, "difference": res.value, "working": res.working,
            "opening": opening, "cash_sales": round(cash_sales, 2), "cash_received": round(cash_recv, 2),
            "cash_expenses": round(cash_exp, 2), "speak_text": text, "status": key}


# ── monthly report ────────────────────────────────────────────────────────────────────────
def on_time_rate(rows: list[dict], start: datetime, end: datetime, days: int = 30) -> float | None:
    """Share (by amount) of credit given in [start, end) that was paid back within `days`,
    payments applied oldest first. None when no credit was given."""
    credits = [{"at": r["occurred_at"], "left": r["delta"], "amt": r["delta"], "ok": 0.0}
               for r in sorted(rows, key=lambda x: x["occurred_at"]) if r["delta"] > 0]
    pays = [r for r in sorted(rows, key=lambda x: x["occurred_at"]) if r["delta"] < 0]
    for p in pays:
        amt = -p["delta"]
        for cr in credits:
            if amt <= 0:
                break
            take = min(cr["left"], amt)
            if take > 0:
                cr["left"] -= take
                amt -= take
                if (p["occurred_at"] - cr["at"]).days <= days:
                    cr["ok"] += take
    window = [cr for cr in credits if start <= cr["at"].astimezone(IST) < end]
    given = sum(cr["amt"] for cr in window)
    if not given:
        return None
    return round(100 * sum(cr["ok"] for cr in window) / given, 1)


async def monthly_report(c: C, month: int | None = None) -> Document:
    from app.services import docflow

    now = calc.now_ist()
    start, end = calc.period_range("month", now, month=month or now.month)
    lang = base_lang(c.lang)
    rows = await _all(c, start, end)
    sales = sum(float(e.amount or 0) for e in rows if _classify(c, e) == "sale_cash") + \
        sum(float(e.delta) for e in rows if _classify(c, e) == "sale_credit")
    expenses = sum(float(e.amount or 0) for e in rows if _classify(c, e) in ("expense", "milk_cost"))
    collected = sum(-float(e.delta) for e in rows if _classify(c, e) == "received")
    purchases = sum(p.total_computed for p in (await c.db.execute(select(Purchase).where(
        Purchase.business_id == c.biz.id, Purchase.status == "confirmed"))).scalars()
        if start <= _aware(p.created_at).astimezone(IST) < end)
    items = {i["id"]: i for i in await ledger.levels(c)} if ledger.stock_regs(c) else {}
    sold = [{"qty": m["qty"], "buy_price": (items.get(m["item_id"]) or {}).get("buy_price")}
            for m in (await ledger.live_moves(c) if items else [])
            if m["type"] == "out" and m["source"] in ("sale", "document") and start <= m["occurred_at"].astimezone(IST) < end]
    cg = calc.cogs(sold)
    pr = calc.profit(round(sales, 2), cg.value, round(expenses, 2))
    rec = await receivables(c)
    pay = await payables(c)
    all_rows = []
    for pid, prow in (await _by_person(c)).items():
        all_rows.extend(prow)
    rate = on_time_rate(all_rows, start, end)
    table = [
        [_w("sales", lang), fmt_money(sales)], [_w("purchases", lang), fmt_money(purchases)],
        [_w("expenses", lang), fmt_money(expenses)], [_w("cogs", lang), fmt_money(cg.value)],
        [_w("profit", lang), fmt_money(pr.value)], [_w("collected", lang), fmt_money(collected)],
        [_w("dues", lang), fmt_money(rec["total"])], [_w("payables", lang), fmt_money(pay["total"])],
        [_w("on_time", lang), f"{fmt_num(rate)}%" if rate is not None else "-"],
    ]
    label = start.strftime("%b %Y")
    doc = Document(business_id=c.biz.id, type="report", kind="monthly_report", status="final", version=1,
                   lines_json=[], total=pr.value, due=pr.value,
                   data_json={"period_label": label, "number": await docflow._number(c, "monthly_report"),
                              "table": table, "formula": pr.working,
                              "figures": {"sales": round(sales, 2), "purchases": round(purchases, 2),
                                          "expenses": round(expenses, 2), "cogs": cg.value, "profit": pr.value,
                                          "collected": round(collected, 2), "dues": rec["total"], "payables": pay["total"],
                                          "on_time_rate": rate}},
                   updated_at=now_ist())
    c.db.add(doc)
    await c.db.flush()
    biz = {"name": c.biz.name, "city": c.biz.city, "state": c.biz.state, "phone": c.biz.phone, "upi_id": ""}
    html = documents.render_html("monthly_report", lang, c.rtl, biz, c.biz.owner_name or c.biz.name, label,
                                 [{"hi": "विवरण", "mr": "तपशील", "en": "Head"}.get(lang, "Head"),
                                  {"hi": "रकम", "mr": "रक्कम", "en": "Amount"}.get(lang, "Amount")],
                                 table, None, 0.0, pr.value, f"{_w('profit', lang)}: {pr.working}",
                                 number=doc.data_json["number"])
    doc.storage_path = await documents.store(f"{doc.id}-v1", html)
    await c.db.commit()
    return doc


# ── UPI payments inbox ────────────────────────────────────────────────────────────────────
UPI_APPS = {"com.google.android.apps.nbu.paisa.user": "Google Pay", "com.phonepe.app": "PhonePe",
            "net.one97.paytm": "Paytm", "in.org.npci.upiapp": "BHIM", "com.phonepe.app.business": "PhonePe Business",
            "com.google.android.apps.nbu.paisa.merchant": "Google Pay for Business", "com.paytm.business": "Paytm for Business"}
_AMOUNT = re.compile(r"(?:₹|rs\.?|inr)\s?([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE)
_PAYER = [re.compile(p, re.IGNORECASE) for p in (
    r"(?:received|got)\s+(?:₹|rs\.?|inr)?\s?[\d,.]+\s+from\s+([A-Za-z][A-Za-z .]{1,40}?)(?:\s+(?:on|via|to|ref|upi)\b|[.,]|$)",
    r"([A-Za-z][A-Za-z .]{1,40}?)\s+(?:has\s+)?(?:paid|sent)\s+you\s+(?:₹|rs\.?|inr)",
    r"from\s+([A-Za-z][A-Za-z .]{1,40}?)(?:\s+(?:on|via|ref|upi)\b|[.,]|$)",
    r"by\s+([A-Za-z][A-Za-z .]{1,40}?)(?:\s+(?:on|via|ref|upi)\b|[.,]|$)",
)]
_RECEIVED = re.compile(r"(received|credited|paid you|sent you|got|जमा|प्राप्त|मिले)", re.IGNORECASE)
_SENT = re.compile(r"(you paid|paid to|debited|sent to|payment of .* to)", re.IGNORECASE)


def parse_upi(text: str) -> dict | None:
    """'₹500 received from Ramesh Patil' -> {amount: 500, payer: 'Ramesh Patil'}. Only money
    RECEIVED; a payment the owner made is ignored."""
    t = " ".join((text or "").split())
    if not t or not _RECEIVED.search(t) or _SENT.search(t):
        return None
    m = _AMOUNT.search(t)
    if not m:
        return None
    try:
        amount = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    payer = ""
    for rx in _PAYER:
        pm = rx.search(t)
        if pm:
            payer = pm.group(1).strip(" .")
            break
    return {"amount": amount, "payer": payer.title() if payer.isupper() else payer}


async def inbox_add(c: C, source_app: str, raw_text: str, received_at: datetime | None = None,
                    amount: float | None = None, payer: str = "") -> PaymentInbox | None:
    parsed = parse_upi(raw_text) if amount is None else {"amount": amount, "payer": payer}
    if not parsed or parsed["amount"] <= 0:
        return None
    received_at = received_at or now_ist()
    fp = hashlib.sha256(f"{c.biz.id}|{source_app}|{raw_text}|{received_at.strftime('%Y%m%d%H%M')}".encode()).hexdigest()
    dup = (await c.db.execute(select(PaymentInbox).where(PaymentInbox.business_id == c.biz.id,
                                                         PaymentInbox.fingerprint == fp))).scalar_one_or_none()
    if dup:
        return dup
    row = PaymentInbox(business_id=c.biz.id, source_app=UPI_APPS.get(source_app, source_app)[:80],
                       amount=parsed["amount"], payer_name=parsed["payer"][:120], raw_text=raw_text[:300],
                       received_at=received_at, fingerprint=fp)
    if parsed["payer"]:
        found = store.match_people(parsed["payer"], c.people)
        rec = await receivables(c)
        owing = {p["person_id"] for p in rec["people"]}
        hits = [p for p in found if p.id in owing] or found
        if len(hits) == 1:
            row.matched_person_id = hits[0].id
            row.status = "suggested"
    c.db.add(row)
    await c.db.flush()
    if row.status == "suggested":
        p = c.person_by_id(row.matched_person_id)
        c.db.add(Notification(business_id=c.biz.id, kind="payment",
                              title=word({"hi": "पेमेंट आया", "mr": "पेमेंट आले", "en": "Payment received"}, c.lang),
                              body=word({"hi": "{name} ने {amount} दिए — खाते में जमा करें?",
                                         "mr": "{name} ने {amount} दिले — खात्यात जमा करू?",
                                         "en": "{name} paid {amount} — add to their account?"}, c.lang).format(
                                  name=p.name if p else row.payer_name, amount=fmt_money(row.amount)),
                              link=f"/finance?inbox={row.id}", data_json={"inbox_id": row.id}))
    await c.db.commit()
    return row


def inbox_json(c: C, r: PaymentInbox) -> dict:
    p = c.person_by_id(r.matched_person_id)
    return {"id": r.id, "source_app": r.source_app, "amount": r.amount, "amount_display": fmt_money(r.amount),
            "payer_name": r.payer_name, "matched_person_id": r.matched_person_id, "matched_name": p.name if p else "",
            "status": r.status, "received_at": _aware(r.received_at).astimezone(IST).isoformat()}


async def inbox(c: C, status: str = "") -> list[dict]:
    q = select(PaymentInbox).where(PaymentInbox.business_id == c.biz.id)
    if status:
        q = q.where(PaymentInbox.status == status)
    rows = (await c.db.execute(q.order_by(PaymentInbox.received_at.desc()).limit(100))).scalars().all()
    return [inbox_json(c, r) for r in rows]


async def inbox_apply(c: C, inbox_id: str, person_id: str | None = None) -> dict:
    """Owner confirmed: the payment goes into the person's account (UPI). Undo-able."""
    from app.services import tools

    r = await c.db.get(PaymentInbox, inbox_id)
    if r is None or r.business_id != c.biz.id:
        raise NotFound("Payment not found")
    if r.status == "applied":
        return {"applied": False, "already": True}
    pid = person_id or r.matched_person_id
    p = c.person_by_id(pid)
    if p is None:
        raise SheetError("Choose whose payment this is")
    reg = c.reg("udhaar") or next(iter(c.kinds("ledger")), None)
    if reg is None:
        raise SheetError("No account register")
    out = await tools.save_entries(c, [{"register_id": reg.id, "person": p.name, "amount": r.amount, "delta": -r.amount,
                                        "values": {"flow": "in", "payment": "upi", "inbox_id": r.id,
                                                   "note": f"UPI {r.source_app}".strip()}, "confidence": 1.0}])
    r.status, r.matched_person_id = "applied", p.id
    first = await c.db.get(Entry, out.entries[0]["id"]) if out.entries else None
    r.entry_batch = ((first.values_json or {}).get("batch") if first else "") or ""
    await c.db.commit()
    bal = sum(float(e.delta or 0) for e in await store.entries(c.db, c.biz.id, person_id=p.id))
    return {"applied": True, "person": p.name, "balance": round(bal, 2), "balance_display": fmt_money(abs(bal)),
            "card": out.card}


async def inbox_ignore(c: C, inbox_id: str) -> None:
    r = await c.db.get(PaymentInbox, inbox_id)
    if r is None or r.business_id != c.biz.id:
        raise NotFound("Payment not found")
    r.status = "ignored"
    await c.db.commit()


async def payment_came(c: C, name: str, days: int = 7) -> dict:
    """'Ramesh ka payment aaya kya?' — answered only from real payment alerts, never a screenshot."""
    since = now_ist() - timedelta(days=days)
    rows = (await c.db.execute(select(PaymentInbox).where(PaymentInbox.business_id == c.biz.id,
                                                          PaymentInbox.received_at >= since))).scalars().all()
    found = store.match_people(name, c.people)
    ids = {p.id for p in found}
    hits = [r for r in rows if r.matched_person_id in ids or (r.payer_name and store.name_score(r.payer_name.split()[0], name.split()[0]) >= 0.85)]
    return {"found": bool(hits), "payments": [inbox_json(c, r) for r in sorted(hits, key=lambda x: x.received_at, reverse=True)]}


# ── scheduled reminders ───────────────────────────────────────────────────────────────────
WEEKDAYS = {"monday": 0, "somvar": 0, "सोमवार": 0, "tuesday": 1, "mangalvar": 1, "मंगलवार": 1, "मंगळवार": 1,
            "wednesday": 2, "budhvar": 2, "बुधवार": 2, "thursday": 3, "guruvar": 3, "गुरुवार": 3,
            "friday": 4, "shukravar": 4, "शुक्रवार": 4, "saturday": 5, "shanivar": 5, "शनिवार": 5,
            "sunday": 6, "ravivar": 6, "itvar": 6, "रविवार": 6,
            # D44: the same days in other Indian languages (stems: "শুক্রবারের" matches "শুক্রবার")
            "সোমবার": 0, "মঙ্গলবার": 1, "বুধবার": 2, "বৃহস্পতিবার": 3, "শুক্রবার": 4, "শনিবার": 5, "রবিবার": 6,  # bn
            "સોમવાર": 0, "મંગળવાર": 1, "બુધવાર": 2, "ગુરુવાર": 3, "શુક્રવાર": 4, "શનિવાર": 5, "રવિવાર": 6,  # gu
            "ਸੋਮਵਾਰ": 0, "ਮੰਗਲਵਾਰ": 1, "ਬੁੱਧਵਾਰ": 2, "ਵੀਰਵਾਰ": 3, "ਸ਼ੁੱਕਰਵਾਰ": 4, "ਸ਼ਨੀਵਾਰ": 5, "ਐਤਵਾਰ": 6,  # pa
            "திங்கட்கிழமை": 0, "செவ்வாய்க்கிழமை": 1, "புதன்கிழமை": 2, "வியாழக்கிழமை": 3, "வெள்ளிக்கிழமை": 4, "சனிக்கிழமை": 5, "ஞாயிற்றுக்கிழமை": 6,  # ta
            "సోమవార": 0, "మంగళవార": 1, "బుధవార": 2, "గురువార": 3, "శుక్రవార": 4, "శనివార": 5, "ఆదివార": 6,  # te
            "ಸೋಮವಾರ": 0, "ಮಂಗಳವಾರ": 1, "ಬುಧವಾರ": 2, "ಗುರುವಾರ": 3, "ಶುಕ್ರವಾರ": 4, "ಶನಿವಾರ": 5, "ಭಾನುವಾರ": 6,  # kn
            "തിങ്കളാഴ്ച": 0, "ചൊവ്വാഴ്ച": 1, "ബുധനാഴ്ച": 2, "വ്യാഴാഴ്ച": 3, "വെള്ളിയാഴ്ച": 4, "ശനിയാഴ്ച": 5, "ഞായറാഴ്ച": 6,  # ml
            "ସୋମବାର": 0, "ମଙ୍ଗଳବାର": 1, "ବୁଧବାର": 2, "ଗୁରୁବାର": 3, "ଶୁକ୍ରବାର": 4, "ଶନିବାର": 5, "ରବିବାର": 6,  # or
            "منگل": 1, "بدھ": 2, "جمعرات": 3, "جمعہ": 4, "اتوار": 6}  # ur (not ہفتہ / پیر: also "week" / "foot")


def parse_schedule(text: str) -> str | None:
    low = (text or "").lower()
    hour = 10
    m = re.search(r"(\d{1,2})\s*(?:baje|बजे|vajta|वाजता|am|pm|o'?clock)", low)
    if m:
        hour = int(m.group(1)) % 24
        if "pm" in low and hour < 12:
            hour += 12
    for name, num in WEEKDAYS.items():
        if name in low:
            return f"weekly:{num}@{hour:02d}:00"
    if any(w in low for w in ("roz", "daily", "har din", "रोज़", "रोज", "दररोज")):
        return f"daily@{hour:02d}:00"
    m = re.search(r"(\d{1,2})\s*(?:tareekh|tarikh|तारीख|date)", low)
    if m or any(w in low for w in ("har mahine", "monthly", "हर महीने", "दर महिन्याला")):
        day = int(m.group(1)) if m else 1
        return f"monthly:{max(1, min(day, 28))}@{hour:02d}:00"
    return None


def next_run(schedule: str, after: datetime | None = None) -> datetime:
    after = (after or calc.now_ist()).astimezone(IST)
    at = schedule.split("@")[1] if "@" in schedule else "10:00"
    h, mnt = (int(x) for x in at.split(":"))
    base = after.replace(hour=h, minute=mnt, second=0, microsecond=0)
    if schedule.startswith("daily"):
        cand = base if base > after else base + timedelta(days=1)
    elif schedule.startswith("weekly"):
        wd = int(schedule.split(":")[1].split("@")[0])
        cand = base + timedelta(days=(wd - base.weekday()) % 7)
        if cand <= after:
            cand += timedelta(days=7)
    else:
        day = int(schedule.split(":")[1].split("@")[0])
        cand = base.replace(day=day)
        if cand <= after:
            m = cand.month % 12 + 1
            cand = cand.replace(year=cand.year + (cand.month == 12), month=m)
    return cand.astimezone(IST)


async def reminder_add(c: C, person_name: str, schedule_text: str) -> Reminder:
    sched = parse_schedule(schedule_text)
    if not sched:
        raise SheetError("Kab yaad dilaun? (har Monday / roz / har mahine 1 tareekh)")
    found = store.match_people(person_name, c.people)
    if not found:
        raise SheetError(f"{person_name}: naam nahi mila")
    r = Reminder(business_id=c.biz.id, person_id=found[0].id, schedule=sched, template="payment",
                 next_run_at=next_run(sched))
    c.db.add(r)
    await c.db.commit()
    return r


def reminder_json(c: C, r: Reminder) -> dict:
    p = c.person_by_id(r.person_id)
    return {"id": r.id, "person_id": r.person_id, "person": p.name if p else "", "schedule": r.schedule,
            "next_run_at": _aware(r.next_run_at).astimezone(IST).isoformat() if r.next_run_at else None,
            "active": bool(r.active)}


async def reminders(c: C) -> list[dict]:
    rows = (await c.db.execute(select(Reminder).where(Reminder.business_id == c.biz.id))).scalars().all()
    return [reminder_json(c, r) for r in rows]


async def run_due_reminders(c: C, now: datetime | None = None) -> int:
    """Due reminders become notifications that open WhatsApp with the message ready (never sent)."""
    from app.services import tools
    from app.services.messages import say

    now = now or now_ist()
    rows = (await c.db.execute(select(Reminder).where(Reminder.business_id == c.biz.id, Reminder.active == 1))).scalars().all()
    made = 0
    for r in rows:
        if r.next_run_at is None or _aware(r.next_run_at) > now:
            continue
        p = c.person_by_id(r.person_id)
        if p is None:
            r.active = 0
            continue
        bal = round(sum(float(e.delta or 0) for e in await store.entries(c.db, c.biz.id, person_id=p.id)), 2)
        if bal > 0:
            rlang = c.recipient_lang(p)
            msg = say("reply_balance", rlang, greeting=tools._greeting(c, rlang), name=p.name.split()[0], amount=fmt_money(bal))
            phone = p.whatsapp or p.phone
            link = tools.wa_link(phone, msg) if phone else ""
            c.db.add(Notification(business_id=c.biz.id, kind="reminder",
                                  title=word({"hi": "याद दिलाने का समय", "mr": "आठवण करून द्या", "en": "Reminder time"}, c.lang),
                                  body=f"{p.name}: {fmt_money(bal)}", link=link or f"/person?id={p.id}",
                                  data_json={"person_id": p.id, "message": msg, "whatsapp": link}))
            made += 1
        r.next_run_at = next_run(r.schedule, now.astimezone(IST))
    await c.db.commit()
    return made


# ── notifications ─────────────────────────────────────────────────────────────────────────
async def notify(db, biz_id: str, kind: str, title: str, body: str, link: str = "", data: dict | None = None) -> Notification:
    n = Notification(business_id=biz_id, kind=kind, title=title[:200], body=body, link=link, data_json=data or {})
    db.add(n)
    await db.flush()
    from app.services import push
    await push.send(db, biz_id, n)
    return n


async def notifications(c: C, unread_only: bool = False) -> list[dict]:
    q = select(Notification).where(Notification.business_id == c.biz.id)
    if unread_only:
        q = q.where(Notification.read_at.is_(None))
    rows = (await c.db.execute(q.order_by(Notification.created_at.desc()).limit(50))).scalars().all()
    return [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link, "data": n.data_json or {},
             "read": n.read_at is not None, "created_at": _aware(n.created_at).astimezone(IST).isoformat()} for n in rows]


async def mark_read(c: C, ids: list[str]) -> None:
    now = now_ist()
    for n in (await c.db.execute(select(Notification).where(Notification.business_id == c.biz.id,
                                                            Notification.id.in_(ids)))).scalars():
        n.read_at = n.read_at or now
    await c.db.commit()


async def all_businesses(db) -> list[Business]:
    return list((await db.execute(select(Business))).scalars())
