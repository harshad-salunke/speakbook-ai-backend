"""Business Health Guardian + Smart Recommendation engine.

Deterministic, like analytics.py: every score, amount and quantity is computed here from the
business's own records (rule 1). The Intelligence agent may ask Gemini to phrase a one-line
summary from these results; numbers are never taken from the model.

assess() returns:
  score / grade      overall health 0-100 (weighted mean of the pillars that have data)
  pillars            cash · collections · stock · growth · habit, each with a score and a reason
  alerts             what needs action now (critical/warning insights + stock-outs)
  recommendations    ranked next steps, each with evidence and an action the app can run:
                     payment_reminders / draft_purchase_order (owner-approved tasks, see
                     agents/actions.POLICY) or open_inventory / open_billing (app navigation)
"""

import math
from datetime import date, timedelta

from app.services import analytics
from app.services.numbers import fmt_money, fmt_num, singular_one
from app.services.personas import t, title_in

WEIGHTS = {"cash": 0.30, "collections": 0.25, "stock": 0.20, "growth": 0.15, "habit": 0.10}
PRIORITY = {"high": 0, "medium": 1, "low": 2}
WEEKDAYS = [t("Monday", "सोमवार", "सोमवार"), t("Tuesday", "मंगलवार", "मंगळवार"), t("Wednesday", "बुधवार", "बुधवार"),
            t("Thursday", "गुरुवार", "गुरुवार"), t("Friday", "शुक्रवार", "शुक्रवार"), t("Saturday", "शनिवार", "शनिवार"),
            t("Sunday", "रविवार", "रविवार")]


def _tx(text: dict, lang: str, **kw) -> str:
    return singular_one(title_in(text, lang).format(**kw))


def _clamp(v: float) -> int:
    return int(round(max(0.0, min(100.0, v))))


def _status(score: int | None) -> str:
    if score is None:
        return "none"
    return "good" if score >= 75 else "watch" if score >= 50 else "risk"


def _pillar(key: str, label: dict, score: int | None, reason: str, lang: str) -> dict:
    return {"key": key, "label": title_in(label, lang), "score": score, "status": _status(score), "reason": reason}


def _sum(data: analytics.Data, kind: str, start: date, end: date) -> float:
    return round(sum(f.amount for f in data.flows if f.kind == kind and start <= f.day <= end), 2)


def overdue_people(data: analytics.Data, days: int = 30) -> list[tuple[str, float, int]]:
    """(person_id, balance, days since last payment or first credit), largest risk first."""
    out = []
    for pid, bal in data.balances.items():
        if bal <= 0.5:
            continue
        last = data.last_paid.get(pid) or data.first_credit.get(pid)
        age = (data.today - last).days if last else 0
        if age >= days:
            out.append((pid, round(bal, 2), age))
    out.sort(key=lambda x: -(x[1] * (1 + x[2] / 30)))
    return out


