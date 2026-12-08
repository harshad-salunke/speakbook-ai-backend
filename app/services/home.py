"""Data for the Home screen, register cards and the morning briefing."""

from app.models import Business, Person
from app.services import calc, store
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
    if owed and not collections:
        parts.append(say("receivable_brief", c.lang, count=len(owed), total=fmt_money(sum(owed))))
    for reg in c.kinds("quantity"):
        if reg.spec.get("daily"):
            continue
        levels = calc.stock_levels([store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id])])
        low = [k for k, v in levels.items() if v["qty"] <= float(reg.spec.get("low_stock") or 5)]
        if low:
            parts.append(say("low_stock", c.lang, items=", ".join(low[:3])))
        if c.biz.persona == "contractor" and levels:
            item, lv = max(levels.items(), key=lambda kv: kv[1]["qty"])
            parts.append(say("stock_left", c.lang, item=item, qty=f"{fmt_num(lv['qty'])} {lv['unit']}".strip()))
    y_start, y_end = calc.period_range("yesterday")
    for reg in c.kinds("attendance"):
        if c.biz.persona == "contractor":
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
