"""Home insights (Feature E): 3–5 short cards in the owner's language.

Rules in code pick the facts and every number; a template per language writes the sentence.
When AI is on, Gemini may only REPHRASE that sentence more simply — the result is kept only if
it carries exactly the same numbers (otherwise the template stays). Stored in `insights`,
rebuilt each morning (POST /v1/jobs/insights) and whenever newer entries exist.
"""

import logging
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func, select

from app.core.clock import now_ist
from app.core.config import get_settings
from app.models import BusinessSchemeStatus, Entry, Insight, Scheme, SchemeUpdate
from app.services import calc, finance, gemini, inventory, ledger, profiles, store
from app.services.calc import IST
from app.services.messages import base_lang, word
from app.services.numbers import fmt_money, fmt_num, numbers_in, singular_one
from app.services.turnctx import C

log = logging.getLogger("speakbook")
settings = get_settings()

TPL = {
    "collect": {"hi": "{count} लोगों से {total} लेना है। सबसे पुराना: {name}, {days} दिन।",
                "mr": "{count} लोकांकडून {total} येणे आहे. सर्वात जुने: {name}, {days} दिवस.",
                "en": "{total} to collect from {count} people. Oldest: {name}, {days} days."},
    "low_stock": {"hi": "{item} {qty} बचा है। रोज़ {per_day} बिकता है।", "mr": "{item} {qty} शिल्लक आहे. रोज {per_day} विकले जाते.",
                  "en": "Only {qty} {item} left. About {per_day} sells every day."},
    "out_stock": {"hi": "{item} खत्म हो गया है।", "mr": "{item} संपले आहे.", "en": "{item} is out of stock."},
    "lapsed_customer": {"hi": "{name} {days} दिन से नहीं आए, पहले हर हफ्ते आते थे।",
                        "mr": "{name} {days} दिवसांपासून आले नाहीत, आधी दर आठवड्याला यायचे.",
                        "en": "{name} has not come for {days} days; earlier every week."},
    "profit_week": {"hi": "इस हफ्ते मुनाफ़ा {this}, पिछले हफ्ते {last}।", "mr": "या आठवड्यात नफा {this}, मागच्या आठवड्यात {last}.",
                    "en": "Profit this week {this}, last week {last}."},
    "promised": {"hi": "{name} ने {date} तक {amount} देने को कहा था, अभी बाकी है।",
                 "mr": "{name} ने {date} पर्यंत {amount} देतो म्हटले होते, अजून बाकी आहे.",
                 "en": "{name} promised to pay {amount} by {date}; still due."},
    "supplier_due": {"hi": "{name} को {amount} देना है, {days} दिन हो गए।", "mr": "{name} ला {amount} देणे आहे, {days} दिवस झाले.",
                     "en": "{amount} to pay {name}, {days} days now."},
    "deliveries_due": {"hi": "{when} {count} डिलीवरी: {list}।", "mr": "{when} {count} डिलिव्हरी: {list}.",
                       "en": "{count} deliveries {when}: {list}."},
    "late_orders": {"hi": "{count} ऑर्डर लेट हैं: {list}।", "mr": "{count} ऑर्डर उशिरा: {list}.",
                    "en": "{count} orders are late: {list}."},
    "wages_due": {"hi": "शनिवार को {amount} मजदूरी देनी है ({days} दिन)।", "mr": "शनिवारी {amount} मजुरी द्यायची आहे ({days} दिवस).",
                  "en": "{amount} wages due on Saturday ({days} worker-days)."},
    "site_material_low": {"hi": "{site} पर {item} {qty} बचा है।", "mr": "{site} वर {item} {qty} शिल्लक.",
                          "en": "Only {qty} {item} left at {site}."},
    "milk_vs_avg": {"hi": "आज {today} लीटर दूध आया, 7 दिन का औसत {avg} लीटर।", "mr": "आज {today} लिटर दूध आले, 7 दिवसांची सरासरी {avg} लिटर.",
                    "en": "Milk today {today} L; 7-day average {avg} L."},
    "farmer_payments_due": {"hi": "{count} किसानों को {total} देना है।", "mr": "{count} शेतकऱ्यांना {total} द्यायचे आहे.",
                            "en": "{total} to pay {count} farmers."},
    "scheme": {"hi": "आपके बिज़नेस के लिए योजना: {name}", "mr": "तुमच्या व्यवसायासाठी योजना: {name}",
               "en": "A government scheme for your business: {name}"},
    "start": {"hi": "बोलकर शुरू करें: '{example}'", "mr": "बोलून सुरू करा: '{example}'", "en": "Start by saying: '{example}'"},
}
ACTIONS = {
    "remind": {"hi": "रिमाइंडर भेजो", "mr": "आठवण पाठवा", "en": "Send reminder"},
    "order": {"hi": "ऑर्डर बनाओ", "mr": "ऑर्डर बनवा", "en": "Make order"},
    "message": {"hi": "मैसेज लिखो", "mr": "मेसेज लिहा", "en": "Write message"},
    "open_finance": {"hi": "पैसा देखें", "mr": "पैसा पहा", "en": "Open Paisa"},
    "pay": {"hi": "देना देखें", "mr": "देणे पहा", "en": "See dues"},
    "open_orders": {"hi": "ऑर्डर देखें", "mr": "ऑर्डर पहा", "en": "See orders"},
    "labour_bill": {"hi": "लेबर बिल", "mr": "मजुरी बिल", "en": "Labour bill"},
    "open_milk": {"hi": "दूध देखें", "mr": "दूध पहा", "en": "See milk"},
    "open_scheme": {"hi": "योजना देखें", "mr": "योजना पहा", "en": "See scheme"},
    "speak": {"hi": "बोलिए", "mr": "बोला", "en": "Speak"},
}
WHEN = {"today": {"hi": "आज", "mr": "आज", "en": "today"}, "tomorrow": {"hi": "कल", "mr": "उद्या", "en": "tomorrow"}}
PRIORITY = {"promised": 93, "collect": 90, "low_stock": 85, "out_stock": 88, "deliveries_due": 95, "late_orders": 92, "wages_due": 90,
            "site_material_low": 84, "milk_vs_avg": 86, "farmer_payments_due": 88, "supplier_due": 70,
            "lapsed_customer": 60, "profit_week": 65, "scheme": 50}


