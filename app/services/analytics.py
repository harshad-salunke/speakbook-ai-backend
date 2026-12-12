"""Business Intelligence engine (PRD "Business Intelligence layer").

Deterministic: every KPI, trend, comparison, forecast and insight is computed here from stored
entries and sheet rows. The Business Intelligence Agent may ask Gemini to phrase a summary,
but numbers are never taken from the model.

Money flows are read from voice registers:
  money register         -> in (out for `expenses`)
  ledger entry flow=in   -> in   (a customer paid, delta < 0)
  ledger entry flow=out  -> out  (we paid a farmer / worker / supplier)
  ledger entry flow=credit or delta > 0 -> credit given (goods on udhaar, not cash)
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.services import calc
from app.services.calc import IST
from app.services.numbers import fmt_money, fmt_num, singular_one
from app.services.personas import t


def title_in(d, lang: str) -> str:
    """KPI / insight text in the owner's language: written hi / mr / en, else the reviewed language pack
    (config.text_in, D44), so a Tamil owner reads Tamil KPI names, not English."""
    from app.services.config import text_in

    return text_in(d, lang)[0]

PERIODS = {"week": 7, "month": 30, "quarter": 90}
SEVERITY_ORDER = {"critical": 0, "warning": 1, "opportunity": 2, "good": 3, "info": 4}


@dataclass
class Flow:
    day: date
    kind: str  # in | out | credit
    amount: float
    register_key: str
    person_id: str | None = None


@dataclass
class Data:
    """Everything the engine reads, already loaded and scoped to one business."""
    today: date
    flows: list[Flow]
    balances: dict[str, float]  # person_id -> balance (>0: they owe us)
    people: dict[str, str]  # person_id -> name
    last_paid: dict[str, date]  # person_id -> last day they paid
    first_credit: dict[str, date]  # person_id -> first unpaid-credit day (approx.)
    stock: dict[str, dict]  # item -> {qty, unit, low, used_30d}
    expiry: list[dict] = field(default_factory=list)  # {label, qty, expiry_date: date}
    appointments: list[dict] = field(default_factory=list)  # {date: date, status}
    litres: list[tuple[date, float]] = field(default_factory=list)
    has_expenses: bool = True
    entry_count: int = 0
    # Trade-specific data (empty when the business has no such register)
    attendance: list[dict] = field(default_factory=list)  # {day, status, count, person_id}
    orders: list[dict] = field(default_factory=list)  # {day, due: date|None, status, person_id, item}
    collections: list[dict] = field(default_factory=list)  # {day, litres, fat, amount, person_id}
    supplier_paid: dict[str, float] = field(default_factory=dict)  # person_id -> paid to them (all time)
    last_entry: date | None = None
    entry_days: set = field(default_factory=set)  # days with any record (Guardian: record-keeping habit)


def order_due(day: date, due) -> date | None:
    """Order registers store the delivery as an ISO date or a day of the month ("15").
    A bare day before the order's own day means next month."""
    if due in (None, ""):
        return None
    s = str(due).strip()
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        pass
    try:
        dom = int(float(s))
    except ValueError:
        return None
    if not 1 <= dom <= 31:
        return None
    y, m = day.year, day.month
    if dom < day.day:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    for d in (dom, 30, 29, 28):  # 31st in a 30-day month -> last day
        try:
            return date(y, m, d)
        except ValueError:
            continue
    return None


def _day(d: datetime) -> date:
    return d.astimezone(IST).date()


def flows_from_entries(regs: list, entries: list[dict]) -> list[Flow]:
    by_id = {r.id: r for r in regs}
    out: list[Flow] = []
    for e in entries:
        reg = by_id.get(e["register_id"])
        if reg is None or not e["amount"]:
            continue
        d = _day(e["occurred_at"])
        amt = abs(float(e["amount"]))
        if reg.kind == "money":
            kind = "out" if reg.key == "expenses" or reg.spec.get("flow") == "out" else "in"
        elif reg.kind == "ledger":
            f = (e["values"] or {}).get("flow")
            if f == "in" or (not f and e["delta"] < 0):
                kind = "in"
            elif f == "out":
                kind = "out"
            else:
                kind = "credit"
        else:
            continue
        out.append(Flow(d, kind, amt, reg.key, e["person_id"]))
    return out


# ── helpers ───────────────────────────────────────────────────────────────────────────────
def _window(today: date, days: int, offset: int = 0) -> tuple[date, date]:
    end = today - timedelta(days=offset * days)
    return end - timedelta(days=days - 1), end


def _sum(flows: list[Flow], kind: str, start: date, end: date) -> float:
    return round(sum(f.amount for f in flows if f.kind == kind and start <= f.day <= end), 2)


def _daily(flows: list[Flow], kind: str, start: date, end: date) -> list[float]:
    n = (end - start).days + 1
    vals = [0.0] * n
    for f in flows:
        if f.kind == kind and start <= f.day <= end:
            vals[(f.day - start).days] += f.amount
    return [round(v, 2) for v in vals]


