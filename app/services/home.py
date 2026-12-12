"""Data for the Home screen, register cards and the morning briefing."""

from datetime import datetime

from app.models import Business, Person
from app.services import calc, profiles, store
from app.services.calc import IST
from app.services.messages import period_label, say
from app.services.numbers import fmt_money, fmt_num
from app.services.personas import title_in
from app.services.turnctx import C


def business_json(biz: Business) -> dict:
    return {"id": biz.id, "name": biz.name, "persona": biz.persona, "languages": biz.languages,
            "owner_name": biz.owner_name, "city": biz.city, "district": biz.district, "state": biz.state,
            "phone": biz.phone, "upi_id": biz.upi_id, "briefing_time": biz.briefing_time,
            "profile": biz.profile_json}


# What a quick question needs the business to keep before it can be answered ("Who owes?" needs a
# khata, "Low stock" a stock register). A question not listed here needs nothing (e.g. today's account).
def _has_stock(c: C) -> bool:
    return any(r.kind == "quantity" and not r.spec.get("daily") for r in c.regs)


def _has_income(c: C) -> bool:
    return any(r.kind == "money" and r.key != "expenses" for r in c.regs)


QUESTION_NEEDS = {
    "kiska baaki hai": lambda c: bool(c.kinds("ledger")),
    "kisko dena hai": lambda c: bool(c.kinds("ledger")),
    "kya khatam hone wala hai": _has_stock,
    "kitna maal bacha hai": _has_stock,
    "aaj ki bikri kitni": _has_income,
    "aaj ki kamai kitni": _has_income,
    "aaj ka kharcha kitna": lambda c: c.reg("expenses") is not None,
    "is mahine kharcha kitna": lambda c: c.reg("expenses") is not None,
    "aaj kitna doodh aaya": lambda c: bool(c.kinds("collection")),
    "is mahine kitna doodh": lambda c: bool(c.kinds("collection")) or c.reg("milk") is not None,
    "is hafte kitne mazdoor aaye": lambda c: bool(c.kinds("attendance")),
    "bai kitne din nahi aayi": lambda c: bool(c.kinds("attendance")),
    "aaj ki delivery kaun si hai": lambda c: bool(c.kinds("order")),
    "kitne order baaki hai": lambda c: bool(c.kinds("order")),
}


def quick_questions(c: C) -> list[dict]:
    """Home's "Ask quickly" chips for this business: the questions of its business category as the
    catalog has them today (a business keeps up with its type, like with_current_vocab), else the ones
    stored at onboarding (custom / AI-built types), and only those its notebooks can answer."""
    from app.services.personas import PERSONAS

    stored = (c.biz.profile_json or {}).get("quick_questions") or []
    template = (PERSONAS.get(c.biz.persona or "") or {}).get("quick_questions")
    out = []
    for q in template or stored:
        need = QUESTION_NEEDS.get(str(q.get("query") or "").strip().lower())
        if need is not None and not need(c):
            continue
        out.append({"label": title_in(q["label"], c.lang), "query": q["query"]})
    return out