def _text(kind: str, lang: str, **kw) -> str:
    return singular_one(word(TPL[kind], lang).format(**kw))


def _texts(kind: str, langs: list[str], **kw) -> dict:
    return {l: _text(kind, l, **{k: (v(l) if callable(v) else v) for k, v in kw.items()})
            for l in dict.fromkeys([*langs, "en"])}


def _act(kind: str, lang: str, **kw) -> dict:
    return {"type": kind, "label": word(ACTIONS[kind], lang), **kw}


def due_date(v, today: date) -> date | None:
    """Order due as stored: ISO 'YYYY-MM-DD', or a day of the month ('15')."""
    s = str(v or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None
    if s.isdigit() and 1 <= int(s) <= 31:
        try:
            d = today.replace(day=int(s))
        except ValueError:
            return None
        return d
    return None


# ── rules ─────────────────────────────────────────────────────────────────────────────────
async def r_promised(c: C, langs) -> list[dict]:
    """C12: udhaar promised back by a date ('15 tarikh tak dega') that has come, and he still owes."""
    regs = [r.id for r in c.kinds("ledger")]
    if not regs:
        return []
    today = calc.now_ist().date()
    rows = await store.entries(c.db, c.biz.id, regs)
    best = None
    for e in rows:
        d = due_date((e.values_json or {}).get("due"), today) if float(e.delta or 0) > 0 else None
        if d is None or d > today or (best and d >= best[0]):
            continue
        bal = calc.balance([store.as_dict(x) for x in rows if x.person_id == e.person_id]).value
        if bal > 0 and c.person_by_id(e.person_id):
            best = (d, e.person_id, bal)
    if best is None:
        return []
    d, pid, bal = best
    name = c.person_by_id(pid).name
    return [{"type": "promised", "facts": {"name": name, "amount": bal, "date": d.isoformat()}, "big": bal,
             "texts": _texts("promised", langs, name=name, amount=fmt_money(bal), date=d.strftime("%d %b")),
             "action": {"type": "remind", "person_id": pid}}]


async def r_collect(c: C, langs) -> list[dict]:
    rec = await finance.receivables(c)
    promised = await r_promised(c, langs)
    if not rec["people"]:
        return promised
    old = rec["people"][0]
    return promised + [{"type": "collect", "facts": {"count": rec["count"], "total": rec["total"], "name": old["name"],
                                          "days": old["oldest_days"]},
             "big": rec["total"], "texts": _texts("collect", langs, count=rec["count"], total=fmt_money(rec["total"]),
                                                  name=old["name"], days=old["oldest_days"]),
             "action": {"type": "remind", "person_id": old["person_id"]}}]


async def r_low_stock(c: C, langs) -> list[dict]:
    if not profiles.can(c.biz, "stock") or not ledger.stock_regs(c):
        return []
    items = [i for i in await inventory.items(c) if i["status"] in ("low", "out")]
    if not items:
        return []
    items.sort(key=lambda i: (i["status"] != "out", i["days_cover"] if i["days_cover"] is not None else 99))
    it = items[0]
    if it["status"] == "out" and it["per_day"] == 0 and it["sold_30d"] == 0:
        return []
    names = [i["name"] for i in items[:5]]
    if it["status"] == "out":
        return [{"type": "out_stock", "facts": {"item": it["name"], "qty": it["qty"]}, "big": None,
                 "texts": _texts("out_stock", langs, item=it["name"]), "action": {"type": "order", "items": names}}]
    qty = f"{fmt_num(it['qty'])} {it['unit']}".strip()
    per = f"{fmt_num(it['per_day'])} {it['unit']}".strip()
    return [{"type": "low_stock", "facts": {"item": it["name"], "qty": it["qty"], "per_day": it["per_day"]},
             "big": None, "big_text": qty, "texts": _texts("low_stock", langs, item=it["name"], qty=qty, per_day=per),
             "action": {"type": "order", "items": names}}]


async def r_lapsed(c: C, langs) -> list[dict]:
    today = calc.now_ist().date()
    rows = await store.entries(c.db, c.biz.id, start=calc.now_ist() - timedelta(days=90))
    by: dict[str, list[date]] = {}
    for e in rows:
        if e.person_id and float(e.delta or 0) != 0:
            p = c.person_by_id(e.person_id)
            if p and (p.role or "customer") in ("", "customer", "client"):
                by.setdefault(e.person_id, []).append(store.as_dict(e)["occurred_at"].astimezone(IST).date())
    best = None
    for pid, days in by.items():
        ds = sorted(set(days))
        last = ds[-1]
        gap = (today - last).days
        before = [d for d in ds if d <= last]
        if len(before) < 3 or gap < 21:
            continue
        avg = (before[-1] - before[0]).days / max(len(before) - 1, 1)
        if avg <= 8 and (best is None or gap > best[1]):
            best = (pid, gap)
    if not best:
        return []
    p = c.person_by_id(best[0])
    return [{"type": "lapsed_customer", "facts": {"name": p.name, "days": best[1]}, "big": None,
             "texts": _texts("lapsed_customer", langs, name=p.name, days=best[1]),
             "action": {"type": "message", "person_id": p.id}}]


async def r_profit(c: C, langs) -> list[dict]:
    this = await finance.summary(c, "week")
    if not this["profit_complete"] or not this["cogs"]:
        return []  # only when purchase prices exist for what was sold
    now = calc.now_ist()
    start = now - timedelta(days=now.weekday() + 7)
    last = await summary_between(c, start.replace(hour=0, minute=0, second=0, microsecond=0),
                                 now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday()))
    return [{"type": "profit_week", "facts": {"this": this["profit"], "last": last}, "big": this["profit"],
             "texts": _texts("profit_week", langs, this=fmt_money(this["profit"]), last=fmt_money(last)),
             "action": {"type": "open_finance"}}]