def _change(cur: float, prev: float) -> float | None:
    """% change, or None when there is no fair comparison: no previous value, or one so small
    next to the current one (under a tenth) that the % would be noise ("2916.9% up" when the
    records simply started late in the previous period)."""
    if prev <= 0 or prev * 10 < abs(cur):
        return None
    return round((cur - prev) / prev * 100, 1)


def linear_forecast(values: list[float], ahead: int) -> tuple[list[float], float]:
    """Least-squares line through `values`, projected `ahead` steps; returns (projection, slope)."""
    n = len(values)
    if n < 2:
        return [round(values[0] if values else 0.0, 2)] * ahead, 0.0
    xs = range(n)
    mx, my = (n - 1) / 2, sum(values) / n
    var = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, values)) / var if var else 0.0
    icpt = my - slope * mx
    return [round(max(0.0, icpt + slope * (n + i)), 2) for i in range(ahead)], slope


def _tx(_text: dict, _lang: str, /, **kw) -> str:
    return singular_one(title_in(_text, _lang).format(**kw))


# ── the engine ────────────────────────────────────────────────────────────────────────────
def analyze(data: Data, period: str, lang: str, modules: list[str], lens: dict | None = None) -> dict:
    lens = lens or {}
    earns = lens.get("income", True)
    days = PERIODS.get(period, 30)
    today = data.today
    cur_s, cur_e = _window(today, days)
    prev_s, prev_e = _window(today, days, 1)
    fl = data.flows

    money_in, prev_in = _sum(fl, "in", cur_s, cur_e), _sum(fl, "in", prev_s, prev_e)
    money_out, prev_out = _sum(fl, "out", cur_s, cur_e), _sum(fl, "out", prev_s, prev_e)
    credit, prev_credit = _sum(fl, "credit", cur_s, cur_e), _sum(fl, "credit", prev_s, prev_e)
    net, prev_net = round(money_in - money_out, 2), round(prev_in - prev_out, 2)
    owed = {p: v for p, v in data.balances.items() if v > 0.5}
    receivable = round(sum(owed.values()), 2)
    paid_back = round(sum(f.amount for f in fl if f.kind == "in" and f.person_id and cur_s <= f.day <= cur_e), 2)
    low_items = {k: v for k, v in data.stock.items() if v["qty"] <= v["low"]}

    def kpi(key, label, value, prev=None, money=True, good_up=True, unit="", note=""):
        ch = _change(value, prev) if prev is not None else None
        tone = "neutral"
        if ch is not None and abs(ch) >= 1:
            tone = "good" if (ch > 0) == good_up else "bad"
        return {"key": key, "label": title_in(label, lang), "value": value,
                "display": (fmt_money(value) if money else f"{fmt_num(value)}{unit}"),
                "prev": prev, "prev_display": (fmt_money(prev) if money else fmt_num(prev)) if prev is not None else None,
                "change_pct": ch, "tone": tone, "note": note}

    kpis = [kpi("money_in", t("Money in", "आमदनी", "जमा"), money_in, prev_in)] if earns or money_in or prev_in else []
    if not earns and money_out:
        kpis.append(kpi("avg_spend", t("Spent per day", "रोज़ का खर्च", "रोजचा खर्च"), round(money_out / days, 2),
                        round(prev_out / days, 2), good_up=False))
    if data.has_expenses or money_out:
        kpis.append(kpi("money_out", t("Money out", "खर्च", "खर्च"), money_out, prev_out, good_up=False))
        if earns or money_in:
            kpis.append(kpi("net", t("Net cash", "बचत", "शिल्लक"), net, prev_net))
    if data.balances:
        kpis.append(kpi("receivable", t("To collect", "लेना बाकी", "येणे बाकी"), receivable, money=True,
                        note=_tx(t("{n} people", "{n} लोग", "{n} लोक"), lang, n=len(owed))))
        if credit:
            rate = round(min(paid_back / credit, 9.99) * 100, 0)
            kpis.append(kpi("collection_rate", t("Collected vs credit", "वसूली दर", "वसुली दर"), rate, None,
                            money=False, unit="%"))
    active_days = len({f.day for f in fl if f.kind == "in" and cur_s <= f.day <= cur_e})
    if money_in:
        kpis.append(kpi("avg_day", t("Avg per day", "रोज़ औसत", "रोज सरासरी"), round(money_in / days, 2),
                        round(prev_in / days, 2)))
    if data.stock:
        kpis.append(kpi("low_stock", t("Low-stock items", "कम स्टॉक", "कमी माल"), len(low_items), money=False))
    lit = plit = 0.0
    if data.litres:
        lit = round(sum(v for d, v in data.litres if cur_s <= d <= cur_e), 1)
        plit = round(sum(v for d, v in data.litres if prev_s <= d <= prev_e), 1)
        kpis.append(kpi("litres", t("Milk collected", "दूध संकलन", "दूध संकलन"), lit, plit, money=False, unit=" L"))

    # ── trade-specific KPIs: present only when the business keeps that kind of record ──────
    payable = 0.0
    if data.collections:
        cur_c = [c for c in data.collections if cur_s <= c["day"] <= cur_e]
        prev_c = [c for c in data.collections if prev_s <= c["day"] <= prev_e]
        sup = {c["person_id"] for c in cur_c if c["person_id"]}
        psup = {c["person_id"] for c in prev_c if c["person_id"]}
        kpis.append(kpi("suppliers", t("Farmers supplying", "दूध देने वाले किसान", "दूध देणारे शेतकरी"), len(sup), len(psup),
                        money=False))
        fats = [c["fat"] for c in cur_c if c["fat"]]
        if fats:
            pfats = [c["fat"] for c in prev_c if c["fat"]]
            kpis.append(kpi("avg_fat", t("Average fat", "औसत फैट", "सरासरी फॅट"), round(sum(fats) / len(fats), 1),
                            round(sum(pfats) / len(pfats), 1) if pfats else None, money=False))
        owed_to: dict[str, float] = defaultdict(float)
        for c in data.collections:
            if c["person_id"]:
                owed_to[c["person_id"]] += c["amount"]
        payable = round(sum(max(0.0, v - data.supplier_paid.get(p, 0.0)) for p, v in owed_to.items()), 2)
        if any(c["amount"] for c in data.collections):
            kpis.append(kpi("payable", t("To pay", "देना बाकी", "देणे बाकी"), payable, good_up=False))

    marks = [a for a in data.attendance if cur_s <= a["day"] <= cur_e]
    if data.attendance:
        def worked(rows):
            return round(sum(a["count"] if a["count"] else (1 if a["status"] == "present" else 0.5 if a["status"] == "half" else 0)
                             for a in rows), 1)
        pmarks = [a for a in data.attendance if prev_s <= a["day"] <= prev_e]
        kpis.append(kpi("worker_days", t("Attendance (days)", "हाज़िरी (दिन)", "हजेरी (दिवस)"), worked(marks), worked(pmarks),
                        money=False))
        absent = sum(1 for a in marks if a["status"] == "absent")
        kpis.append(kpi("absent_days", t("Absent days", "गैरहाज़िर दिन", "गैरहजर दिवस"), absent,
                        sum(1 for a in pmarks if a["status"] == "absent"), money=False, good_up=False))
        per_person = [a for a in marks if not a["count"]]
        if per_person:
            present = sum(1 for a in per_person if a["status"] in ("present", "half"))
            kpis.append(kpi("attendance_rate", t("Attendance", "हाज़िरी", "हजेरी"), round(present / len(per_person) * 100),
                            money=False, unit="%"))

    pending = [o for o in data.orders if o["status"] in ("pending", "ready", "")]
    late = [o for o in pending if o["status"] != "ready" and o["due"] and o["due"] < today]
    if data.orders:
        kpis.append(kpi("pending_orders", t("Orders to deliver", "बाकी ऑर्डर", "बाकी ऑर्डर"), len(pending), money=False))
        kpis.append(kpi("orders_late", t("Late orders", "देर वाले ऑर्डर", "उशिराचे ऑर्डर"), len(late), money=False,
                        good_up=False))

    if data.appointments:
        def booked(s, e):
            return sum(1 for a in data.appointments if s <= a["date"] <= e and a["status"] != "cancelled")
        kpis.append(kpi("bookings", t("Appointments", "अपॉइंटमेंट", "अपॉइंटमेंट"), booked(cur_s, cur_e),
                        booked(prev_s, prev_e), money=False))

    # trend + forecast (forecast from the last 28 days whatever the period)
    names = lens.get("labels", {})
    in_label = title_in(names.get("money_in") or t("Money in", "आमदनी", "जमा"), lang)
    out_label = title_in(names.get("money_out") or t("Money out", "खर्च", "खर्च"), lang)
    labels = [(cur_s + timedelta(days=i)).isoformat() for i in range(days)]
    series = []
    if earns or money_in or prev_in:
        series.append({"key": "in", "label": in_label, "values": _daily(fl, "in", cur_s, cur_e)})
    if data.has_expenses or money_out or not series:
        series.append({"key": "out", "label": out_label, "values": _daily(fl, "out", cur_s, cur_e)})
    hist_s = today - timedelta(days=27)
    hist = _daily(fl, "in", hist_s, today)
    days_with_data = sum(1 for v in hist if v)
    proj, slope = linear_forecast(hist, 7)
    forecast = {}
    if earns:  # a sales forecast means nothing to a household or a milk centre that only pays out
        forecast = {"key": "in", "labels": [(today + timedelta(days=i + 1)).isoformat() for i in range(7)],
                    "values": proj, "total": round(sum(proj), 2), "total_display": fmt_money(sum(proj)),
                    "confidence": "ok" if days_with_data >= 14 else "low", "days_with_data": days_with_data,
                    "method": "linear trend over the last 28 days"}

    totals = {"in": (prev_in, money_in), "out": (prev_out, money_out)}
    comparison = {"labels": [title_in(t("Previous", "पिछला", "मागील"), lang), title_in(t("This period", "यह अवधि", "ही अवधी"), lang)],
                  "series": [{"key": s["key"], "label": s["label"], "values": list(totals[s["key"]])} for s in series]}

    # weekday pattern (last 8 weeks)
    wk_s = today - timedelta(days=55)
    wsum = defaultdict(float)
    for f in fl:
        if f.kind == "in" and wk_s <= f.day <= today:
            wsum[f.day.weekday()] += f.amount
    weekday_names = [t("Mon", "सोम", "सोम"), t("Tue", "मंगल", "मंगळ"), t("Wed", "बुध", "बुध"), t("Thu", "गुरु", "गुरु"),
                     t("Fri", "शुक्र", "शुक्र"), t("Sat", "शनि", "शनि"), t("Sun", "रवि", "रवि")]
    weeks = 8
    weekday = [{"label": title_in(weekday_names[i], lang), "value": round(wsum[i] / weeks, 2)} for i in range(7)]

    breakdowns = []
    if owed:
        top = sorted(owed.items(), key=lambda kv: -kv[1])[:5]
        breakdowns.append({"key": "top_dues", "title": title_in(t("Who owes most", "सबसे ज़्यादा बाकी", "सर्वाधिक बाकी"), lang),
                           "items": [{"label": data.people.get(p, "?"), "value": v, "display": fmt_money(v), "id": p}
                                     for p, v in top]})
    by_reg = defaultdict(float)
    for f in fl:
        if f.kind == "in" and cur_s <= f.day <= cur_e:
            by_reg[f.register_key] += f.amount
    if len(by_reg) > 1:
        breakdowns.append({"key": "income_sources", "title": title_in(t("Where money came from", "पैसा कहाँ से आया", "पैसे कुठून आले"), lang),
                           "items": [{"label": k, "value": round(v, 2), "display": fmt_money(v)}
                                     for k, v in sorted(by_reg.items(), key=lambda kv: -kv[1])]})
    movers = sorted(((k, v["used_30d"]) for k, v in data.stock.items() if v["used_30d"] > 0), key=lambda kv: -kv[1])[:5]
    if movers:
        breakdowns.append({"key": "fast_movers", "title": title_in(t("Fastest-moving items", "सबसे तेज़ बिकने वाला", "जलद खपणारा माल"), lang),
                           "items": [{"label": k, "value": v, "display": f"{fmt_num(v)} {data.stock[k]['unit']}".strip()}
                                     for k, v in movers]})

    insights = detect(data, lang, days, money_in, prev_in, money_out, prev_out, net, owed, receivable, low_items,
                      forecast, slope, weekday, modules)
    insights = trade_insights(data, lang, earns, lit, plit, payable, pending, late, marks) +         [i for i in insights if earns or i["key"] not in INCOME_ONLY]
    insights.sort(key=lambda i: SEVERITY_ORDER.get(i["severity"], 9))
    if data.entry_count and len(insights) > 1:
        insights = [i for i in insights if i["key"] != "no_data"]
    kpis = apply_lens(kpis, lens, lang)
    crit = sum(1 for i in insights if i["severity"] == "critical")
    warn = sum(1 for i in insights if i["severity"] == "warning")
    good = sum(1 for i in insights if i["severity"] == "good")
    score = max(0, min(100, 80 - 25 * crit - 8 * warn + 5 * good)) if data.entry_count else None
    return {
        "period": period, "days": days, "range": {"start": cur_s.isoformat(), "end": cur_e.isoformat()},
        "previous": {"start": prev_s.isoformat(), "end": prev_e.isoformat()},
        "kpis": kpis, "trend": {"labels": labels, "series": series}, "forecast": forecast,
        "comparison": comparison, "weekday": weekday, "breakdowns": breakdowns, "insights": insights,
        "health": {"score": score, "label": title_in(
            t("Healthy", "अच्छी स्थिति", "चांगली स्थिती") if (score or 0) >= 70 else
            t("Needs attention", "ध्यान दें", "लक्ष द्या") if (score or 0) >= 45 else
            t("At risk", "जोखिम", "धोका"), lang) if score is not None else ""},
        "has_data": data.entry_count > 0, "active_days": active_days, "earns": earns,
    }