def pillars(data: analytics.Data, stock: list[dict], earns: bool, lang: str) -> list[dict]:
    today = data.today
    s30, p30s, p30e = today - timedelta(days=29), today - timedelta(days=59), today - timedelta(days=30)
    money_in, money_out = _sum(data, "in", s30, today), _sum(data, "out", s30, today)
    prev_in = _sum(data, "in", p30s, p30e)
    out: list[dict] = []

    # cash flow: what is left of every rupee that came in
    if money_in or money_out:
        if money_in:
            margin = (money_in - money_out) / money_in
            score = _clamp(60 + margin * 100)
            reason = _tx(t("30 days: {i} in, {o} out, {n} left.", "30 दिन: {i} आए, {o} गए, {n} बचे।",
                           "30 दिवस: {i} आले, {o} गेले, {n} शिल्लक."), lang,
                         i=fmt_money(money_in), o=fmt_money(money_out), n=fmt_money(money_in - money_out))
        else:
            score = 20 if earns else None
            reason = _tx(t("{o} went out and nothing came in for 30 days.", "30 दिन में {o} गए, कुछ नहीं आया।",
                           "30 दिवसांत {o} गेले, काहीच आले नाही."), lang, o=fmt_money(money_out))
        if score is not None:
            out.append(_pillar("cash", t("Cash flow", "पैसे का बहाव", "पैशांचा ओघ"), score, reason, lang))

    # collections: how much of the udhaar is old, and how big it is next to a month's income
    owed = {p: v for p, v in data.balances.items() if v > 0.5}
    if owed:
        receivable = sum(owed.values())
        late = overdue_people(data)
        late_amt = sum(b for _, b, _ in late)
        share = late_amt / receivable if receivable else 0
        weight = min(1.0, receivable / money_in) if money_in else 1.0
        score = _clamp(100 - 60 * share - 40 * weight)
        reason = _tx(t("{r} to collect from {n} people; {l} is 30+ days old.",
                       "{n} लोगों से {r} लेना है; {l} 30+ दिन पुराना।",
                       "{n} लोकांकडून {r} येणे; {l} 30+ दिवस जुने."), lang,
                     r=fmt_money(receivable), n=len(owed), l=fmt_money(late_amt))
        out.append(_pillar("collections", t("Udhaar recovery", "उधार वसूली", "उधारी वसुली"), score, reason, lang))

    # stock: items running out, items without a price, money stuck in stock that does not sell
    if stock:
        n = len(stock)
        short = sum(1 for i in stock if i["status"] in ("low", "out"))
        unpriced = sum(1 for i in stock if not i["price"] and i["qty"] > 0)
        sells = any(i["sold_30d"] > 0 for i in stock)
        value = sum(i["value"] for i in stock) or 0
        dead = sum(i["value"] for i in stock if sells and i["qty"] > 0 and i["sold_30d"] == 0)
        score = _clamp(100 - 60 * short / n - 20 * unpriced / n - 20 * (dead / value if value else 0))
        reason = _tx(t("{n} items: {s} low or out, {u} without a price.", "{n} सामान: {s} कम या खत्म, {u} का दाम नहीं।",
                       "{n} माल: {s} कमी किंवा संपलेले, {u} ला किंमत नाही."), lang, n=n, s=short, u=unpriced)
        out.append(_pillar("stock", t("Stock", "स्टॉक", "माल"), score, reason, lang))

    # growth: this month's income against the month before
    if earns and prev_in > 0:
        ch = (money_in - prev_in) / prev_in * 100
        score = _clamp(60 + ch)
        reason = _tx(t("Income {d} {p}% on the previous 30 days.", "आमदनी पिछले 30 दिन से {p}% {d}।",
                       "उत्पन्न मागील 30 दिवसांपेक्षा {p}% {d}."), lang,
                     p=fmt_num(round(abs(ch))), d=title_in(t("up", "ज़्यादा", "जास्त") if ch >= 0 else
                                                           t("down", "कम", "कमी"), lang))
        out.append(_pillar("growth", t("Sales trend", "बिक्री का रुख", "विक्रीचा कल"), score, reason, lang))

    # habit: the guardian is only as good as the records
    if data.entry_count:
        recent = {d for d in data.entry_days if d >= today - timedelta(days=13)}
        score = _clamp(len(recent) / 14 * 100)
        reason = _tx(t("Records on {d} of the last 14 days.", "पिछले 14 में से {d} दिन हिसाब लिखा।",
                       "मागील 14 पैकी {d} दिवस नोंदी."), lang, d=len(recent))
        out.append(_pillar("habit", t("Daily records", "रोज़ का हिसाब", "रोजच्या नोंदी"), score, reason, lang))
    return out