async def summary_between(c: C, start: datetime, end: datetime) -> float:
    rows = await store.entries(c.db, c.biz.id, start=start, end=end)
    sales = expenses = 0.0
    for e in rows:
        k = finance._classify(c, e)
        if k == "sale_cash":
            sales += float(e.amount or 0)
        elif k == "sale_credit":
            sales += float(e.delta)
        elif k in ("expense", "milk_cost"):
            expenses += float(e.amount or 0)
    items = {i["id"]: i for i in await ledger.levels(c)} if ledger.stock_regs(c) else {}
    sold = [{"qty": m["qty"], "buy_price": (items.get(m["item_id"]) or {}).get("buy_price")}
            for m in (await ledger.live_moves(c) if items else [])
            if m["type"] == "out" and m["source"] in ("sale", "document") and start <= m["occurred_at"].astimezone(IST) < end]
    return calc.profit(round(sales, 2), calc.cogs(sold).value, round(expenses, 2)).value


async def r_supplier(c: C, langs) -> list[dict]:
    if not profiles.can(c.biz, "supplier_payable"):
        return []
    pay = await finance.payables(c)
    sup = [p for p in pay["people"] if p["role"] == "supplier"] or []
    if not sup:
        return []
    s = sup[0]
    return [{"type": "supplier_due", "facts": {"name": s["name"], "amount": s["due"], "days": s["oldest_days"]},
             "big": s["due"], "texts": _texts("supplier_due", langs, name=s["name"], amount=fmt_money(s["due"]),
                                              days=s["oldest_days"]),
             "action": {"type": "pay"}}]