async def register_cards(c: C) -> list[dict]:
    all_rows = await store.entries(c.db, c.biz.id)
    month_start, _ = calc.period_range("month")
    today_start, today_end = calc.period_range("today")
    cards = []
    for reg in c.regs:
        rows = [e for e in all_rows if e.register_id == reg.id]
        dicts = [store.as_dict(e) for e in rows]
        big = reg.spec.get("big_figure", "today_total")
        figure, caption, tone, series_key = "", "", "neutral", "amount"
        if reg.kind == "ledger":
            by_person: dict[str, float] = {}
            for d in dicts:
                if d["person_id"]:
                    by_person[d["person_id"]] = by_person.get(d["person_id"], 0) + d["delta"]
            owed = sum(v for v in by_person.values() if v > 0)
            payable = -sum(v for v in by_person.values() if v < 0)
            if payable > owed:
                figure, caption, tone = fmt_money(payable), {"hi": "देना है", "mr": "द्यायचे", "en": "to pay"}, "received"
            else:
                figure, caption, tone = fmt_money(owed), {"hi": "बाकी", "mr": "बाकी", "en": "due"}, "owed"
        elif reg.kind == "money":
            v = calc.total(calc.in_range(dicts, today_start, today_end)).value
            figure, caption = fmt_money(v), {"hi": "आज", "mr": "आज", "en": "today"}
            tone = "owed" if reg.key == "expenses" else "received"
        elif reg.kind == "quantity":
            if reg.spec.get("daily"):
                v = calc.total(calc.in_range(dicts, month_start, today_end), "qty").value
                figure, caption, series_key = f"{fmt_num(v)} L", {"hi": "इस महीने", "mr": "या महिन्यात", "en": "this month"}, "qty"
            else:
                levels = calc.stock_levels(dicts)
                low = [k for k, v in levels.items() if v["qty"] <= float(reg.spec.get("low_stock") or 5)]
                figure = str(len(levels))
                caption = {"hi": f"सामान · {len(low)} कम", "mr": f"माल · {len(low)} कमी", "en": f"items · {len(low)} low"}
                tone = "owed" if low else "neutral"
                series_key = "qty"
        elif reg.kind == "attendance":
            v = calc.person_days(calc.in_range(dicts, today_start, today_end))
            figure, caption, series_key = fmt_num(v), {"hi": "आज", "mr": "आज", "en": "today"}, "count"
        elif reg.kind == "measure":
            figure = str(len({d["person_id"] for d in dicts if d["person_id"]}))
            caption = {"hi": "ग्राहक", "mr": "ग्राहक", "en": "customers"}
        elif reg.kind == "order":
            pend = [d for d in dicts if d["values"].get("status", "pending") == "pending"]
            figure, caption = str(len(pend)), {"hi": "बाकी ऑर्डर", "mr": "बाकी ऑर्डर", "en": "pending"}
            tone = "owed" if pend else "neutral"
        elif reg.kind == "collection":
            v = calc.total(calc.in_range(dicts, today_start, today_end), "litres").value
            figure, caption, series_key = f"{fmt_num(v)} L", {"hi": "आज", "mr": "आज", "en": "today"}, "litres"
        elif reg.kind == "rate":
            rate = next((r for r in c.kinds("collection")), None)
            cur = (c.reg_models[rate.id].settings_json or {}).get("rate") if rate else None
            figure, caption = fmt_money(float(cur or 0)), {"hi": "प्रति लीटर", "mr": "प्रति लिटर", "en": "per litre"}
        last = rows[0] if rows else None
        last_line = ""
        if last:
            p = c.person_by_id(last.person_id)
            from app.services.tools import readback_line
            rb = readback_line(c, {"register_id": last.register_id, "person": p.name if p else None,
                                   "amount": last.amount, "delta": last.delta, "values": last.values_json})
            last_line = f"{rb['label']} {rb['value']}"
        cards.append({"id": reg.id, "key": reg.key, "kind": reg.kind, "title": c.title(reg),
                      "icon": reg.spec.get("icon", "book"), "figure": figure,
                      "caption": title_in(caption, c.lang) if caption else "", "tone": tone,
                      "series": calc.series_7d(dicts, series_key), "last": last_line, "count": len(rows),
                      "settings": reg.settings, "fields": reg.spec.get("fields", []), "big_figure": big})
    return cards