def recommendations(data: analytics.Data, stock: list[dict], weekday: list[dict], earns: bool, lang: str) -> list[dict]:
    recs: list[dict] = []

    def rec(key, kind, priority, title, detail, action="manual", payload=None, items=None, impact=None):
        recs.append({"key": key, "kind": kind, "priority": priority, "title": title, "detail": detail,
                     "action": action, "payload": payload or {}, "items": items or [], "impact": impact})

    # 1. reorder: two weeks of recent sales (at least twice the low mark) minus what is in stock
    reorder = []
    for it in stock:
        per_day = it["sold_30d"] / 30
        cover = it["days_cover"]
        if it["status"] in ("low", "out") or (cover is not None and cover < 7):
            want = math.ceil(max(per_day * 14, it["low_at"] * 2) - max(it["qty"], 0))
            if want > 0:
                reorder.append((it, want))
    if reorder:
        reorder.sort(key=lambda x: (x[0]["status"] != "out", x[0]["days_cover"] if x[0]["days_cover"] is not None else 99))
        outs = sum(1 for it, _ in reorder if it["status"] == "out")
        rec("reorder", "stock", "high" if outs else "medium",
            _tx(t("Reorder {n} items before they run out", "{n} सामान खत्म होने से पहले मँगाएँ",
                  "{n} माल संपण्याआधी मागवा"), lang, n=len(reorder)),
            _tx(t("Quantities cover about two weeks of your recent sales.", "मात्रा आपकी हाल की बिक्री के लगभग दो हफ़्ते के हिसाब से।",
                  "प्रमाण तुमच्या अलीकडील विक्रीच्या सुमारे दोन आठवड्यांनुसार."), lang),
            "draft_purchase_order", {"items": [it["key"] for it, _ in reorder[:30]]},
            [{"label": it["name"], "value": f"{fmt_num(w)} {it['unit']}".strip(),
              "note": _tx(t("{q} left", "{q} बचा", "{q} शिल्लक"), lang, q=f"{fmt_num(max(it['qty'], 0))} {it['unit']}".strip())}
             for it, w in reorder[:8]])

    # 2. collect: biggest, oldest dues first
    late = overdue_people(data)
    if late:
        total = round(sum(b for _, b, _ in late), 2)
        rec("collect", "collect", "high" if total >= 5000 or len(late) >= 3 else "medium",
            _tx(t("Collect {a} of old udhaar", "{a} पुराना उधार वसूलें", "{a} जुनी उधारी वसूल करा"), lang, a=fmt_money(total)),
            _tx(t("{n} people have not paid for 30+ days. Start with the top of the list.",
                  "{n} लोगों ने 30+ दिन से भुगतान नहीं किया। ऊपर वालों से शुरू करें।",
                  "{n} लोकांनी 30+ दिवस पैसे दिले नाहीत. वरच्यांपासून सुरुवात करा."), lang, n=len(late)),
            "payment_reminders", {"person_ids": [p for p, _, _ in late[:10]]},
            [{"label": data.people.get(p, "?"), "value": fmt_money(b),
              "note": _tx(t("{d} days", "{d} दिन", "{d} दिवस"), lang, d=d), "id": p} for p, b, d in late[:6]],
            {"label": title_in(t("Cash you can bring in", "जो पैसा आ सकता है", "येऊ शकणारे पैसे"), lang),
             "value": total, "display": fmt_money(total)})
    else:
        owed = sorted(((p, v) for p, v in data.balances.items() if v > 0.5), key=lambda kv: -kv[1])[:3]
        if owed and sum(v for _, v in owed) >= 1000:
            rec("collect_soon", "collect", "low",
                _tx(t("Remind your top {n} customers to pay", "सबसे बड़े {n} ग्राहकों को याद दिलाएँ",
                      "सर्वात मोठ्या {n} ग्राहकांना आठवण करा"), lang, n=len(owed)),
                _tx(t("Small reminders now keep udhaar from getting old.", "अभी याद दिलाने से उधार पुराना नहीं होता।",
                      "आत्ता आठवण केली तर उधारी जुनी होत नाही."), lang),
                "payment_reminders", {"person_ids": [p for p, _ in owed]},
                [{"label": data.people.get(p, "?"), "value": fmt_money(v), "id": p} for p, v in owed])

    # 3. prices: an item without a price cannot be billed by voice
    unpriced = [i for i in stock if not i["price"] and i["qty"] > 0]
    if unpriced:
        rec("set_prices", "stock", "medium",
            _tx(t("Add prices for {n} items", "{n} सामान का दाम डालें", "{n} मालाची किंमत टाका"), lang, n=len(unpriced)),
            _tx(t("With a price saved, voice bills fill in the amount by themselves.",
                  "दाम सेव होने पर बोलकर बनाए बिल में रकम अपने-आप आती है।",
                  "किंमत सेव असली की बोलून केलेल्या बिलात रक्कम आपोआप येते."), lang),
            "open_inventory", {}, [{"label": i["name"], "value": f"{fmt_num(i['qty'])} {i['unit']}".strip()}
                                   for i in unpriced[:8]])

    # 4. slow stock: money sitting in items that did not sell for 30 days while others do
    if any(i["sold_30d"] > 0 for i in stock):
        slow = sorted((i for i in stock if i["qty"] > 0 and i["sold_30d"] == 0 and i["value"] > 0),
                      key=lambda i: -i["value"])
        if slow:
            locked = round(sum(i["value"] for i in slow), 2)
            rec("slow_stock", "stock", "medium" if locked >= 2000 else "low",
                _tx(t("{a} is stuck in slow stock", "{a} धीमे बिकने वाले माल में फँसा है", "{a} न खपणाऱ्या मालात अडकले"),
                    lang, a=fmt_money(locked)),
                _tx(t("These did not sell in 30 days. Offer a combo or a small discount, and order less next time.",
                      "ये 30 दिन में नहीं बिके। कॉम्बो या थोड़ी छूट दें, अगली बार कम मँगाएँ।",
                      "हे 30 दिवसांत खपले नाहीत. कॉम्बो किंवा थोडी सूट द्या, पुढच्या वेळी कमी मागवा."), lang),
                "manual", {}, [{"label": i["name"], "value": fmt_money(i["value"]),
                                "note": f"{fmt_num(i['qty'])} {i['unit']}".strip()} for i in slow[:6]],
                {"label": title_in(t("Money locked", "फँसा पैसा", "अडकलेले पैसे"), lang), "value": locked,
                 "display": fmt_money(locked)})

    # 5. best sellers: never let them run out
    best = sorted((i for i in stock if i["sold_7d"] > 0), key=lambda i: -i["sold_7d"])[:3]
    if best:
        rec("best_sellers", "sales", "low",
            _tx(t("Keep {item} well stocked", "{item} हमेशा भरपूर रखें", "{item} नेहमी भरपूर ठेवा"), lang, item=best[0]["name"]),
            _tx(t("Your fastest sellers this week.", "इस हफ़्ते सबसे तेज़ बिकने वाले।", "या आठवड्यात सर्वात जास्त खपणारे."), lang),
            "open_inventory", {}, [{"label": i["name"], "value": f"{fmt_num(i['sold_7d'])} {i['unit']}".strip(),
                                    "note": _tx(t("{q} left", "{q} बचा", "{q} शिल्लक"), lang,
                                                q=f"{fmt_num(max(i['qty'], 0))} {i['unit']}".strip())} for i in best])

    # 6. the busiest weekday: be ready for it
    vals = [w["value"] for w in weekday]
    if earns and sum(1 for v in vals if v) >= 4:
        mean = sum(vals) / 7
        top = max(range(7), key=lambda i: vals[i])
        if mean and vals[top] >= mean * 1.3:
            rec("best_day", "sales", "low",
                _tx(t("Get ready for {day}", "{day} की तैयारी रखें", "{day} ची तयारी ठेवा"), lang, day=title_in(WEEKDAYS[top], lang)),
                _tx(t("Average sales on {day}: {v}, against {m} on a usual day. Stock up the day before.",
                      "{day} को औसत बिक्री {v}, आम दिन {m}। एक दिन पहले माल भर लें।",
                      "{day} ला सरासरी विक्री {v}, इतर दिवशी {m}. आदल्या दिवशी माल भरा."), lang,
                    day=title_in(WEEKDAYS[top], lang), v=fmt_money(vals[top]), m=fmt_money(round(mean, 2))))

    # 7. records: the guardian needs data
    recent = {d for d in data.entry_days if d >= data.today - timedelta(days=13)}
    if data.entry_count and len(recent) < 7:
        rec("habit", "habit", "low",
            _tx(t("Speak your sales every day", "रोज़ की बिक्री बोलकर लिखें", "रोजची विक्री बोलून लिहा"), lang),
            _tx(t("Only {d} of the last 14 days have records. Daily records make every number here sharper.",
                  "पिछले 14 में से सिर्फ़ {d} दिन का हिसाब है। रोज़ लिखने से हर आँकड़ा सटीक होगा।",
                  "मागील 14 पैकी फक्त {d} दिवसांच्या नोंदी. रोज लिहिल्याने प्रत्येक आकडा अचूक होईल."), lang, d=len(recent)),
            "open_billing")

    recs.sort(key=lambda r: PRIORITY[r["priority"]])
    return recs