async def r_deliveries(c: C, langs) -> list[dict]:
    regs = c.kinds("order")
    if not regs:
        return []
    today = calc.now_ist().date()
    rows = await store.entries(c.db, c.biz.id, [r.id for r in regs])
    pending = [e for e in rows if (e.values_json or {}).get("status", "pending") in ("pending", "ready")]
    out = []
    late = [e for e in pending if (d := due_date((e.values_json or {}).get("due"), today)) and d < today]
    for when, day in (("today", today), ("tomorrow", today + timedelta(days=1))):
        due = [e for e in pending if due_date((e.values_json or {}).get("due"), today) == day]
        if due:
            names = ", ".join(f"{(c.person_by_id(e.person_id).name if c.person_by_id(e.person_id) else '')} "
                              f"{(e.values_json or {}).get('item', '')}".strip() for e in due[:4])
            out.append({"type": "deliveries_due", "facts": {"when": when, "count": len(due)}, "big": None,
                        "big_text": str(len(due)),
                        "texts": _texts("deliveries_due", langs, when=lambda l, w=when: word(WHEN[w], l), count=len(due),
                                        list=names), "action": {"type": "open_orders"}})
            break
    # Weekday deliveries ("Friday tak") are stored as dates: also say the next one within a week
    # (said on a Friday, "Friday tak" is 7 days away).
    if not out:
        week = [e for e in pending if (d := due_date((e.values_json or {}).get("due"), today)) and today < d <= today + timedelta(days=7)]
        if week:
            e = sorted(week, key=lambda x: due_date((x.values_json or {}).get("due"), today))[0]
            d = due_date((e.values_json or {}).get("due"), today)
            names = f"{(c.person_by_id(e.person_id).name if c.person_by_id(e.person_id) else '')} {(e.values_json or {}).get('item', '')}".strip()
            out.append({"type": "deliveries_due", "facts": {"when": d.isoformat(), "count": len(week)}, "big": None,
                        "big_text": str(len(week)),
                        "texts": _texts("deliveries_due", langs, when=d.strftime("%a %d %b"), count=len(week), list=names),
                        "action": {"type": "open_orders"}})
    if late:
        names = ", ".join(f"{(c.person_by_id(e.person_id).name if c.person_by_id(e.person_id) else '')}" for e in late[:4])
        out.append({"type": "late_orders", "facts": {"count": len(late)}, "big": None, "big_text": str(len(late)),
                    "texts": _texts("late_orders", langs, count=len(late), list=names), "action": {"type": "open_orders"}})
    return out


async def r_wages(c: C, langs) -> list[dict]:
    if not profiles.can(c.biz, "labour_attendance"):
        return []
    reg = next(iter(c.kinds("attendance")), None)
    if reg is None:
        return []
    start, end = calc.period_range("week")
    rows = await store.entries(c.db, c.biz.id, [reg.id], start=start, end=end)
    days = calc.person_days([store.as_dict(e) for e in rows])
    if not days:
        return []
    wage = float((c.reg_models[reg.id].settings_json or {}).get("wage") or profiles.of(c.biz).get("default_wage") or 0)
    if not wage:
        return []
    amount = round(days * wage, 2)
    return [{"type": "wages_due", "facts": {"days": days, "wage": wage, "amount": amount}, "big": amount,
             "texts": _texts("wages_due", langs, amount=fmt_money(amount), days=fmt_num(days)),
             "action": {"type": "labour_bill"}}]


