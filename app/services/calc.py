"""All maths. Gemini output is never used as a number: totals, balances, wages and bills are
computed here from stored entries, and the working is returned alongside the result so the
owner can see it ("250 − 100 = 150").

Entries are plain dicts: amount, delta, values, occurred_at (aware datetime), person_id.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.core.clock import IST  # re-exported: calc.IST
from app.core.clock import now_ist as _clock_now
from app.services.numbers import fmt_money, fmt_num


MONTHS = {
    "january": 1, "jan": 1, "जनवरी": 1, "जानेवारी": 1, "february": 2, "feb": 2, "फरवरी": 2, "फेब्रुवारी": 2,
    "march": 3, "mar": 3, "मार्च": 3, "april": 4, "apr": 4, "अप्रैल": 4, "एप्रिल": 4, "may": 5, "मई": 5, "मे": 5,
    "june": 6, "jun": 6, "जून": 6, "july": 7, "jul": 7, "जुलाई": 7, "जुलै": 7, "august": 8, "aug": 8,
    "अगस्त": 8, "ऑगस्ट": 8, "september": 9, "sep": 9, "sept": 9, "सितंबर": 9, "सप्टेंबर": 9,
    "october": 10, "oct": 10, "अक्टूबर": 10, "ऑक्टोबर": 10, "november": 11, "nov": 11, "नवंबर": 11,
    "नोव्हेंबर": 11, "december": 12, "dec": 12, "दिसंबर": 12, "डिसेंबर": 12,
}


def now_ist() -> datetime:
    return _clock_now()


def period_range(period: str, now: datetime | None = None, month: int | None = None) -> tuple[datetime, datetime]:
    """[start, end) in IST for today | yesterday | week | month | all | month:<n>."""
    now = (now or now_ist()).astimezone(IST)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        return day, day + timedelta(days=1)
    if period == "yesterday":
        return day - timedelta(days=1), day
    if period == "week":
        start = day - timedelta(days=day.weekday())  # Monday
        return start, day + timedelta(days=1)
    if period == "month" or month:
        m = month or now.month
        year = now.year if m <= now.month else now.year - 1
        start = day.replace(year=year, month=m, day=1)
        end = start.replace(year=year + (m == 12), month=1 if m == 12 else m + 1)
        return start, end
    return datetime(2000, 1, 1, tzinfo=IST), day + timedelta(days=1)


def in_range(entries: list[dict], start: datetime, end: datetime) -> list[dict]:
    return [e for e in entries if start <= e["occurred_at"].astimezone(IST) < end]


@dataclass
class Result:
    value: float
    working: str = ""
    lines: list[dict] = field(default_factory=list)


def balance(entries: list[dict]) -> Result:
    """Person balance: sum of deltas. Working is 'owed − paid' (e.g. '250 − 100')."""
    pos = sum(e["delta"] for e in entries if e["delta"] > 0)
    neg = -sum(e["delta"] for e in entries if e["delta"] < 0)
    value = round(pos - neg, 2)
    if pos and neg:
        working = f"{fmt_num(pos)} − {fmt_num(neg)}"
    else:
        working = fmt_num(pos or neg)
    return Result(value, working)


def total(entries: list[dict], key: str = "amount") -> Result:
    vals = [_val(e, key) for e in entries]
    vals = [v for v in vals if v]
    value = round(sum(vals), 2)
    working = " + ".join(fmt_num(v) for v in vals) if 1 < len(vals) <= 6 else fmt_num(value)
    return Result(value, working)


def _val(e: dict, key: str) -> float:
    if key == "amount":
        return float(e.get("amount") or 0)
    v = (e.get("values") or {}).get(key)
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def person_days(entries: list[dict]) -> float:
    """Attendance: headcount entries add their count; per-person entries add 1 / 0.5 / 0."""
    days = 0.0
    for e in entries:
        v = e.get("values") or {}
        if v.get("count"):
            days += float(v["count"])
        elif v.get("status") == "present":
            days += 1
        elif v.get("status") == "half":
            days += 0.5
    return days


def absent_days(entries: list[dict]) -> int:
    return sum(1 for e in entries if (e.get("values") or {}).get("status") == "absent")


def stock_levels(entries: list[dict]) -> dict[str, dict]:
    """Per item: running quantity (a 'set' entry resets the level), unit and last rate."""
    levels: dict[str, dict] = {}
    for e in sorted(entries, key=lambda x: x["occurred_at"]):
        v = e.get("values") or {}
        item = str(v.get("item") or "").strip().lower()
        if not item:
            continue
        cur = levels.setdefault(item, {"qty": 0.0, "unit": v.get("unit") or "", "rate": 0.0})
        qty = float(v.get("qty") or 0)
        if v.get("set"):
            cur["qty"] = qty
        else:
            cur["qty"] += qty
        if v.get("unit"):
            cur["unit"] = v["unit"]
        if v.get("rate"):
            cur["rate"] = float(v["rate"])
    return levels


def labour_wage(entries: list[dict], rate: float, rate_type: str = "day", hours_per_day: float = 8,
                half_label: str = "half days", lang_days: str = "") -> Result:
    """22 full days × ₹700 + 3 half days × ₹350 = ₹16,450. Hourly rates use hours_per_day."""
    full = sum(1 for e in entries if (e.get("values") or {}).get("status") == "present")
    half = sum(1 for e in entries if (e.get("values") or {}).get("status") == "half")
    counts = sum(float((e.get("values") or {}).get("count") or 0) for e in entries)
    full += counts
    day_rate = rate * hours_per_day if rate_type == "hour" else rate
    half_rate = day_rate / 2
    value = round(full * day_rate + half * half_rate, 2)
    parts = [f"{fmt_num(full)} × {fmt_money(day_rate)}"]
    if half:
        parts.append(f"{fmt_num(half)} {half_label} × {fmt_money(half_rate)}")
    return Result(value, " + ".join(parts), [{"full_days": full, "half_days": half, "day_rate": day_rate}])


def bill(items: list[dict], paid: float = 0.0) -> Result:
    """items: [{name, qty, unit, price}] where price is per unit. Returns total due."""
    lines = []
    gross = 0.0
    for it in items:
        qty = float(it.get("qty") or 1)
        price = float(it.get("price") or 0)
        amount = round(qty * price, 2)
        gross += amount
        lines.append({**it, "qty": qty, "price": price, "amount": amount})
    gross = round(gross, 2)
    due = round(gross - paid, 2)
    working = " + ".join(f"{fmt_num(l['qty'])} × {fmt_num(l['price'])}" for l in lines)
    if paid:
        working = f"{working} − {fmt_num(paid)}" if working else f"− {fmt_num(paid)}"
    return Result(due, working, lines + [{"gross": gross, "paid": paid}])


def milk_statement(collections: list[dict], payments: list[dict]) -> Result:
    """Day-by-day litres, fat, rate, amount; total, paid, due (owed to the farmer)."""
    by_day: dict[str, dict] = defaultdict(lambda: {"litres": 0.0, "amount": 0.0, "fat": [], "rate": 0.0})
    for e in sorted(collections, key=lambda x: x["occurred_at"]):
        v = e.get("values") or {}
        d = e["occurred_at"].astimezone(IST).strftime("%d %b")
        row = by_day[d]
        row["litres"] += float(v.get("litres") or 0)
        row["amount"] += float(e.get("amount") or 0)
        if v.get("fat"):
            row["fat"].append(float(v["fat"]))
        row["rate"] = float(v.get("rate") or row["rate"])
    lines = []
    for d, row in by_day.items():
        fat = round(sum(row["fat"]) / len(row["fat"]), 1) if row["fat"] else None
        lines.append({"date": d, "litres": round(row["litres"], 2), "fat": fat, "rate": row["rate"],
                      "amount": round(row["amount"], 2)})
    gross = round(sum(l["amount"] for l in lines), 2)
    paid = round(sum(float(p.get("amount") or 0) for p in payments), 2)
    due = round(gross - paid, 2)
    working = f"{fmt_num(gross)} − {fmt_num(paid)}" if paid else fmt_num(gross)
    return Result(due, working, lines + [{"gross": gross, "paid": paid,
                                          "litres": round(sum(l["litres"] for l in lines), 2)}])


def maid_salary(attendance: list[dict], salary: float, days_in_month: int = 30) -> Result:
    absent = absent_days(attendance)
    per_day = salary / days_in_month if days_in_month else 0
    value = round(salary - absent * per_day, 0)
    working = f"{fmt_money(salary)} − {absent} × {fmt_money(round(per_day, 0))}" if absent else fmt_money(salary)
    return Result(value, working, [{"absent": absent, "per_day": per_day}])


def series_7d(entries: list[dict], key: str = "amount", now: datetime | None = None) -> list[float]:
    """Last 7 days (oldest first) for the register-card sparkline."""
    now = (now or now_ist()).astimezone(IST)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    out = [0.0] * 7
    for e in entries:
        d = (today - e["occurred_at"].astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)).days
        if 0 <= d < 7:
            if key == "count":
                out[6 - d] += person_days([e])
            else:
                out[6 - d] += abs(_val(e, key))
    return [round(v, 2) for v in out]


# ══ Finale: documents, purchases, stock ledger, ageing, profit, galla, milk rate ═════════════
def doc_totals(lines: list[dict], discount: float = 0.0, advance: float = 0.0, paid: float = 0.0) -> Result:
    """A bill: each line amount = qty × rate (recomputed), gross, − discount = net,
    − advance − paid = due. lines: [{name, qty, rate}] (rate per unit; `price` is accepted too)."""
    out, gross = [], 0.0
    for l in lines:
        qty = float(l.get("qty") if l.get("qty") not in (None, "") else 1)
        rate = l.get("rate") if l.get("rate") is not None else l.get("price")
        rate = float(rate or 0)
        amount = round(qty * rate, 2)
        gross += amount
        out.append({**l, "qty": qty, "rate": rate, "amount": amount})
    gross = round(gross, 2)
    discount = round(max(float(discount or 0), 0.0), 2)
    net = round(gross - discount, 2)
    advance = round(float(advance or 0), 2)
    paid = round(float(paid or 0), 2)
    due = round(net - advance - paid, 2)
    parts = [" + ".join(f"{fmt_num(l['qty'])} × {fmt_num(l['rate'])}" for l in out)] if out else ["0"]
    if discount:
        parts.append(f"− {fmt_num(discount)}")
    if advance:
        parts.append(f"− {fmt_num(advance)}")
    if paid:
        parts.append(f"− {fmt_num(paid)}")
    return Result(due, " ".join(parts) + f" = {fmt_num(due)}",
                  out + [{"gross": gross, "discount": discount, "net": net, "advance": advance, "paid": paid,
                          "due": due}])


def doc_summary(res: Result) -> dict:
    return res.lines[-1]


def purchase_check(lines: list[dict], bill_total: float | None, tolerance: float = 1.0) -> dict:
    """Recompute every line (qty × rate) and the bill total; Gemini's own amounts are kept only
    for comparison. A line whose printed amount differs from qty × rate by more than ₹1, or a sum
    that differs from the printed total by more than ₹1, is flagged."""
    out, total = [], 0.0
    for l in lines:
        qty = float(l.get("qty") or 0)
        rate = float(l.get("rate") or 0)
        printed = l.get("amount")
        try:
            printed = float(printed) if printed not in (None, "") else None
        except (TypeError, ValueError):
            printed = None
        if not rate and printed and qty:
            rate = round(printed / qty, 2)  # only the line total was printed
        amount = round(qty * rate, 2)
        total += amount
        out.append({**l, "qty": qty, "rate": rate, "amount": amount, "printed_amount": printed,
                    "amount_mismatch": printed is not None and abs(printed - amount) > tolerance})
    total = round(total, 2)
    diff = round(total - float(bill_total), 2) if bill_total not in (None, "", 0) else 0.0
    return {"lines": out, "total": total, "bill_total": bill_total, "difference": diff,
            "total_mismatch": abs(diff) > tolerance}


def stock_level(moves: list[dict]) -> float:
    """Running level from signed movements; an adjust with set_to resets the level (a count)."""
    level = 0.0
    for m in sorted(moves, key=lambda x: x["occurred_at"]):
        if m.get("type") == "adjust" and m.get("set_to") is not None:
            level = float(m["set_to"])
        else:
            level += float(m.get("qty") or 0)
    return round(level, 3)


def learned_min_qty(out_moves: list[dict], now: datetime | None = None, days: int = 14, cover_days: int = 3) -> float | None:
    """Default low-stock line: average daily use over the last 14 days × 3 days. None if unused."""
    now = (now or now_ist()).astimezone(IST)
    since = now - timedelta(days=days)
    used = sum(-float(m["qty"]) for m in out_moves if m["occurred_at"].astimezone(IST) >= since and float(m["qty"]) < 0)
    if used <= 0:
        return None
    return round(used / days * cover_days, 2)


def ageing(entries: list[dict], now: datetime | None = None) -> dict:
    """Dues of ONE person, paid oldest first (FIFO): what is still open and for how long.
    entries: that person's entries (delta > 0 = took on credit, < 0 = paid).
    Returns {"due", "open": [{date, amount, days}], "buckets": {"0-7", "8-30", "30+"}, "oldest_days"}."""
    now = (now or now_ist()).astimezone(IST)
    credits = [{"at": e["occurred_at"], "left": float(e["delta"])} for e in sorted(entries, key=lambda x: x["occurred_at"])
               if float(e.get("delta") or 0) > 0]
    paid = sum(-float(e["delta"]) for e in entries if float(e.get("delta") or 0) < 0)
    for c in credits:
        take = min(c["left"], paid)
        c["left"] = round(c["left"] - take, 2)
        paid = round(paid - take, 2)
    open_ = [{"date": c["at"].astimezone(IST).date().isoformat(), "amount": c["left"],
              "days": (now.date() - c["at"].astimezone(IST).date()).days} for c in credits if c["left"] > 0.004]
    buckets = {"0-7": 0.0, "8-30": 0.0, "30+": 0.0}
    for o in open_:
        key = "0-7" if o["days"] <= 7 else "8-30" if o["days"] <= 30 else "30+"
        buckets[key] = round(buckets[key] + o["amount"], 2)
    due = round(sum(o["amount"] for o in open_), 2)
    return {"due": due, "open": open_, "buckets": buckets, "advance": round(paid, 2),
            "oldest_days": max((o["days"] for o in open_), default=0)}


def profit(sales: float, cogs: float, expenses: float) -> Result:
    """Profit = sales − cost of goods sold (purchase prices) − expenses."""
    value = round(sales - cogs - expenses, 2)
    return Result(value, f"{fmt_num(sales)} − {fmt_num(cogs)} − {fmt_num(expenses)} = {fmt_num(value)}")


def cogs(sold: list[dict]) -> Result:
    """sold: [{qty, buy_price}] -> cost of the goods sold. Lines without a buy price are skipped
    and counted, so the screen can say the profit is incomplete."""
    total, missing = 0.0, 0
    for s in sold:
        bp = s.get("buy_price")
        if bp in (None, 0):
            missing += 1
            continue
        total += abs(float(s.get("qty") or 0)) * float(bp)
    return Result(round(total, 2), fmt_num(round(total, 2)), [{"missing_cost": missing}])


def galla(opening: float, cash_sales: float, cash_received: float, cash_expenses: float, counted: float) -> Result:
    """End of day: expected cash = opening + cash sales + cash received − cash expenses.
    value = counted − expected (negative = cash short)."""
    expected = round(opening + cash_sales + cash_received - cash_expenses, 2)
    diff = round(counted - expected, 2)
    working = (f"{fmt_num(opening)} + {fmt_num(cash_sales)} + {fmt_num(cash_received)} − {fmt_num(cash_expenses)}"
               f" = {fmt_num(expected)}")
    return Result(diff, working, [{"expected": expected, "counted": counted, "difference": diff}])


def milk_rate(chart: list[dict], fat: float | None, flat: float = 0.0) -> float:
    """Rate per litre from the fat rate chart (the highest row whose fat ≤ the sample's fat).
    No fat said or no chart: the flat rate."""
    if not chart or fat in (None, 0):
        return float(flat or 0)
    rows = sorted(chart, key=lambda r: float(r["fat"]))
    rate = float(rows[0]["rate"])
    for r in rows:
        if float(fat) + 1e-9 >= float(r["fat"]):
            rate = float(r["rate"])
    return rate


def weekly_labour(rows: list[dict], wage: float, advances: dict[str, float] | None = None) -> Result:
    """rows: [{worker, full, half}] per worker for the period. Pay = full × wage + half × wage/2 − advance."""
    advances = advances or {}
    out, total = [], 0.0
    for r in rows:
        w = float(r.get("wage") or wage)
        gross = round(float(r.get("full") or 0) * w + float(r.get("half") or 0) * w / 2, 2)
        adv = round(float(advances.get(r["worker"], 0)), 2)
        pay = round(gross - adv, 2)
        total += pay
        out.append({**r, "wage": w, "gross": gross, "advance": adv, "pay": pay})
    total = round(total, 2)
    return Result(total, " + ".join(fmt_num(o["pay"]) for o in out) if 1 < len(out) <= 6 else fmt_num(total),
                  out)