# Insights about earning money: hidden for businesses whose lens says they only spend or pay out.
INCOME_ONLY = {"income_drop", "income_growth", "cash_negative", "thin_margin", "forecast", "best_day"}


def apply_lens(kpis: list[dict], lens: dict, lang: str) -> list[dict]:
    """Order KPIs as the business type's lens asks (headline first) and use the trade's words."""
    names = lens.get("labels", {})
    for k in kpis:
        if k["key"] in names:
            k["label"] = title_in(names[k["key"]], lang)
    order = {key: i for i, key in enumerate(lens.get("headline", []))}
    return sorted(kpis, key=lambda k: order.get(k["key"], len(order)))  # stable: the rest keep their order


def _insight(key, severity, title, detail, evidence, lang, rec=None) -> dict:
    d = {"key": key, "severity": severity, "title": title_in(title, lang) if isinstance(title, dict) else title,
         "detail": detail, "evidence": evidence, "recommendation": None}
    if rec:
        d["recommendation"] = {"title": rec[0], "action": rec[1], "payload": rec[2] if len(rec) > 2 else {}}
    return d


def detect(data: Data, lang: str, days: int, money_in, prev_in, money_out, prev_out, net, owed, receivable,
           low_items, forecast, slope, weekday, modules) -> list[dict]:
    out: list[dict] = []
    L = lang
    if not data.entry_count:
        out.append(_insight("no_data", "info", t("No data yet", "अभी कोई डेटा नहीं", "अजून डेटा नाही"),
                            _tx(t("Speak your first entries; insights appear as the data grows.",
                                  "पहली एंट्री बोलिए; डेटा बढ़ने पर सुझाव दिखेंगे।",
                                  "पहिल्या नोंदी बोला; डेटा वाढल्यावर सूचना दिसतील."), L), {}, L))
        return out

    ch_in = _change(money_in, prev_in)
    if ch_in is not None and ch_in <= -15:
        out.append(_insight("income_drop", "critical" if ch_in <= -35 else "warning",
                            t("Income is falling", "आमदनी घट रही है", "उत्पन्न घटत आहे"),
                            _tx(t("{cur} vs {prev} in the previous {d} days ({ch}%).",
                                  "पिछले {d} दिनों के {prev} के मुकाबले {cur} ({ch}%)।",
                                  "मागील {d} दिवसांच्या {prev} च्या तुलनेत {cur} ({ch}%)."), L,
                                cur=fmt_money(money_in), prev=fmt_money(prev_in), d=days, ch=ch_in),
                            {"current": money_in, "previous": prev_in, "change_pct": ch_in}, L,
                            (title_in(t("Review slow days and remind regular customers", "धीमे दिन देखें, नियमित ग्राहकों को याद दिलाएँ",
                                        "मंद दिवस तपासा, नियमित ग्राहकांना आठवण करा"), L), "manual")))
    elif ch_in is not None and ch_in >= 15:
        out.append(_insight("income_growth", "good", t("Income is growing", "आमदनी बढ़ रही है", "उत्पन्न वाढत आहे"),
                            _tx(t("{cur}, up {ch}% on the previous {d} days.", "{cur}, पिछले {d} दिनों से {ch}% ज़्यादा।",
                                  "{cur}, मागील {d} दिवसांपेक्षा {ch}% जास्त."), L, cur=fmt_money(money_in), ch=ch_in, d=days),
                            {"current": money_in, "previous": prev_in, "change_pct": ch_in}, L))

    ch_out = _change(money_out, prev_out)
    if ch_out is not None and ch_out >= 25 and money_out > 0:
        out.append(_insight("expense_spike", "warning", t("Expenses jumped", "खर्च अचानक बढ़ा", "खर्च अचानक वाढला"),
                            _tx(t("{cur} vs {prev} before (+{ch}%).", "{cur}, पहले {prev} था (+{ch}%)।",
                                  "{cur}, आधी {prev} होता (+{ch}%)."), L,
                                cur=fmt_money(money_out), prev=fmt_money(prev_out), ch=ch_out),
                            {"current": money_out, "previous": prev_out, "change_pct": ch_out}, L,
                            (title_in(t("Check the largest expenses this period", "इस अवधि के बड़े खर्च जाँचें",
                                        "या कालावधीतील मोठे खर्च तपासा"), L), "manual")))
    if money_in > 0 and net < 0:
        out.append(_insight("cash_negative", "critical", t("Spending more than earning", "कमाई से ज़्यादा खर्च", "कमाईपेक्षा जास्त खर्च"),
                            _tx(t("Money out {o} is above money in {i}.", "खर्च {o}, आमदनी {i} से ज़्यादा है।",
                                  "खर्च {o}, जमा {i} पेक्षा जास्त."), L, o=fmt_money(money_out), i=fmt_money(money_in)),
                            {"money_in": money_in, "money_out": money_out}, L))
    elif money_in > 0 and money_out / money_in > 0.8:
        out.append(_insight("thin_margin", "warning", t("Thin margin", "मुनाफ़ा कम", "नफा कमी"),
                            _tx(t("{p}% of income went out again.", "आमदनी का {p}% फिर खर्च हो गया।",
                                  "उत्पन्नाचा {p}% पुन्हा खर्च झाला."), L, p=round(money_out / money_in * 100)),
                            {"ratio": round(money_out / money_in, 3)}, L))

    # dues: overdue = owes money, nothing paid for 30+ days
    overdue = []
    for pid, bal in owed.items():
        last = data.last_paid.get(pid) or data.first_credit.get(pid)
        if last and (data.today - last).days >= 30:
            overdue.append((pid, bal, (data.today - last).days))
    if overdue:
        overdue.sort(key=lambda x: -x[1])
        total = round(sum(b for _, b, _ in overdue), 2)
        names = ", ".join(data.people.get(p, "?") for p, _, _ in overdue[:3])
        out.append(_insight("overdue_dues", "warning", t("Old dues not coming in", "पुराना बाकी नहीं आ रहा", "जुनी बाकी येत नाही"),
                            _tx(t("{n} people owe {total} with no payment in 30+ days: {names}.",
                                  "{n} लोगों पर {total} बाकी, 30+ दिन से कोई भुगतान नहीं: {names}।",
                                  "{n} लोकांकडे {total} बाकी, 30+ दिवस पेमेंट नाही: {names}."), L,
                                n=len(overdue), total=fmt_money(total), names=names),
                            {"people": [{"id": p, "name": data.people.get(p, ""), "balance": b, "days": d}
                                        for p, b, d in overdue]}, L,
                            (title_in(t("Prepare payment reminders", "भुगतान रिमाइंडर तैयार करें", "पेमेंट आठवण तयार करा"), L),
                             "payment_reminders", {"person_ids": [p for p, _, _ in overdue[:10]]})))
    if receivable > 0 and len(owed) >= 3:
        top_p, top_v = max(owed.items(), key=lambda kv: kv[1])
        if top_v / receivable >= 0.4:
            out.append(_insight("dues_concentration", "info", t("One person holds most dues", "ज़्यादातर बाकी एक व्यक्ति पर", "बहुतेक बाकी एका व्यक्तीकडे"),
                                _tx(t("{name} owes {v} of {total} ({p}%).", "{name} पर {total} में से {v} ({p}%)।",
                                      "{name} कडे {total} पैकी {v} ({p}%)."), L, name=data.people.get(top_p, "?"),
                                    v=fmt_money(top_v), total=fmt_money(receivable), p=round(top_v / receivable * 100)),
                                {"person_id": top_p, "share": round(top_v / receivable, 3)}, L))

    if low_items:
        items = []
        for k, v in low_items.items():
            per_day = v["used_30d"] / 30
            items.append({"item": k, "qty": v["qty"], "unit": v["unit"],
                          "days_left": round(v["qty"] / per_day, 1) if per_day > 0 else None})
        items.sort(key=lambda x: (x["days_left"] is None, x["days_left"] or 0))
        names = ", ".join(i["item"] for i in items[:4])
        out.append(_insight("low_stock", "warning", t("Stock running low", "स्टॉक कम हो रहा है", "माल संपत आला"),
                            _tx(t("{n} items at or below reorder level: {names}.", "{n} सामान कम: {names}।",
                                  "{n} माल कमी: {names}."), L, n=len(items), names=names),
                            {"items": items}, L,
                            (title_in(t("Draft a purchase order", "ख़रीद ऑर्डर तैयार करें", "खरेदी ऑर्डर तयार करा"), L),
                             "draft_purchase_order", {"items": [i["item"] for i in items]})))
    else:
        soon = [(k, v["qty"] / (v["used_30d"] / 30)) for k, v in data.stock.items() if v["used_30d"] > 0]
        soon = [(k, d) for k, d in soon if d <= 7]
        if soon:
            out.append(_insight("stockout_risk", "warning", t("May run out this week", "इस हफ्ते खत्म हो सकता है", "या आठवड्यात संपू शकतो"),
                                ", ".join(f"{k} (~{d:.0f}d)" for k, d in soon[:4]),
                                {"items": [{"item": k, "days_left": round(d, 1)} for k, d in soon]}, L,
                                (title_in(t("Draft a purchase order", "ख़रीद ऑर्डर तैयार करें", "खरेदी ऑर्डर तयार करा"), L),
                                 "draft_purchase_order", {"items": [k for k, _ in soon]})))

    if data.expiry:
        expired = [e for e in data.expiry if e["expiry_date"] < data.today]
        soon = [e for e in data.expiry if 0 <= (e["expiry_date"] - data.today).days <= 15]
        if expired or soon:
            out.append(_insight("expiry", "critical" if expired else "warning",
                                t("Items expiring", "सामान एक्सपायर हो रहा है", "माल मुदत संपत आहे"),
                                _tx(t("{a} expired, {b} expire within 15 days.", "{a} एक्सपायर, {b} 15 दिन में।",
                                      "{a} मुदत संपली, {b} 15 दिवसांत."), L, a=len(expired), b=len(soon)),
                                {"expired": [e["label"] for e in expired], "soon": [e["label"] for e in soon]}, L,
                                (title_in(t("Discount or return these items", "इन पर छूट दें या लौटाएँ", "सवलत द्या किंवा परत करा"), L),
                                 "manual")))

    if data.appointments:
        past = [a for a in data.appointments if a["date"] < data.today and a["status"] in ("done", "no_show")]
        ns = [a for a in past if a["status"] == "no_show"]
        if len(past) >= 10 and len(ns) / len(past) > 0.15:
            out.append(_insight("no_shows", "warning", t("Many no-shows", "कई ग्राहक नहीं आए", "अनेक ग्राहक आले नाहीत"),
                                _tx(t("{p}% of past appointments were no-shows.", "{p}% अपॉइंटमेंट पर ग्राहक नहीं आए।",
                                      "{p}% अपॉइंटमेंटला ग्राहक आले नाहीत."), L, p=round(len(ns) / len(past) * 100)),
                                {"no_show": len(ns), "past": len(past)}, L,
                                (title_in(t("Send a reminder the day before", "एक दिन पहले याद दिलाएँ", "आदल्या दिवशी आठवण द्या"), L),
                                 "manual")))

    if forecast.get("confidence") == "ok" and forecast["total"] > 0:
        trend = t("rising", "बढ़ती", "वाढती") if slope > 0.5 else t("falling", "घटती", "घटती") if slope < -0.5 else t("steady", "स्थिर", "स्थिर")
        out.append(_insight("forecast", "info", t("Next 7 days", "अगले 7 दिन", "पुढील 7 दिवस"),
                            _tx(t("Expected income about {v} if the {tr} trend holds.",
                                  "{tr} रुझान रहा तो लगभग {v} आमदनी की उम्मीद।",
                                  "{tr} कल राहिल्यास सुमारे {v} उत्पन्न अपेक्षित."), L,
                                v=forecast["total_display"], tr=title_in(trend, L)),
                            {"total": forecast["total"], "slope_per_day": round(slope, 2)}, L))

    if sum(1 for w in weekday if w["value"] > 0) >= 5:
        best = max(weekday, key=lambda w: w["value"])
        worst = min(weekday, key=lambda w: w["value"])
        if worst["value"] > 0 and best["value"] / worst["value"] >= 1.5:
            out.append(_insight("best_day", "opportunity", t("Best and slowest days", "सबसे अच्छा और धीमा दिन", "चांगला व मंद दिवस"),
                                _tx(t("{b} brings {bv} on average, {w} only {wv}. Offers on {w} could lift sales.",
                                      "{b} को औसत {bv}, {w} को सिर्फ़ {wv}। {w} को ऑफ़र से बिक्री बढ़ सकती है।",
                                      "{b} ला सरासरी {bv}, {w} ला फक्त {wv}. {w} ला ऑफर दिल्यास विक्री वाढू शकते."), L,
                                    b=best["label"], bv=fmt_money(best["value"]), w=worst["label"], wv=fmt_money(worst["value"])),
                                {"best": best, "worst": worst}, L,
                                (title_in(t("Plan an offer for the slow day", "धीमे दिन के लिए ऑफ़र बनाएँ", "मंद दिवसासाठी ऑफर ठरवा"), L), "manual")))

    out.sort(key=lambda i: SEVERITY_ORDER.get(i["severity"], 9))
    return out