async def briefing(c: C) -> dict:
    """Today's 20-second summary, persona-aware. Numbers from calc."""
    parts: list[str] = []
    bals: dict[str, float] = {}
    for e in await store.entries(c.db, c.biz.id):
        if e.person_id:
            bals[e.person_id] = bals.get(e.person_id, 0) + (e.delta or 0)
    owed = [v for v in bals.values() if v > 0.5]
    payable = [-v for v in bals.values() if v < -0.5]
    collections = c.kinds("collection")
    # Capabilities, not persona names (rule 6): material left on site and yesterday's labour.
    sites, labour = profiles.can(c.biz, "sites"), profiles.can(c.biz, "labour_attendance")
    if owed and not collections:
        parts.append(say("receivable_brief", c.lang, count=len(owed), total=fmt_money(sum(owed))))
    for reg in c.kinds("quantity"):
        if reg.spec.get("daily"):
            continue
        levels = calc.stock_levels([store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id])])
        low = [k for k, v in levels.items() if v["qty"] <= float(reg.spec.get("low_stock") or 5)]
        if low:
            parts.append(say("low_stock", c.lang, items=", ".join(low[:3])))
        if sites and levels:
            item, lv = max(levels.items(), key=lambda kv: kv[1]["qty"])
            parts.append(say("stock_left", c.lang, item=item, qty=f"{fmt_num(lv['qty'])} {lv['unit']}".strip()))
    y_start, y_end = calc.period_range("yesterday")
    for reg in c.kinds("attendance"):
        if labour:
            rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=y_start, end=y_end)]
            if rows:
                parts.insert(0, say("labour_brief", c.lang, count=fmt_num(calc.person_days(rows))))
    for reg in collections:
        rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=y_start, end=y_end)]
        if rows:
            parts.append(say("milk_brief", c.lang, litres=fmt_num(calc.total(rows, "litres").value)))
        if payable:
            parts.append(say("payable_list", c.lang, count=len(payable), total=fmt_money(sum(payable)), list="").rstrip(": ."))
    for reg in c.kinds("order"):
        rows = await store.entries(c.db, c.biz.id, [reg.id])
        day = str(calc.now_ist().day)
        due = [e for e in rows if (e.values_json or {}).get("status", "pending") == "pending"
               and str((e.values_json or {}).get("due", "")) == day]
        if due:
            names = [f"{(c.person_by_id(e.person_id) or Person(name='')).name} {(e.values_json or {}).get('item', '')}".strip()
                     for e in due]
            parts.insert(0, say("deliveries_today", c.lang, count=len(due), list=", ".join(names[:4])))
    text = ". ".join(p.rstrip(".") for p in parts if p) + "." if parts else say("briefing_empty", c.lang)
    short = " · ".join(p.split(":")[0] for p in parts[:2]) if parts else text
    return {"text": text, "short": short, "lines": parts, "date": calc.now_ist().astimezone(IST).date().isoformat(),
            "period": period_label("today", c.lang)}


def _due_date(value, today):
    """An order's delivery day: an ISO date, or a day of this month ("11")."""
    v = str(value or "").strip()
    if not v:
        return None
    try:
        return datetime.fromisoformat(v[:10]).date()
    except ValueError:
        pass
    try:
        return today.replace(day=int(float(v)))
    except ValueError:
        return None