async def r_site_material(c: C, langs) -> list[dict]:
    if not profiles.can(c.biz, "sites"):
        return []
    out = []
    for s in await ledger.all_sites(c, active_only=True):
        low = [i for i in await ledger.levels(c, site_id=s.id) if i["status"] in ("low", "out") and i["per_day"] > 0]
        if low:
            it = low[0]
            qty = f"{fmt_num(it['qty'])} {it['unit']}".strip()
            out.append({"type": "site_material_low", "facts": {"site": s.name, "item": it["name"], "qty": it["qty"]},
                        "big": None, "big_text": qty, "texts": _texts("site_material_low", langs, site=s.name, item=it["name"], qty=qty),
                        "action": {"type": "order", "items": [i["name"] for i in low[:5]], "site_id": s.id}})
            break
    return out


async def r_milk(c: C, langs) -> list[dict]:
    reg = next(iter(c.kinds("collection")), None)
    if reg is None:
        return []
    now = calc.now_ist()
    start = (now - timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=start)]
    today = now.date()
    t = round(sum(float(r["values"].get("litres") or 0) for r in rows if r["occurred_at"].astimezone(IST).date() == today), 2)
    prev = [r for r in rows if r["occurred_at"].astimezone(IST).date() < today]
    if not prev and not t:
        return []
    avg = round(sum(float(r["values"].get("litres") or 0) for r in prev) / 7, 1)
    return [{"type": "milk_vs_avg", "facts": {"today": t, "avg": avg}, "big": None, "big_text": f"{fmt_num(t)} L",
             "texts": _texts("milk_vs_avg", langs, today=fmt_num(t), avg=fmt_num(avg)), "action": {"type": "open_milk"}}]


async def r_farmers(c: C, langs) -> list[dict]:
    if not c.kinds("collection"):
        return []
    pay = await finance.payables(c)
    if not pay["people"]:
        return []
    day = (profiles.of(c.biz).get("payment_day") or "").lower()
    wd = finance.WEEKDAYS.get(day)
    if wd is not None and calc.now_ist().weekday() not in (wd, (wd - 1) % 7):
        return []
    return [{"type": "farmer_payments_due", "facts": {"count": pay["count"], "total": pay["total"]}, "big": pay["total"],
             "texts": _texts("farmer_payments_due", langs, count=pay["count"], total=fmt_money(pay["total"])),
             "action": {"type": "pay"}}]


async def r_scheme(c: C, langs) -> list[dict]:
    from app.services import schemes

    since = now_ist() - timedelta(days=14)
    seen = set((await c.db.execute(select(BusinessSchemeStatus.scheme_id).where(
        BusinessSchemeStatus.business_id == c.biz.id))).scalars())
    rows = (await c.db.execute(select(Scheme).where(Scheme.verified == 1))).scalars().all()
    fit = [s for s in rows if schemes.fits(c.biz, s.business_types) and s.id not in seen and
           (not s.states or c.biz.state in s.states)]
    upd = (await c.db.execute(select(SchemeUpdate).where(SchemeUpdate.found_at >= since))).scalars().all()
    upd = [u for u in upd if schemes.fits(c.biz, u.business_types)]
    if upd:
        u = upd[0]
        return [{"type": "scheme", "facts": {"update_id": u.id}, "big": None,
                 "texts": _texts("scheme", langs, name=u.title[:80]), "action": {"type": "open_scheme", "scheme_id": u.scheme_id}}]
    if not fit:
        return []
    s = fit[0]
    return [{"type": "scheme", "facts": {"scheme_id": s.id}, "big": None,
             "texts": {l: _text("scheme", l, name=(s.name or {}).get(base_lang(l)) or (s.name or {}).get("en", s.id))
                       for l in dict.fromkeys([*langs, "en"])},
             "action": {"type": "open_scheme", "scheme_id": s.id}}]


RULES = {"collect": r_collect, "low_stock": r_low_stock, "lapsed_customer": r_lapsed, "profit_week": r_profit,
         "supplier_due": r_supplier, "deliveries_due": r_deliveries, "late_orders": r_deliveries,
         "wages_due": r_wages, "site_material_low": r_site_material, "milk_vs_avg": r_milk,
         "farmer_payments_due": r_farmers, "scheme": r_scheme}


async def rephrase(text: str, lang: str) -> str:
    """Gemini may make the sentence simpler; the numbers must stay exactly the same."""
    if not settings.ai_enabled:
        return text
    try:
        out = await gemini.text("Rewrite this one sentence for a small shop owner in very simple everyday words, same "
                                "language and script. Keep every number exactly as written. Return only the sentence.",
                                text, max_tokens=120)
    except gemini.GeminiError:
        return text
    out = (out or "").strip().strip('"')
    if not out or len(out) > 220 or sorted(numbers_in(out)) != sorted(numbers_in(text)):
        return text
    return out