def assess(data: analytics.Data, bi: dict, stock: list[dict], lang: str) -> dict:
    """bi = analytics.analyze(...) for the month (its insights and weekday pattern are reused)."""
    earns = bi.get("earns", True)
    ps = pillars(data, stock, earns, lang)
    scored = [p for p in ps if p["score"] is not None]
    score = None
    if scored:
        w = sum(WEIGHTS[p["key"]] for p in scored)
        score = _clamp(sum(p["score"] * WEIGHTS[p["key"]] for p in scored) / w)
    grade = _status(score)
    alerts = [{"key": i["key"], "severity": i["severity"], "title": i["title"], "detail": i["detail"]}
              for i in bi.get("insights", []) if i["severity"] in ("critical", "warning")]
    for it in stock:
        if it["status"] == "out" and it["sold_30d"] > 0:
            alerts.append({"key": f"out:{it['key']}", "severity": "critical",
                           "title": _tx(t("{item} is out of stock", "{item} खत्म हो गया", "{item} संपले"), lang, item=it["name"]),
                           "detail": _tx(t("{q} sold in the last 30 days.", "पिछले 30 दिन में {q} बिका।",
                                           "मागील 30 दिवसांत {q} खपले."), lang,
                                         q=f"{fmt_num(it['sold_30d'])} {it['unit']}".strip())})
    alerts.sort(key=lambda a: analytics.SEVERITY_ORDER.get(a["severity"], 9))
    recs = recommendations(data, stock, bi.get("weekday") or [], earns, lang)
    label = {"good": t("Healthy", "अच्छी हालत", "चांगली स्थिती"), "watch": t("Needs attention", "ध्यान दें", "लक्ष द्या"),
             "risk": t("At risk", "खतरे में", "धोक्यात"), "none": t("Not enough data yet", "अभी पूरा डेटा नहीं", "अजून पुरेसा डेटा नाही")}
    if score is None:
        summary = _tx(t("Speak your sales, udhaar and stock for a few days and your health score appears here.",
                        "कुछ दिन बिक्री, उधार और स्टॉक बोलकर लिखें, यहाँ आपका हेल्थ स्कोर आएगा।",
                        "काही दिवस विक्री, उधारी आणि माल बोलून लिहा, इथे तुमचा हेल्थ स्कोअर येईल."), lang)
    else:
        weakest = min(scored, key=lambda p: p["score"])
        summary = (recs[0]["title"] if recs else weakest["reason"])
    return {"score": score, "grade": grade, "label": title_in(label[grade], lang), "summary": summary,
            "pillars": ps, "alerts": alerts[:8], "recommendations": recs, "has_data": data.entry_count > 0}