async def trade_widgets(c: C) -> list[dict]:
    """Home trade widgets (PLAN U2): only for businesses that have the register, only when there is
    something to show. Numbers from calc / the books (rule 1). [{key, title, lines: [{label, value, tone}]}]"""
    out: list[dict] = []
    today = calc.now_ist().date()
    t_start, t_end = calc.period_range("today")
    for reg in c.kinds("collection"):  # milk_shift: today's litres by shift
        rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=t_start, end=t_end)]
        if not rows:
            continue
        lines = []
        for shift, label in (("morning", {"hi": "सुबह", "mr": "सकाळ", "en": "Morning"}),
                             ("evening", {"hi": "शाम", "mr": "संध्याकाळ", "en": "Evening"})):
            part = [r for r in rows if (r["values"].get("shift") or "morning") == shift]
            if part:
                litres = calc.total(part, "litres").value
                lines.append({"label": title_in(label, c.lang), "value": f"{fmt_num(litres)} L · {len(part)}",
                              "tone": "neutral"})
        out.append({"key": "milk_shift", "title": title_in({"hi": "आज का दूध", "mr": "आजचे दूध", "en": "Milk today"}, c.lang),
                    "lines": lines})
    if profiles.can(c.biz, "sites"):  # sites_today: labour and spending per site, today (entries.site_id)
        from app.services import ledger

        names = {s.id: s.name for s in await ledger.all_sites(c, active_only=True)}
        today_rows = await store.entries(c.db, c.biz.id, start=t_start, end=t_end)
        per: dict[str, dict] = {}
        for e in today_rows:
            sid = e.site_id or (e.values_json or {}).get("site_id")
            reg = c.reg_by_id(e.register_id)
            if sid not in names or reg is None:
                continue
            row = per.setdefault(sid, {"att": [], "money": []})
            if reg.kind == "attendance":
                row["att"].append(store.as_dict(e))
            elif reg.kind == "money":
                row["money"].append(store.as_dict(e))
        lines = []
        for sid, row in per.items():
            days, spent = calc.person_days(row["att"]), calc.total(row["money"], "amount").value
            parts = []
            if days:
                parts.append(f"{fmt_num(days)} " + title_in({"hi": "मजदूर", "mr": "मजूर", "en": "labour"}, c.lang))
            if spent:
                parts.append(fmt_money(spent))
            if parts:
                lines.append({"label": names[sid], "value": " · ".join(parts), "tone": "neutral"})
        if lines:
            out.append({"key": "sites_today", "title": title_in({"hi": "आज साइट पर", "mr": "आज साइटवर",
                                                                  "en": "Sites today"}, c.lang), "lines": lines})
        w_start, w_end = calc.period_range("week")
        for reg in c.kinds("attendance"):  # labour_payable: this week's wages (only once a wage is set)
            wage = float((reg.settings or {}).get("wage") or 0)
            rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=w_start, end=w_end)]
            days = calc.person_days(rows)
            if wage and days:
                total = calc.total([{"amount": days * wage, "values": {}}], "amount").value
                out.append({"key": "labour_payable",
                            "title": title_in({"hi": "इस हफ्ते की मजदूरी", "mr": "या आठवड्याची मजुरी",
                                               "en": "Wages this week"}, c.lang),
                            "lines": [{"label": f"{fmt_num(days)} × {fmt_money(wage)}", "value": fmt_money(total),
                                       "tone": "owed"}]})
    for reg in c.kinds("order"):  # orders_due: due today and late, still pending
        late, due_today = [], []
        for e in await store.entries(c.db, c.biz.id, [reg.id]):
            v = e.values_json or {}
            if v.get("status", "pending") != "pending":
                continue
            d = _due_date(v.get("due"), today)
            if d is None:
                continue
            name = f"{(c.person_by_id(e.person_id) or Person(name='')).name} {v.get('item', '')}".strip()
            (late if d < today else due_today if d == today else []).append(name)
        if late or due_today:
            lines = []
            if due_today:
                lines.append({"label": title_in({"hi": "आज देने हैं", "mr": "आज द्यायचे", "en": "Due today"}, c.lang),
                              "value": f"{len(due_today)} · {', '.join(due_today[:3])}", "tone": "neutral"})
            if late:
                lines.append({"label": title_in({"hi": "देर हो गई", "mr": "उशीर झाला", "en": "Late"}, c.lang),
                              "value": f"{len(late)} · {', '.join(late[:3])}", "tone": "alert"})
            out.append({"key": "orders_due", "title": title_in({"hi": "ऑर्डर", "mr": "ऑर्डर", "en": "Orders"}, c.lang),
                        "lines": lines})
    return out


async def ledger_totals(c: C) -> dict:
    """The two columns of the bahi-khata for Home: what others owe us and what we owe them.
    Same rule as the briefing: a person's balance is the sum of their entries' deltas."""
    bals: dict[str, float] = {}
    for e in await store.entries(c.db, c.biz.id):
        if e.person_id:
            bals[e.person_id] = bals.get(e.person_id, 0) + (e.delta or 0)
    owed = [v for v in bals.values() if v > 0.5]
    payable = [-v for v in bals.values() if v < -0.5]
    return {"receivable": round(sum(owed), 2), "receivable_display": fmt_money(sum(owed)), "receivable_people": len(owed),
            "payable": round(sum(payable), 2), "payable_display": fmt_money(sum(payable)), "payable_people": len(payable)}