HOME_EXCLUDED = {"scheme"}


async def build(c: C, rephrase_ai: bool = True) -> list[Insight]:
    langs = list(dict.fromkeys([*c.langs[:3], "hi", "mr", "en"]))
    # Home's business insights are about how the business is doing; government schemes have their own
    # screen (☰ › Sarkari Yojana) and notifications, so the "scheme" rule is not used here.
    rule_keys = [k for k in profiles.of(c.biz).get("insight_rules") or ["collect", "low_stock", "supplier_due"]
                 if k not in HOME_EXCLUDED]
    cards: list[dict] = []
    done = set()
    for key in rule_keys:
        fn = RULES.get(key)
        if fn is None or fn in done:
            continue
        done.add(fn)
        try:
            cards.extend(await fn(c, langs))
        except Exception:  # one broken rule never hides the others
            log.warning("insight rule %s failed", key, exc_info=True)
    for card in cards:
        card["priority"] = PRIORITY.get(card["type"], 50)
    cards.sort(key=lambda x: -x["priority"])
    cards = cards[:5]
    await c.db.execute(delete(Insight).where(Insight.business_id == c.biz.id))
    rows = []
    valid = now_ist() + timedelta(days=1)
    for card in cards:
        texts = card["texts"]
        if rephrase_ai and settings.ai_enabled:
            texts = {**texts, c.lang: await rephrase(texts.get(c.lang) or texts["en"], c.lang)}
        facts = {**card["facts"], "big": card.get("big"), "big_text": card.get("big_text")}
        row = Insight(business_id=c.biz.id, type=card["type"], priority=card["priority"], facts_json=facts,
                      text_by_language_json=texts, action=card["action"], valid_until=valid)
        c.db.add(row)
        rows.append(row)
    await c.db.commit()
    return rows


def insight_json(c: C, r: Insight) -> dict:
    texts = r.text_by_language_json or {}
    text = texts.get(c.lang) or texts.get(base_lang(c.lang)) or texts.get("en", "")
    facts = r.facts_json or {}
    act = dict(r.action or {})
    act["label"] = word(ACTIONS.get(act.get("type", "speak"), ACTIONS["speak"]), c.lang)
    big = facts.get("big")
    return {"id": r.id, "type": r.type, "priority": r.priority, "text": text, "texts": texts,
            "big": big, "big_display": fmt_money(big) if isinstance(big, (int, float)) else (facts.get("big_text") or ""),
            "action": act, "facts": facts}


def getting_started(c: C) -> list[dict]:
    ex = (profiles.of(c.biz).get("examples") or {})
    phrases = ex.get(c.lang) or ex.get(base_lang(c.lang)) or ex.get("hi") or []
    return [{"id": f"start-{i}", "type": "start", "priority": 10, "text": _text("start", c.lang, example=p),
             "texts": {}, "big": None, "big_display": "", "action": _act("speak", c.lang, example=p), "facts": {}}
            for i, p in enumerate(phrases[:3])]


async def current(c: C, force: bool = False) -> list[dict]:
    """Stored insights, rebuilt when entries changed after they were made (a sale, purchase or
    payment) or they expired. A new user gets 'getting started' cards with example phrases."""
    newest_entry = (await c.db.execute(select(func.max(Entry.created_at)).where(Entry.business_id == c.biz.id))).scalar()
    if newest_entry is None and not force:
        return getting_started(c)  # a new user: example phrases, never an insight without data
    rows = (await c.db.execute(select(Insight).where(Insight.business_id == c.biz.id))).scalars().all()
    made = max((r.created_at for r in rows), default=None)
    stale = force or not rows or (newest_entry and made and _aware(newest_entry) > _aware(made)) or \
        any(r.valid_until and _aware(r.valid_until) < now_ist() for r in rows)
    if stale and (newest_entry or force or not rows):
        rows = await build(c)
    # Cards stored before schemes left Home are skipped too.
    out = [insight_json(c, r) for r in sorted(rows, key=lambda r: -r.priority) if r.type not in HOME_EXCLUDED]
    return out or getting_started(c)


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=IST)