def trade_insights(data: Data, lang: str, earns: bool, lit: float, plit: float, payable: float,
                   pending: list[dict], late: list[dict], marks: list[dict]) -> list[dict]:
    """Insights that only make sense for some trades. Each one fires only when the business
    keeps that kind of record, so the same engine serves a dairy, a tailor and a contractor."""
    out: list[dict] = []
    L = lang
    today = data.today

    def who(ids, n=3):
        return ", ".join(data.people.get(p, "?") for p in list(ids)[:n])

    # dairy: milk volume and farmers who stopped coming
    if data.collections:
        ch = _change(lit, plit)
        if ch is not None and ch <= -15:
            out.append(_insight("milk_drop", "critical" if ch <= -35 else "warning",
                                t("Less milk coming in", "दूध कम आ रहा है", "दूध कमी येत आहे"),
                                _tx(t("{cur} L vs {prev} L before ({ch}%).", "{cur} लीटर, पहले {prev} लीटर ({ch}%)।",
                                      "{cur} लिटर, आधी {prev} लिटर ({ch}%)."), L, cur=fmt_num(lit), prev=fmt_num(plit), ch=ch),
                                {"current": lit, "previous": plit, "change_pct": ch}, L,
                                (title_in(t("Call farmers who supply less", "कम दूध देने वाले किसानों से बात करें",
                                            "कमी दूध देणाऱ्या शेतकऱ्यांशी बोला"), L), "manual")))
        elif ch is not None and ch >= 15:
            out.append(_insight("milk_growth", "good", t("More milk coming in", "दूध बढ़ रहा है", "दूध वाढत आहे"),
                                _tx(t("{cur} L, up {ch}%.", "{cur} लीटर, {ch}% ज़्यादा।", "{cur} लिटर, {ch}% जास्त."), L,
                                    cur=fmt_num(lit), ch=ch), {"current": lit, "previous": plit, "change_pct": ch}, L))
        recent = {c["person_id"] for c in data.collections if c["person_id"] and (today - c["day"]).days < 7}
        before = {c["person_id"] for c in data.collections if c["person_id"] and 7 <= (today - c["day"]).days < 21}
        stopped = before - recent
        if stopped:
            out.append(_insight("suppliers_stopped", "warning",
                                t("Farmers stopped supplying", "किसानों ने दूध देना बंद किया", "शेतकऱ्यांनी दूध देणे थांबवले"),
                                _tx(t("{n} gave milk earlier but not in the last 7 days: {names}.",
                                      "{n} पहले दूध देते थे, पिछले 7 दिन से नहीं: {names}।",
                                      "{n} आधी दूध देत होते, मागील 7 दिवसांत नाही: {names}."), L,
                                    n=len(stopped), names=who(stopped)),
                                {"person_ids": sorted(stopped)}, L,
                                (title_in(t("Call them and ask why", "उन्हें फ़ोन करके कारण पूछें", "त्यांना फोन करून कारण विचारा"), L),
                                 "manual")))
        if payable > 0:
            out.append(_insight("payable", "info", t("Payment due to farmers", "किसानों का भुगतान बाकी", "शेतकऱ्यांचे पेमेंट बाकी"),
                                _tx(t("{v} is still to be paid for milk collected.", "जमा दूध के {v} देने बाकी हैं।",
                                      "जमा दुधाचे {v} देणे बाकी आहे."), L, v=fmt_money(payable)),
                                {"payable": payable}, L,
                                (title_in(t("Prepare farmer statements", "किसानों का हिसाब बनाएँ", "शेतकऱ्यांचा हिशोब तयार करा"), L),
                                 "manual")))

    # tailor and other order-based trades: late and due deliveries
    if late:
        out.append(_insight("late_orders", "critical" if len(late) >= 3 else "warning",
                            t("Deliveries are late", "डिलीवरी देर से", "डिलिव्हरी उशिरा"),
                            _tx(t("{n} orders are past their delivery date: {names}.",
                                  "{n} ऑर्डर की तारीख निकल गई: {names}।",
                                  "{n} ऑर्डरची तारीख उलटली: {names}."), L,
                                n=len(late), names=who(o["person_id"] for o in late if o["person_id"])),
                            {"orders": [{"person_id": o["person_id"], "item": o["item"], "due": o["due"].isoformat()}
                                        for o in late]}, L,
                            (title_in(t("Tell these customers a new date", "इन ग्राहकों को नई तारीख बताएँ",
                                        "या ग्राहकांना नवी तारीख सांगा"), L), "manual")))
    due_today = [o for o in pending if o["due"] == today]
    if due_today:
        out.append(_insight("due_today", "info", t("Deliveries today", "आज की डिलीवरी", "आजची डिलिव्हरी"),
                            _tx(t("{n} orders are due today.", "आज {n} ऑर्डर देने हैं।", "आज {n} ऑर्डर द्यायचे आहेत."), L,
                                n=len(due_today)), {"count": len(due_today)}, L))

    # attendance: workers, students or a maid missing often
    per_person = [a for a in marks if not a["count"]]
    if len(per_person) >= 8:
        absent = [a for a in per_person if a["status"] == "absent"]
        if len(absent) / len(per_person) > 0.25:
            counts: dict[str, int] = defaultdict(int)
            for a in absent:
                if a["person_id"]:
                    counts[a["person_id"]] += 1
            top = [p for p, _ in sorted(counts.items(), key=lambda kv: -kv[1])]
            out.append(_insight("high_absence", "warning", t("Many absences", "बहुत गैरहाज़िरी", "खूप गैरहजेरी"),
                                _tx(t("{p}% of attendance marks were absent{names}.", "{p}% हाज़िरी में गैरहाज़िर{names}।",
                                      "{p}% हजेरीत गैरहजर{names}."), L, p=round(len(absent) / len(per_person) * 100),
                                    names=f": {who(top)}" if top else ""),
                                {"absent": len(absent), "marks": len(per_person), "person_ids": top}, L))

    # regular customers who have gone quiet (anyone with an account, not milk suppliers)
    if earns:
        suppliers = {c["person_id"] for c in data.collections}
        visits: dict[str, list[date]] = defaultdict(list)
        for f in data.flows:
            if f.person_id and f.kind in ("in", "credit") and f.person_id not in suppliers:
                visits[f.person_id].append(f.day)
        quiet = [p for p, ds in visits.items()
                 if sum(1 for d in ds if 14 < (today - d).days <= 60) >= 3 and min((today - d).days for d in ds) > 14]
        if quiet:
            out.append(_insight("quiet_regulars", "opportunity",
                                t("Regular customers stopped coming", "नियमित ग्राहक नहीं आ रहे", "नियमित ग्राहक येत नाहीत"),
                                _tx(t("{n} came often before but not in the last 2 weeks: {names}.",
                                      "{n} पहले अक्सर आते थे, 2 हफ्ते से नहीं: {names}।",
                                      "{n} आधी नेहमी येत, 2 आठवडे आले नाहीत: {names}."), L, n=len(quiet), names=who(quiet)),
                                {"person_ids": quiet}, L,
                                (title_in(t("Send them a friendly message", "उन्हें प्यार भरा संदेश भेजें", "त्यांना आपुलकीचा संदेश पाठवा"), L),
                                 "manual")))

    # the notebook went quiet: a nudge, not an alarm
    if data.last_entry and data.entry_count >= 5:
        gap = (today - data.last_entry).days
        if gap >= 3:
            out.append(_insight("logging_gap", "info", t("Nothing written lately", "कुछ दिन से कोई एंट्री नहीं", "काही दिवस नोंद नाही"),
                                _tx(t("Last entry was {d} days ago. Insights are only as good as the notebook.",
                                      "आखिरी एंट्री {d} दिन पहले थी। जितना लिखेंगे, सुझाव उतने सही होंगे।",
                                      "शेवटची नोंद {d} दिवसांपूर्वी. जितके लिहाल, तितक्या सूचना अचूक."), L, d=gap),
                                {"days": gap}, L))
    return out
