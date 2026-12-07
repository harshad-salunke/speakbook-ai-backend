"""All maths. Gemini output is never used as a number: totals, balances, wages and bills are
computed here from stored entries, and the working is returned alongside the result so the
owner can see it ("250 − 100 = 150").

Entries are plain dicts: amount, delta, values, occurred_at (aware datetime), person_id.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.services.numbers import fmt_money, fmt_num

IST = timezone(timedelta(hours=5, minutes=30))

MONTHS = {
    "january": 1, "jan": 1, "जनवरी": 1, "जानेवारी": 1, "february": 2, "feb": 2, "फरवरी": 2, "फेब्रुवारी": 2,
    "march": 3, "mar": 3, "मार्च": 3, "april": 4, "apr": 4, "अप्रैल": 4, "एप्रिल": 4, "may": 5, "मई": 5, "मे": 5,
    "june": 6, "jun": 6, "जून": 6, "july": 7, "jul": 7, "जुलाई": 7, "जुलै": 7, "august": 8, "aug": 8,
    "अगस्त": 8, "ऑगस्ट": 8, "september": 9, "sep": 9, "sept": 9, "सितंबर": 9, "सप्टेंबर": 9,
    "october": 10, "oct": 10, "अक्टूबर": 10, "ऑक्टोबर": 10, "november": 11, "nov": 11, "नवंबर": 11,
    "नोव्हेंबर": 11, "december": 12, "dec": 12, "दिसंबर": 12, "डिसेंबर": 12,
}


def now_ist() -> datetime:
    return datetime.now(IST)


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
