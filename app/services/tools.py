"""The orchestrator's tools. Every number here comes from calc over stored entries.

add_entries · get_balance · get_totals · make_bill · make_report_pdf · ask_followup · undo_last
· update_profile (write_reply / explain_text / run_skill live in skills_engine.py).
"""

import re
from datetime import date, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import delete, select

from app.models import Document, Entry, Person, Register, Sheet
from app.services import calc, documents, inventory, pdf_words, sheets, store
from app.services.calc import IST
from app.services.messages import (ALL_WORD, NEW_WORD, join_options, period_label, say, word)
from app.services.pdf_words import pdf_lang
from app.services.numbers import fmt_money, fmt_num
from app.services.personas import money_register, title_in
from app.services.rules import Draft, RegSpec
from app.services.turnctx import C, Out

ACTION_LABELS = {
    "confirm": {"hi": "हाँ, सही", "mr": "हो, बरोबर", "en": "Yes, save"},
    "cancel": {"hi": "नहीं", "mr": "नाही", "en": "No"},
    "undo": {"hi": "वापस लें", "mr": "मागे घ्या", "en": "Undo"},
    "type": {"hi": "यहाँ लिखें", "mr": "इथे लिहा", "en": "Type here"},
    "download": {"hi": "PDF डाउनलोड", "mr": "PDF डाउनलोड", "en": "Download PDF"},
    "whatsapp": {"hi": "WhatsApp", "mr": "WhatsApp", "en": "WhatsApp"},
    "share": {"hi": "शेयर", "mr": "शेअर", "en": "Share"},
    "copy": {"hi": "कॉपी", "mr": "कॉपी", "en": "Copy"},
}
LEDGER_FLOW_LABELS = {
    "credit": {"hi": "उधार", "mr": "उधारी", "en": "Credit"},
    "paid": {"hi": "पैसे मिले", "mr": "पैसे मिळाले", "en": "Paid"},
    # money given to a worker ahead of wages (U4): the labour bill takes it off his pay
    "advance": {"hi": "एडवांस (मजदूरी से कटेगा)", "mr": "उचल (मजुरीतून कापली जाईल)", "en": "Advance (off wages)"},
    # money paid to a supplier lowers what we owe him (it is not credit he took)
    "supplier_paid": {"hi": "सप्लायर को दिए", "mr": "सप्लायरला दिले", "en": "Paid to supplier"},
}
STATUS_LABELS = {
    "present": {"hi": "आए", "mr": "हजर", "en": "present"},
    "absent": {"hi": "नहीं आए", "mr": "गैरहजर", "en": "absent"},
    "half": {"hi": "आधा दिन", "mr": "अर्धा दिवस", "en": "half day"},
}
HALF_DAYS = {"hi": "आधे दिन", "mr": "अर्धे दिवस", "en": "half days"}
# Statement / labour-bill PDF columns; the 7 PDF languages via pdf_words (owner decision 2026-12-11).
PDF_HEAD = {
    "date": {"hi": "तारीख", "mr": "तारीख", "en": "Date"}, "litres": {"hi": "लीटर", "mr": "लिटर", "en": "Litres"},
    "fat": {"hi": "फैट", "mr": "फॅट", "en": "Fat"}, "amount": {"hi": "रकम", "mr": "रक्कम", "en": "Amount"},
    "details": {"hi": "विवरण", "mr": "तपशील", "en": "Details"}, "balance": {"hi": "बाकी", "mr": "बाकी", "en": "Balance"},
    "days": {"hi": "दिन", "mr": "दिवस", "en": "Days"}, "rate": {"hi": "रेट", "mr": "दर", "en": "Rate"},
    "full_days": {"hi": "पूरे दिन", "mr": "पूर्ण दिवस", "en": "Full days"},
    "half_days": {"hi": "आधे दिन", "mr": "अर्धे दिवस", "en": "half days"},
}
pdf_words.merge(PDF_HEAD, "h")


def _heads(lang: str, *keys: str) -> list[str]:
    return [word(PDF_HEAD[k], lang) for k in keys]
BAAKI = {"hi": "बाकी", "mr": "बाकी", "en": "due"}
ADVANCE_WORD = {"hi": "एडवांस", "mr": "उचल", "en": "advance"}
DUE_BY = {"hi": "{date} तक", "mr": "{date} पर्यंत", "en": "by {date}"}
pdf_words.merge({"advance": ADVANCE_WORD}, "w")


def action(c: C, aid: str, **kw) -> dict:
    return {"id": aid, "label": word(ACTION_LABELS.get(aid, {"en": aid}), c.lang), **kw}


def wa_link(phone: str, text: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        digits = "91" + digits
    return f"https://wa.me/{digits}?text={quote(text)}"


def send_actions(c: C, person: Person | None, text: str, url: str = "") -> list[dict]:
    """WhatsApp straight to the chat when the number is saved; otherwise the share sheet."""
    msg = f"{text}\n{url}".strip() if url and url not in text else text
    phone = (person.whatsapp or person.phone) if person else ""
    if phone:
        return [action(c, "whatsapp", url=wa_link(phone, msg), text=msg)]
    return [action(c, "share", text=msg, url=url, person_id=person.id if person else None)]


# ── people ────────────────────────────────────────────────────────────────────────────────
async def recent_people(c: C, register_ids: list[str] | None = None, n: int = 3) -> list[Person]:
    rows = await store.entries(c.db, c.biz.id, register_ids=register_ids, limit=60)
    seen: list[Person] = []
    for e in rows:
        p = c.person_by_id(e.person_id)
        if p and p not in seen:
            seen.append(p)
        if len(seen) >= n:
            break
    return seen


async def ask_person(c: C, pending: dict, register: RegSpec | None = None, with_new: bool = False,
                     with_all: bool = False) -> Out:
    people = await recent_people(c, [register.id] if register else None)
    opts = [p.name for p in people]
    if with_new:
        opts.append(word(NEW_WORD, c.lang))
    if with_all:
        opts.append(word(ALL_WORD, c.lang))
    noun = title_in(register.spec.get("person_noun"), c.lang) if register and register.spec.get("person_noun") else ""
    text = say("ask_person_noun", c.lang, noun=noun, options=join_options(opts, c.lang)) if noun and c.lang != "en" \
        else say("ask_person", c.lang, options=join_options(opts, c.lang))
    c.session["pending"] = {**pending, "slot": "person", "options": opts}
    return followup(c, "ask_person", text, opts)


def followup(c: C, intent: str, question: str, options: list[str], card: dict | None = None) -> Out:
    return Out(intent, output_mode="followup", speak_text=question, card=card,
               followup={"question": question, "options": options}, reopen_mic=6)


async def resolve_person(c: C, name: str | None, is_context: bool, pending: dict,
                         register: RegSpec | None = None) -> tuple[Person | None, Out | None]:
    """Find the person meant ("iska" = the open chat). Ask when it is unclear."""
    if is_context:
        name = c.ctx.chat_title
        if not name:
            return None, await ask_person(c, pending, register)
    if not name:
        return None, await ask_person(c, pending, register)
    found = store.match_people(name, c.people)
    if len(found) > 1 and found[0].name.lower() != name.lower():
        opts = [f"{p.name}" + (f" ({p.phone[-4:]})" if p.phone else "") for p in found[:3]]
        c.session["pending"] = {**pending, "slot": "person", "options": [p.name for p in found[:3]]}
        return None, followup(c, "ask_person", say("ask_person", c.lang, options=join_options(opts, c.lang)),
                              [p.name for p in found[:3]])
    if found:
        return found[0], None
    return None, None


# ── entries ───────────────────────────────────────────────────────────────────────────────
def serialize(d: Draft, person_name: str | None) -> dict:
    return {"register_id": d.register.id, "person": person_name or d.person, "amount": d.amount,
            "delta": d.delta, "values": d.values}


def readback_line(c: C, item: dict) -> dict:
    reg = c.reg_by_id(item["register_id"])
    if reg is None:
        return {"label": "?", "value": ""}
    v = item.get("values") or {}
    who = item.get("person") or ""
    label = f"{who} · {c.title(reg)}" if who else c.title(reg)
    tone = "neutral"
    if reg.kind == "ledger":
        value = ("+" if item["delta"] > 0 else "−") + fmt_money(abs(item["delta"]))
        tone = "owed" if item["delta"] > 0 else "received"
        # Say the direction, not the register name: "Sunita · पैसे मिले ₹200", never "· उधार" for a repayment.
        key = "credit" if item["delta"] > 0 else "paid"
        if item["delta"] > 0 and v.get("note") == "worker_advance":
            key = "advance"
        elif item["delta"] > 0 and (v.get("note") == "supplier_payment" or any(
                p.role == "supplier" and p.name == who for p in c.people)):
            key = "supplier_paid"
        flow = word(LEDGER_FLOW_LABELS[key], c.lang)
        label = f"{who} · {flow}" if who else flow
        if v.get("due") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v["due"])):  # C12: promised back by
            label += " · " + word(DUE_BY, c.lang).format(date=datetime.strptime(v["due"], "%Y-%m-%d").strftime("%d %b"))
    elif reg.kind == "money":
        value = fmt_money(item["amount"])
        tone = "owed" if reg.key == "expenses" else "received"
        if v.get("note"):
            label += f" · {v['note']}"
    elif reg.kind == "quantity":
        q = float(v.get("qty") or 0)
        value = ("= " if v.get("set") else ("+" if q >= 0 else "−")) + f"{fmt_num(abs(q))} {v.get('unit', '')}".strip()
        label = f"{v.get('item') or ''} · {c.title(reg)}".strip(" ·")
        if item.get("amount"):
            value += f" · {fmt_money(item['amount'])}"
    elif reg.kind == "attendance":
        value = fmt_num(v["count"]) if v.get("count") else word(STATUS_LABELS.get(v.get("status", "present")), c.lang)
        tone = "owed" if v.get("status") == "absent" else "received"
    elif reg.kind == "measure":
        names = {f["key"]: title_in(f.get("label", f["key"]), c.lang) for f in reg.spec.get("fields", [])}
        value = " · ".join(f"{names.get(k, k)} {fmt_num(val)}" for k, val in v.items() if isinstance(val, (int, float)))
    elif reg.kind == "collection":
        parts = [f"{fmt_num(v.get('litres', 0))} L"]
        if v.get("fat"):
            parts.append(f"fat {fmt_num(v['fat'])}")
        if item.get("amount"):
            parts.append(fmt_money(item["amount"]))
        value = " · ".join(parts)
    elif reg.kind == "order":
        value = f"{fmt_num(v.get('qty', 1))} × {v.get('item', '')} @ {fmt_money(v.get('price', 0))}"
        if v.get("due"):
            value += f" · {v['due']}"
    elif reg.kind == "rate":
        value = fmt_money(v.get("rate", item["amount"]))
    else:
        value = fmt_money(item.get("amount") or 0)
    return {"label": label, "value": value, "tone": tone}


STT_UNSURE = 0.5  # below this the phone's recogniser itself doubts what it heard


def stt_unsure(c: C) -> bool:
    """The speech recogniser's own confidence for this turn was low. 0 (or none) means the phone
    did not compute one: many recognisers report 0.0 for 'unknown', so it is not 'unsure'."""
    try:
        v = float(c.extra.get("stt_confidence") or 0)
    except (TypeError, ValueError):
        return False
    return 0 < v < STT_UNSURE


def needs_confirm(items: list[dict], c: C) -> bool:
    """Save straight away (with Undo). Ask only when we are genuinely unsure: a number the owner
    never said, a low-confidence parse, or money the phone itself may have mis-heard."""
    if stt_unsure(c) and any(float(it.get("amount") or 0) or (it.get("values") or {}).get("qty") for it in items):
        return True
    return any(float(it.get("confidence") if it.get("confidence") is not None else 1.0) < 0.6 for it in items)


async def propose_entries(c: C, items: list[dict], spoken_check: bool = False) -> Out:
    """Read back money / measurement entries and wait for haan / ho / yes; save the rest."""
    from app.services import finale_voice
    finale_voice.apply_rate_chart(c, items)  # dairy: rate from the fat chart
    finale_voice.feed_to_farmer(c, c.extra.get("said") or "", items)  # dairy: feed given = deduction
    lines = [readback_line(c, it) for it in items]
    if not needs_confirm(items, c):
        return await save_entries(c, items)
    c.session["pending"] = {"type": "confirm_entries", "slot": "confirm", "entries": items}
    q = say("confirm_q", c.lang)
    card = {"title": q, "lines": lines, "tone": "neutral"}
    out = Out("confirm_entries", output_mode="card", card=card,
              followup={"question": q, "options": [word(ACTION_LABELS["confirm"], c.lang),
                                                   word(ACTION_LABELS["cancel"], c.lang)], "slot": "confirm"},
              actions=[action(c, "confirm"), action(c, "cancel")], reopen_mic=6)
    if stt_unsure(c):  # maybe mis-heard: say what will be saved, then ask ("Ramesh · उधार +₹250. सही है?")
        heard = "; ".join(f"{l['label']} {l['value']}".strip() for l in lines[:3])
        out.speak_text = f"{heard}. {q}" if heard else q
    elif spoken_check:
        out.speak_text = q
    return out


async def save_entries(c: C, items: list[dict]) -> Out:
    batch = store.new_batch()
    from datetime import timedelta

    from app.services import rules

    # "Ramesh kal aaya tha": yesterday's work is dated yesterday (same time of day), never today.
    when = calc.now_ist() - timedelta(days=1) if rules.said_yesterday(c.extra.get("said") or "") else calc.now_ist()
    saved: list[Entry] = []
    touched: set[str] = set()
    for it in items:
        reg = c.reg_by_id(it["register_id"])
        if reg is None:
            continue
        person = None
        if it.get("person"):
            # The open chat's title names this person for sure: learn it as an alias.
            chat = bool(c.ctx.chat_title) and it["person"] == c.ctx.chat_title
            person = await store.get_or_create_person(c.db, c.biz, it["person"], c.people, trusted_alias=chat)
            touched.add(person.id)
        values = {**(it.get("values") or {}), "batch": batch}
        site_id = await store.own_site_id(c.db, c.biz.id, values.get("site_id"))
        if values.get("site_id") and not site_id:
            values = {k: v for k, v in values.items() if k not in ("site_id", "site")}  # not this business's site
        e = Entry(business_id=c.biz.id, register_id=reg.id, person_id=person.id if person else None, site_id=site_id,
                  occurred_at=when,
                  values_json=values, amount=float(it.get("amount") or 0), delta=float(it.get("delta") or 0),
                  source=c.source, confidence=float(it.get("confidence") or 1.0), created_by=c.user_id)
        c.db.add(e)
        saved.append(e)
        if reg.kind == "rate" and values.get("rate"):
            for coll in c.kinds("collection"):
                m = c.reg_models[coll.id]
                m.settings_json = {**(m.settings_json or {}), "rate": values["rate"]}
        if reg.kind == "quantity" and values.get("rate") and values.get("item"):
            m = c.reg_models[reg.id]
            prices = dict((m.settings_json or {}).get("prices") or {})
            prices[str(values["item"]).lower()] = values["rate"]
            m.settings_json = {**(m.settings_json or {}), "prices": prices}
    await c.db.commit()
    c.session["pending"] = None
    lines = [readback_line(c, it) for it in items]
    card = {"title": say("saved", c.lang), "lines": lines, "tone": "received"}
    # Show the person's new balance under a money entry so the owner sees what moved.
    if len(touched) == 1:
        pid = next(iter(touched))
        bal = calc.balance([store.as_dict(e) for e in await store.entries(c.db, c.biz.id, person_id=pid)])
        p = c.person_by_id(pid)
        if p and bal.value:
            card["value"] = fmt_money(abs(bal.value)) + (f" {word(BAAKI, c.lang)}" if bal.value > 0 else "")
            card["working"] = f"{bal.working} = {fmt_num(bal.value)}" if "−" in bal.working else ""
            card["person_id"] = p.id
            card["tone"] = "owed" if bal.value > 0 else "received"
    entries_json = [store.entry_json(e, c.reg_models.get(e.register_id), c.person_by_id(e.person_id)) for e in saved]
    extra_actions = []
    owed = {e.person_id: None for e in saved if e.person_id and float(e.delta or 0) > 0}
    if owed and any(p.credit_limit for p in c.people if p.id in owed):  # C12: past his udhaar limit?
        from app.services import finale_voice
        for pid in owed:
            owed[pid] = calc.balance([store.as_dict(e) for e in await store.entries(c.db, c.biz.id, person_id=pid)]).value
        note = await finale_voice.credit_limit_note(c, owed)
        if note:
            card["lines"] = [*card.get("lines", []), note]
    if any(c.reg_by_id(it["register_id"]) and c.reg_by_id(it["register_id"]).kind == "quantity" for it in items):
        from app.services import finale_voice
        note = await finale_voice.negative_stock_note(c, items)
        if note:
            card["lines"] = [*card.get("lines", []), note]
            extra_actions.append({"id": "open_route", "route": "/scan",
                                  "label": word({"hi": "बिल स्कैन करें", "mr": "बिल स्कॅन करा", "en": "Scan a bill"}, c.lang)})
    # Spoken: "सेव हो गया: Ramesh ₹500" — short, so the owner hears what was written.
    heard = ", ".join(f"{l['label']} {l['value']}".replace("+", "").replace("−", "") for l in lines[:2])
    return Out("entries_saved", output_mode="card", card=card, actions=[action(c, "undo"), *extra_actions],
               entries=entries_json,
               chime=True, speak_text=f"{say('saved', c.lang)}: {heard}" if heard else say("saved", c.lang))


async def undo_last(c: C) -> Out:
    victims = await store.undo_last_batch(c.db, c.biz)
    if not victims:
        return Out("undo", speak_text=say("nothing_to_undo", c.lang), card={"title": say("nothing_to_undo", c.lang)})
    lines = [readback_line(c, {"register_id": e.register_id, "person": (c.person_by_id(e.person_id) or Person(name="")).name,
                               "amount": e.amount, "delta": e.delta, "values": e.values_json}) for e in victims]
    return Out("undo", output_mode="card", speak_text=say("undone", c.lang),
               card={"title": say("undone", c.lang), "lines": lines, "tone": "alert"}, chime=True)


async def correct_last(c: C, old: float, new: float) -> Out:
    """'Galat, 300 nahi 350': change the number in the last entry (U4), with a read-back."""
    from app.services import ledger

    e = await store.correct_last(c.db, c.biz, old, new)
    if e is None:
        text = say("cannot_correct", c.lang, old=fmt_num(old))
        return Out("correct", speak_text=text, card={"title": text, "tone": "neutral"}, ok=False)
    reg = c.reg_by_id(e.register_id)
    if reg and reg.kind == "quantity":
        await ledger.sync(c)
    line = readback_line(c, {"register_id": e.register_id, "person": (c.person_by_id(e.person_id) or Person(name="")).name,
                             "amount": e.amount, "delta": e.delta, "values": e.values_json})
    text = say("corrected", c.lang, old=fmt_num(old), new=fmt_num(new))
    return Out("correct", speak_text=text, card={"title": text, "lines": [line]}, chime=True)


# ── questions ─────────────────────────────────────────────────────────────────────────────
async def person_balance(c: C, person: Person) -> calc.Result:
    rows = await store.entries(c.db, c.biz.id, person_id=person.id)
    return calc.balance([store.as_dict(e) for e in rows])


async def get_balance(c: C, name: str | None, is_context: bool) -> Out:
    person, ask = await resolve_person(c, name, is_context, {"type": "balance"})
    if ask:
        return ask
    if person is None:
        text = say("unknown_person", c.lang, name=name or "")
        return Out("balance", speak_text=text, card={"title": text, "tone": "neutral"})
    bal = await person_balance(c, person)
    amount = fmt_money(abs(bal.value))
    if bal.value > 0:
        text = say("balance", c.lang, name=person.name, amount=amount, working=bal.working)
        tone = "owed"
    elif bal.value < 0:
        text = say("balance_payable", c.lang, name=person.name, amount=amount, working=bal.working)
        tone = "received"
    else:
        text = say("balance_zero", c.lang, name=person.name)
        tone = "neutral"
    card = {"title": person.name, "value": amount + (f" {word(BAAKI, c.lang)}" if bal.value > 0 else ""),
            "working": bal.working if "−" in bal.working else "", "tone": tone, "person_id": person.id}
    out = Out("balance", speak_text=text, card=card)
    # Asked inside the customer's chat → answer the customer, typed into the box.
    reply = ""
    if bal.value > 0:
        rlang = c.recipient_lang(person)
        reply = say("reply_balance", rlang, greeting=_greeting(c, rlang), name=person.name.split()[0], amount=amount)
    if reply and c.ctx.can_type and (is_context or _same_person(person, c.ctx.chat_title)):
        out.intent, out.output_mode, out.type_text = "reply_balance", "type", reply
        out.speak_text = say("written", c.lang)
    elif reply:
        out.actions = send_actions(c, person, reply)
    return out


def _greeting(c: C, rlang: str) -> str:
    from app.services.lang import pack
    return pack(rlang.split("_")[0]).reply_greeting


def _same_person(p: Person, chat_title: str) -> bool:
    return bool(chat_title) and store.name_score(p.name, chat_title.split()[0]) >= 0.85


async def balances(c: C) -> list[tuple[Person, float]]:
    rows = await store.entries(c.db, c.biz.id)
    by_person: dict[str, float] = {}
    for e in rows:
        if e.person_id:
            by_person[e.person_id] = by_person.get(e.person_id, 0.0) + (e.delta or 0.0)
    out = [(c.person_by_id(pid), round(v, 2)) for pid, v in by_person.items()]
    return [(p, v) for p, v in out if p is not None and abs(v) >= 0.5]


async def pending_list(c: C, payable: bool = False) -> Out:
    bals = [(p, v) for p, v in await balances(c) if (v < 0 if payable else v > 0)]
    bals.sort(key=lambda x: -abs(x[1]))
    if not bals:
        text = say("none_pending", c.lang)
        return Out("pending_list", speak_text=text, card={"title": text})
    total = sum(abs(v) for _, v in bals)
    listing = ", ".join(f"{p.name} {fmt_money(abs(v))}" for p, v in bals[:5])
    text = say("payable_list" if payable else "pending_list", c.lang, count=len(bals), total=fmt_money(total),
               list=listing)
    lines = [{"label": p.name, "value": fmt_money(abs(v)), "tone": "received" if payable else "owed",
              "person_id": p.id} for p, v in bals[:20]]
    return Out("payable_list" if payable else "pending_list", speak_text=text,
               card={"title": fmt_money(total), "value": fmt_money(total), "lines": lines,
                     "tone": "received" if payable else "owed"})


def _range(period: str, month: int | None):
    return calc.period_range(period or "today", month=month)


async def totals(c: C, reg: RegSpec, period: str, month: int | None = None) -> Out:
    start, end = _range(period, month)
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=start, end=end)]
    plabel = period_label("month" if month else period or "today", c.lang)
    if reg.kind == "collection":
        # "aaj subah kitna doodh aaya": only that shift (the register's own morning / evening words)
        from app.services.rules import has_phrase

        said = " ".join((c.extra.get("said") or "").lower().split())
        shift = ("evening" if has_phrase(said, reg.spec.get("evening_words", []))
                 else "morning" if has_phrase(said, reg.spec.get("morning_words", [])) else "")
        if shift:
            rows = [r for r in rows if (r["values"].get("shift") or "morning") == shift]
            plabel += " · " + word({"morning": {"hi": "सुबह", "mr": "सकाळ", "en": "morning"},
                                    "evening": {"hi": "शाम", "mr": "संध्याकाळ", "en": "evening"}}[shift], c.lang)
        litres = calc.total(rows, "litres")
        amt = calc.total(rows)
        value = f"{fmt_num(litres.value)} L · {fmt_money(amt.value)}"
        working = ""
    elif reg.kind == "quantity" and reg.spec.get("daily"):
        q = calc.total(rows, "qty")
        amt = calc.total(rows)
        value = f"{fmt_num(q.value)} {reg.settings.get('unit') or 'L'}" + (f" · {fmt_money(amt.value)}" if amt.value else "")
        working = ""
    elif reg.kind == "ledger":
        given = sum(r["delta"] for r in rows if r["delta"] > 0)
        got = -sum(r["delta"] for r in rows if r["delta"] < 0)
        value = f"+{fmt_money(given)} / −{fmt_money(got)}"
        working = ""
    else:
        res = calc.total(rows)
        value, working = fmt_money(res.value), res.working
    text = say("totals", c.lang, period=plabel, register=c.title(reg), value=value)
    return Out("totals", speak_text=text, card={"title": f"{c.title(reg)} · {plabel}", "value": value,
                                                 "working": working if working != value.strip("₹") else ""})


async def attendance_total(c: C, reg: RegSpec, person_name: str | None, period: str, month: int | None) -> Out:
    start, end = _range(period, month)
    person = None
    if person_name:
        found = store.match_people(person_name, c.people)
        person = found[0] if found else None
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], person_id=person.id if person else None,
                                                          start=start, end=end)]
    days = calc.person_days(rows)
    noun = title_in(reg.spec.get("person_noun") or "", c.lang)
    plabel = period_label("month" if month else period, c.lang)
    text = say("attendance_total", c.lang, period=plabel, value=fmt_num(days), noun=noun)
    return Out("attendance_total", speak_text=text,
               card={"title": f"{c.title(reg)} · {plabel}", "value": fmt_num(days),
                     "working": f"{person.name}" if person else ""})


async def absent_days(c: C, reg: RegSpec, person_name: str | None, period: str, month: int | None) -> Out:
    start, end = _range(period or "month", month)
    person = store.match_people(person_name, c.people)[0] if person_name and store.match_people(person_name, c.people) else None
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], person_id=person.id if person else None,
                                                          start=start, end=end)]
    n = calc.absent_days(rows)
    plabel = period_label("month" if month else period or "month", c.lang)
    text = say("absent_days", c.lang, period=plabel, value=n)
    return Out("absent_days", speak_text=text, card={"title": f"{person_name or c.title(reg)} · {plabel}",
                                                     "value": str(n), "tone": "owed" if n else "received"})


async def day_summary(c: C, period: str = "today", month: int | None = None) -> Out:
    start, end = _range(period, month)
    rows = await store.entries(c.db, c.biz.id, start=start, end=end)
    plabel = period_label("month" if month else period, c.lang)
    parts, lines = [], []
    for reg in c.regs:
        rr = [store.as_dict(e) for e in rows if e.register_id == reg.id]
        if not rr:
            continue
        if reg.kind == "money":
            v = calc.total(rr).value
            parts.append(f"{c.title(reg)} {fmt_money(v)}")
            lines.append({"label": c.title(reg), "value": fmt_money(v),
                          "tone": "owed" if reg.key == "expenses" else "received"})
        elif reg.kind == "ledger":
            given = sum(r["delta"] for r in rr if r["delta"] > 0)
            got = -sum(r["delta"] for r in rr if r["delta"] < 0)
            if given:
                lbl = f"{c.title(reg)} " + word({"hi": "दिया", "mr": "दिली", "en": "given"}, c.lang)
                parts.append(f"{lbl} {fmt_money(given)}")
                lines.append({"label": lbl, "value": fmt_money(given), "tone": "owed"})
            if got:
                lbl = word({"hi": "मिले", "mr": "मिळाले", "en": "received"}, c.lang)
                parts.append(f"{lbl} {fmt_money(got)}")
                lines.append({"label": lbl, "value": fmt_money(got), "tone": "received"})
        elif reg.kind == "attendance":
            d = calc.person_days(rr)
            parts.append(f"{c.title(reg)} {fmt_num(d)}")
            lines.append({"label": c.title(reg), "value": fmt_num(d)})
        elif reg.kind == "collection":
            lit = calc.total(rr, "litres").value
            parts.append(f"{c.title(reg)} {fmt_num(lit)} L")
            lines.append({"label": c.title(reg), "value": f"{fmt_num(lit)} L"})
        elif reg.kind in ("quantity", "order"):
            lines.append({"label": c.title(reg), "value": str(len(rr))})
    if not parts and not lines:
        text = say("nothing_logged", c.lang, period=plabel)
        return Out("day_summary", speak_text=text, card={"title": text})
    text = say("day_summary", c.lang, period=plabel, parts=" · ".join(parts) or f"{len(rows)}")
    return Out("day_summary", speak_text=text, card={"title": plabel.capitalize(), "lines": lines})


async def stock(c: C, reg: RegSpec, item: str | None) -> Out:
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id])]
    levels = calc.stock_levels(rows)
    if item:
        lv = levels.get(item.lower())
        qty = f"{fmt_num(lv['qty'])} {lv['unit']}".strip() if lv else "0"
        text = say("stock_left", c.lang, item=item, qty=qty)
        return Out("stock", speak_text=text, card={"title": item, "value": qty})
    low_at = float(reg.spec.get("low_stock") or 5)
    low = [k for k, v in levels.items() if v["qty"] <= low_at]
    lines = [{"label": k, "value": f"{fmt_num(v['qty'])} {v['unit']}".strip(), "tone": "owed" if v["qty"] <= low_at else "neutral"}
             for k, v in sorted(levels.items(), key=lambda x: x[1]["qty"])]
    text = say("low_stock", c.lang, items=", ".join(low)) if low else \
        " · ".join(f"{l['label']} {l['value']}" for l in lines[:5]) or say("nothing_logged", c.lang, period="")
    return Out("stock", speak_text=text, card={"title": c.title(reg), "lines": lines})


async def best_sellers(c: C) -> Out:
    """'Sabse zyada kya bikta hai': items by quantity sold in the last 30 days, from the stock ledger."""
    from app.services import inventory

    sold = sorted((i for i in await inventory.items(c) if i["sold_30d"] > 0), key=lambda i: -i["sold_30d"])[:5]
    if not sold:
        text = say("best_sellers_none", c.lang)
        return Out("best_sellers", speak_text=text, card={"title": text})
    lines = [{"label": i["name"], "value": f"{fmt_num(i['sold_30d'])} {i['unit']}".strip()} for i in sold]
    text = say("best_sellers", c.lang, list=", ".join(f"{l['label']} ({l['value']})" for l in lines[:3]))
    return Out("best_sellers", speak_text=text, card={"title": text, "lines": lines})


async def deliveries(c: C, today_only: bool = True, on: str = "") -> Out:
    """Orders due on a day (today, or `on`: an ISO date such as tomorrow), or all pending."""
    regs = c.kinds("order")
    if not regs:
        return Out("deliveries", speak_text=say("not_understood", c.lang))
    rows = await store.entries(c.db, c.biz.id, [r.id for r in regs])
    today = calc.now_ist().date()
    target = date.fromisoformat(on) if on else today
    # Due is saved as an ISO date; older entries kept only the day of the month ("18").
    wanted = {target.isoformat(), str(target.day)}
    pending = [e for e in rows if (e.values_json or {}).get("status", "pending") == "pending"]
    due = [e for e in pending if str((e.values_json or {}).get("due", "")) in wanted] if today_only else pending
    names = [f"{(c.person_by_id(e.person_id) or Person(name='?')).name} {(e.values_json or {}).get('item', '')}" for e in due]
    if not today_only:
        key = "pending_orders"
    elif target == today:
        key = "deliveries_today"
    elif target == today + timedelta(days=1):
        key = "deliveries_tomorrow"
    else:
        key = "deliveries_on"
    text = say(key, c.lang, count=len(due), list=", ".join(names[:6]), day=target.strftime("%d-%m"))
    return Out(key, speak_text=text, card={"title": text, "lines": [{"label": n, "value": ""} for n in names]})


# ── documents ─────────────────────────────────────────────────────────────────────────────
async def make_document(c: C, doc_type: str, person: Person | None, period: str, headers: list[str],
                        rows: list[list[str]], gross: float | None, paid: float, due: float, formula: str,
                        data: dict) -> dict:
    number = ""
    if doc_type in ("bill", "slip"):
        # Invoice numbers run per business: INV-0001, INV-0002…
        from sqlalchemy import func
        count = (await c.db.execute(select(func.count(Document.id)).where(
            Document.business_id == c.biz.id, Document.type.in_(("bill", "slip"))))).scalar() or 0
        number = f"INV-{count + 1:04d}"
        data = {**data, "number": number}
    doc = Document(business_id=c.biz.id, type=doc_type, person_id=person.id if person else None, period=period,
                   total=due, data_json=data)
    if doc_type in ("bill", "slip") and data.get("items"):
        # Finale bill agent: the same document can be previewed, edited by voice and shared.
        doc.kind = "order_slip" if doc_type == "slip" else "sale_bill"
        doc.status, doc.version = "final", 1
        doc.lines_json = [{"name": i.get("name", ""), "qty": float(i.get("qty") or 1), "unit": i.get("unit") or "",
                           "rate": float(i.get("price") or 0)} for i in data["items"] if i.get("name")]
        doc.paid, doc.discount, doc.advance, doc.due = float(paid or 0), 0.0, 0.0, due
        doc.booked_batch = data.get("booked_batch")
    # The business's bill design (Bills › Bill designs): the same look as the bill agent's bills, kept with
    # this document so a later design change never alters it. The default design renders exactly as before.
    from app.services import docflow

    snap = docflow.branding_snapshot(c.biz)
    doc.data_json = {**(doc.data_json or {}), "branding_snapshot": snap}
    c.db.add(doc)
    await c.db.flush()
    biz = {"name": c.biz.name, "city": c.biz.city, "state": c.biz.state, "phone": c.biz.phone, "upi_id": c.biz.upi_id}
    logo = await documents.logo_data_uri(snap["logo_path"]) if snap.get("logo_path") else ""
    html = documents.render_html(doc_type, pdf_lang(c.lang), c.rtl, biz, person.name if person else "", period,
                                 headers, rows, gross, paid, due, formula, number=number, logo=logo,
                                 **docflow.style_args(snap))
    doc.storage_path = await documents.store(doc.id, html)
    await c.db.commit()
    url = documents.public_url(doc.id)
    return {"id": doc.id, "type": doc_type, "url": url, "total": due, "person_id": doc.person_id,
            "format": "pdf" if doc.storage_path.endswith(".pdf") else "html", "headers": headers, "rows": rows,
            "gross": gross, "paid": paid, "formula": formula, "period": period, "number": number,
            "person_name": person.name if person else ""}


def doc_out(c: C, intent: str, doc: dict, person: Person | None, speak: str, lines: list[dict] | None = None,
            shown: float | None = None) -> Out:
    rlang = c.recipient_lang(person)
    msg = say("reply_bill", rlang, greeting=_greeting(c, rlang), name=(person.name.split()[0] if person else ""),
              amount=fmt_money(doc["total"]), link=doc["url"])
    acts = [action(c, "download", url=doc["url"])] + send_actions(c, person, msg, doc["url"])
    # Preview · Print · Share on every document card (bubble and app).
    acts = [{"id": "preview", "label": word({"hi": "देखें", "mr": "पहा", "en": "Preview"}, c.lang), "document_id": doc["id"]},
            {"id": "print", "label": word({"hi": "प्रिंट", "mr": "प्रिंट", "en": "Print"}, c.lang), "document_id": doc["id"]},
            *[{**a, "document_id": doc["id"]} for a in acts]]
    c.session["doc"] = doc["id"]
    card = {"title": speak, "value": fmt_money(doc["total"] if shown is None else shown),
            "working": doc.get("formula", ""), "tone": "owed" if doc["total"] > 0 else "received",
            "document_id": doc["id"]}
    if doc.get("number"):
        card["caption"] = doc["number"] + ("" if doc["total"] > 0 else f" · {word(PAID_LABEL, c.lang)}")
    if lines:
        card["lines"] = lines
    return Out(intent, output_mode="card", speak_text=speak, card=card, actions=acts, document=doc, chime=True)


STOCK_SHORT = {"hi": "स्टॉक में सिर्फ़ {qty} {item}", "mr": "स्टॉकमध्ये फक्त {qty} {item}",
               "en": "Only {qty} {item} in stock"}
STOCK_LEFT = {"hi": "{qty} बचा", "mr": "{qty} शिल्लक", "en": "{qty} left"}
PAID_LABEL = {"hi": "भुगतान हो गया", "mr": "पैसे मिळाले", "en": "Paid"}


def _item_price(c: C, name: str) -> float | None:
    for reg in c.kinds("quantity"):
        prices = (reg.settings or {}).get("prices") or {}
        for k, v in prices.items():
            if store.name_score(k, name) >= 0.85:
                return float(v)
    return None


def price_items(c: C, items: list[dict], stock: list[dict]) -> str | None:
    """Fill each item's price from what the owner said, else the stock price. Returns the
    first item that still has no price (it is asked, never guessed)."""
    for it in items:
        m = inventory.match(stock, it.get("name", ""))
        if m and not it.get("unit"):
            it["unit"] = m["unit"]
        if it.get("price") is None:
            price = _item_price(c, it["name"])
            if price is None and m and m["price"]:
                price = m["price"]
            if price is None:
                return it["name"]
            it["price"] = float(price)
    return None


def stock_notes(c: C, lines: list[dict], stock: list[dict], after_sale: bool = False) -> list[dict]:
    """Short lines for the bill card: an item the stock cannot cover, or what is left after the sale."""
    notes = []
    for line in lines:
        m = inventory.match(stock, line.get("name", ""))
        if not m:
            continue
        if after_sale:
            notes.append({"label": m["name"], "value": word(STOCK_LEFT, c.lang).format(
                qty=f"{fmt_num(m['qty'])} {m['unit']}".strip()), "tone": "owed" if m["status"] != "ok" else "neutral"})
        elif float(line.get("qty") or 0) > m["qty"]:
            notes.append({"label": word(STOCK_SHORT, c.lang).format(
                qty=f"{fmt_num(max(m['qty'], 0))} {m['unit']}".strip(), item=m["name"]), "value": "", "tone": "owed"})
    return notes


async def make_bill(c: C, person_name: str | None, is_context: bool, items: list[dict], paid: float,
                    stage: dict | None = None) -> Out:
    """Spoken items → priced invoice. Prices come from what the owner said or the stock; a
    missing price is asked once and remembered. A walk-in sale (no customer) is paid at the
    counter: the sale is recorded and the goods leave the stock at once."""
    stage = stage or {}
    pending = {"type": "bill", "items": items, "paid": paid, "person": person_name, "is_context": is_context, **stage}
    person = None
    if person_name or is_context:
        person, ask = await resolve_person(c, person_name, is_context, pending)
        if ask:
            return ask
        if person is None and person_name:
            person = await store.get_or_create_person(c.db, c.biz, person_name, c.people)
    stock = await inventory.items(c)
    missing = price_items(c, items, stock)
    if missing:
        c.session["pending"] = {**pending, "slot": "price", "item": missing}
        q = say("ask_rate", c.lang, item=missing)
        return followup(c, "ask_price", q, [])
    res = calc.bill(items, paid)
    lines = [l for l in res.lines if "name" in l]
    gross = res.lines[-1]["gross"]
    orders = c.kinds("order")
    ledger = (c.reg("payments") or c.reg("udhaar") or next(iter(c.kinds("ledger")), None))
    if not stage.get("settled"):
        if orders:
            # Tailor: the order slip itself records the order and any advance.
            items_to_save = [{"register_id": orders[0].id, "person": person.name if person else None,
                              "amount": l["amount"], "delta": l["amount"],
                              "values": {"item": l["name"], "qty": l["qty"], "price": l["price"], "status": "pending"}}
                             for l in lines]
            if paid and ledger:
                items_to_save.append({"register_id": ledger.id, "person": person.name if person else None,
                                      "amount": paid, "delta": -paid, "values": {"flow": "in", "note": "advance"}})
            await save_entries(c, items_to_save)
        elif ledger and person:
            # A named customer's bill is booked at once, never "udhaar ya paise mile?" (owner decision
            # 2026-12-12): paid in full only when the owner said so ("pay": "full"), else it stays
            # pending on the customer's account, less any part payment that was said.
            c.session["pending"] = None
            full = stage.get("pay") == "full" or (paid and paid >= gross)
            return await settle_bill(c, {"items": lines, "total": gross, "person": person.name,
                                         "paid_now": 0.0 if full else paid,
                                         "payment": stage.get("payment") or ""}, on_credit=not full)
        else:
            # Walk-in customer: paid at the counter.
            return await settle_bill(c, {"items": lines, "total": gross, "person": None, "walk_in": True},
                                     on_credit=False)
    headers, rows = documents.bill_table(lines, pdf_lang(c.lang))
    doc = await make_document(c, "slip" if orders else "bill", person, "", headers, rows, gross, paid, res.value,
                              f"{res.working} = {fmt_num(gross)}", {"items": lines, "gross": gross, "paid": paid,
                                                                   "on_credit": res.value > 0,
                                                                   "booked_batch": stage.get("booked_batch"),
                                                                   "payment": stage.get("payment", "")})
    c.session["pending"] = None
    notes = stock_notes(c, lines, stock, after_sale=bool(stage.get("settled")))
    speak = say("bill_ready", c.lang, amount=fmt_money(gross))
    if stage.get("payment") == "credit" and person and res.value > 0:
        speak = say("bill_on_credit", c.lang, name=person.name, amount=fmt_money(gross), due=fmt_money(res.value))
    return doc_out(c, "bill", doc, person, speak, notes, shown=gross if res.value <= 0 else None)


async def settle_bill(c: C, pending: dict, on_credit: bool) -> Out:
    """Book a priced bill: on credit (customer ledger) or paid (sales), and take the sold
    goods out of stock, all in one batch so Undo removes the whole bill."""
    lines, total = pending["items"], float(pending["total"])
    paid_now = float(pending.get("paid_now") or 0)
    # How a paid bill was paid (the New bill screen's Cash / UPI): Accounts splits money in by it.
    method = "upi" if pending.get("payment") == "upi" else "cash"
    pname = pending.get("person")
    if not pname and not pending.get("walk_in"):
        found = store.match_people(c.ctx.chat_title or "", c.people)
        pname = found[0].name if found else None
    elif pname:
        found = store.match_people(pname, c.people)
        pname = found[0].name if found else pname
    ledger = c.reg("udhaar") or next(iter(c.kinds("ledger")), None)
    sales = c.reg("sales") or next((r for r in c.kinds("money") if r.key != "expenses"), None)
    batch: list[dict] = []
    if on_credit and ledger and pname:
        batch.append({"register_id": ledger.id, "person": pname, "amount": total, "delta": total,
                      "values": {"flow": "credit", "note": "bill"}})
        if paid_now:
            batch.append({"register_id": ledger.id, "person": pname, "amount": paid_now, "delta": -paid_now,
                          "values": {"flow": "in", "note": "bill"}})
    elif sales:
        batch.append({"register_id": sales.id, "person": None, "amount": total, "delta": 0,
                      "values": {"note": f"bill {pname or ''}".strip(), "payment": method}})
    stock = await inventory.items(c)
    for line in lines:  # sold goods leave the stock register they are kept in
        m = inventory.match(stock, line["name"])
        if m:
            batch.append({"register_id": m["register_id"], "amount": 0, "delta": 0,
                          "values": {"item": m["name"], "qty": -float(line["qty"]), "unit": m["unit"] or line.get("unit", ""),
                                     "sale": True}})
    booked = None
    saved_ids: list[str] = []
    if batch:
        saved = await save_entries(c, batch)
        saved_ids = [e["id"] for e in saved.entries]
        if saved.entries:
            first = await c.db.get(Entry, saved.entries[0]["id"])
            booked = (first.values_json or {}).get("batch") if first else None
    out = await make_bill(c, pname, False, lines, paid_now if on_credit else total,
                          {"settled": True, "booked_batch": booked, "payment": "credit" if on_credit else method})
    number = str((out.document or {}).get("number") or "")
    if number and saved_ids:
        # The notebook rows this bill wrote (sale / udhaar / stock out) carry its number, so each row
        # in Sales, the khata and Stock can be traced back to the bill.
        for e in (await c.db.execute(select(Entry).where(Entry.business_id == c.biz.id,
                                                          Entry.id.in_(saved_ids)))).scalars():
            v = dict(e.values_json or {})
            v["bill_no"] = number
            if str(v.get("note") or "").startswith("bill"):
                v["note"] = f"bill {number} {pname or ''}".strip()
            e.values_json = v
        await c.db.flush()
    from app.services import finale_voice
    note = await finale_voice.negative_stock_note(c, [b for b in batch if (b.get("values") or {}).get("sale")])
    if note and out.card is not None:
        out.card["lines"] = [*(out.card.get("lines") or []), note]
        out.actions.append({"id": "open_route", "route": "/scan",
                            "label": word({"hi": "बिल स्कैन करें", "mr": "बिल स्कॅन करा", "en": "Scan a bill"}, c.lang)})
    return out


async def create_invoice(c: C, person_name: str | None, items: list[dict], on_credit: bool,
                         paid: float = 0.0, payment: str = "cash") -> Out:
    """The app's invoice screen (spoken or typed cart): price, book and print in one step."""
    clean = []
    for it in items:
        name = str(it.get("name") or "").strip()
        qty = float(it.get("qty") or 0)
        if not name or qty <= 0:
            continue
        price = it.get("price")
        clean.append({"name": name, "qty": qty, "unit": str(it.get("unit") or ""),
                      "price": float(price) if price not in (None, "") else None})
    if not clean:
        raise sheets.SheetError("Add at least one item")
    if on_credit and not (person_name or "").strip():
        raise sheets.SheetError("Customer name is needed for a credit bill")
    stock = await inventory.items(c)
    missing = price_items(c, clean, stock)
    if missing:
        raise sheets.SheetError(f"Price missing for {missing}")
    res = calc.bill(clean, 0)
    lines = [l for l in res.lines if "name" in l]
    person = (person_name or "").strip() or None
    if person:
        person = (await store.get_or_create_person(c.db, c.biz, person, c.people)).name  # adds to c.people
    return await settle_bill(c, {"items": lines, "total": res.lines[-1]["gross"], "person": person,
                                 "walk_in": not person, "paid_now": min(paid, res.lines[-1]["gross"]),
                                 "payment": payment}, on_credit)


async def statement(c: C, person_name: str | None, is_context: bool, period: str, month: int | None) -> Out:
    pending = {"type": "statement", "period": period, "month": month}
    person, ask = await resolve_person(c, person_name, is_context, pending)
    if ask:
        return ask
    if person is None:
        text = say("unknown_person", c.lang, name=person_name or "")
        return Out("statement", speak_text=text, card={"title": text})
    start, end = _range(period or "month", month)
    rows = await store.entries(c.db, c.biz.id, person_id=person.id, start=start, end=end)
    dicts = [store.as_dict(e) for e in rows]
    plabel = start.strftime("%b %Y") if (period == "month" or month) else period_label(period or "all", c.lang)
    colls = [d for d, e in zip(dicts, rows) if (c.reg_by_id(e.register_id) or RegSpec("", "", "", {})).kind == "collection"]
    lang = pdf_lang(c.lang)
    if colls:
        ledger_rows = [d for d, e in zip(dicts, rows) if (c.reg_by_id(e.register_id) or RegSpec("", "", "", {})).kind == "ledger"]
        pays = [d for d in ledger_rows if not d["values"].get("deduction")]
        feed = [d for d in ledger_rows if d["values"].get("deduction")]
        res = calc.milk_statement(colls, pays, feed)
        days = [l for l in res.lines if "date" in l]
        summ = res.lines[-1]
        headers = _heads(lang, "date", "litres", "fat", "amount")
        table = [[d["date"], fmt_num(d["litres"]), fmt_num(d["fat"]) if d["fat"] else "-", fmt_money(d["amount"])]
                 for d in days]
        due = res.value
        doc = await make_document(c, "statement", person, plabel, headers, table, summ["gross"], summ["paid"], due,
                                  f"{res.working} = {fmt_num(due)} · {fmt_num(summ['litres'])} L", {"days": days})
        return doc_out(c, "statement", doc, person, say("statement_ready", c.lang, name=person.name, amount=fmt_money(due)))
    # Ledger statement with running balance.
    headers = _heads(lang, "date", "details", "amount", "balance")
    running = 0.0
    if period not in ("", "all"):
        before = await store.entries(c.db, c.biz.id, person_id=person.id, end=start)
        running = calc.balance([store.as_dict(e) for e in before]).value
    opening = running
    table = []
    for d, e in sorted(zip(dicts, rows), key=lambda x: x[0]["occurred_at"]):
        if not d["delta"]:
            continue
        running += d["delta"]
        reg = c.reg_by_id(e.register_id)
        v = e.values_json or {}
        note = v.get("note") or (c.title(reg) if reg else "")
        if v.get("delivery") and v.get("litres"):  # a dairy buyer's milk: "2 L × ₹60"
            note = f"{fmt_num(float(v['litres']))} L × {fmt_money(float(v.get('rate') or 0))}"
        elif v.get("deduction") == "feed":
            note = f"{v.get('item') or 'feed'}"
        table.append([d["occurred_at"].astimezone(IST).strftime("%d %b"), note,
                      ("+" if d["delta"] > 0 else "−") + fmt_money(abs(d["delta"])), fmt_money(running)])
    formula = f"{fmt_num(opening)} → {fmt_num(running)}" if opening else ""
    doc = await make_document(c, "statement", person, plabel, headers, table, None, 0.0, round(running, 2), formula, {})
    return doc_out(c, "statement", doc, person, say("statement_ready", c.lang, name=person.name,
                                                     amount=fmt_money(round(running, 2))))


async def labour_bill(c: C, person_name: str | None, is_context: bool, period: str, month: int | None,
                      stage: dict | None = None) -> Out:
    """Asks whom (or everyone), then the rate type and rate once (saved to the register)."""
    stage = stage or {}
    reg = next(iter(c.kinds("attendance")), None)
    if reg is None:
        return Out("labour_bill", speak_text=say("not_understood", c.lang))
    pending = {"type": "labour_bill", "period": period or "month", "month": month, **stage}
    everyone = stage.get("everyone", False)
    person = None
    if not everyone:
        if not person_name and not is_context:
            return await ask_person(c, pending, reg, with_all=True)
        person, ask = await resolve_person(c, person_name, is_context, pending, reg)
        if ask:
            return ask
    settings = c.reg_models[reg.id].settings_json or {}
    rate = stage.get("rate") or settings.get("wage")
    rate_type = stage.get("rate_type") or settings.get("wage_type")
    if not rate_type or not rate:
        c.session["pending"] = {**pending, "person": person.name if person else None, "slot": "rate",
                                "everyone": everyone}
        if not rate_type:
            q = say("ask_rate_type", c.lang)
            return followup(c, "ask_rate", q, [word({"hi": "दिन का", "mr": "दिवसाचा", "en": "Daily"}, c.lang),
                                                word({"hi": "घंटे का", "mr": "तासाचा", "en": "Hourly"}, c.lang)])
        q = say("ask_rate", c.lang, item=c.title(reg))
        return followup(c, "ask_rate", q, [])
    m = c.reg_models[reg.id]
    m.settings_json = {**settings, "wage": rate, "wage_type": rate_type}
    start, end = _range(period or "month", month)
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], person_id=person.id if person else None,
                                                          start=start, end=end)]
    res = calc.labour_wage(rows, float(rate), rate_type, float(settings.get("hours_per_day") or 8),
                           half_label=word(HALF_DAYS, c.lang))
    await c.db.commit()
    value, working, adv = res.value, res.working, 0.0
    if person is not None:  # his outstanding advance comes off the wages (never below 0; the rest stays)
        from app.services import docflow

        adv = min(await docflow.outstanding(c, person.id), res.value)
        if adv:
            value = round(res.value - adv, 2)
            working = f"{res.working} − {fmt_money(adv)} {word(ADVANCE_WORD, c.lang)}"
    who = person.name if person else word(ALL_WORD, c.lang)
    c.session["pending"] = {"type": "labour_pdf", "slot": "pdf", "person": person.name if person else None,
                            "everyone": person is None, "period": period or "month", "month": month,
                            "value": value, "working": working, "detail": res.lines[0], "advance": adv}
    q = say("make_pdf_q", c.lang, working=working, amount=fmt_money(value))
    return followup(c, "labour_calc", q, [word(ACTION_LABELS["confirm"], c.lang), word(ACTION_LABELS["cancel"], c.lang)],
                    card={"title": who, "value": fmt_money(value), "working": working, "tone": "owed"})


async def labour_pdf(c: C, p: dict) -> Out:
    person = store.match_people(p["person"], c.people)[0] if p.get("person") else None
    start, _ = _range(p.get("period") or "month", p.get("month"))
    d = p["detail"]
    lang = pdf_lang(c.lang)
    headers = _heads(lang, "details", "days", "rate", "amount")
    rows = [[word(PDF_HEAD["full_days"], lang), fmt_num(d["full_days"]),
             fmt_money(d["day_rate"]), fmt_money(d["full_days"] * d["day_rate"])]]
    if d["half_days"]:
        rows.append([word(PDF_HEAD["half_days"], lang), fmt_num(d["half_days"]), fmt_money(d["day_rate"] / 2),
                     fmt_money(d["half_days"] * d["day_rate"] / 2)])
    adv = float(p.get("advance") or 0)
    if adv:
        rows.append([word(ADVANCE_WORD, lang), "", "", "− " + fmt_money(adv)])
    doc = await make_document(c, "labour_bill", person, start.strftime("%b %Y"), headers, rows,
                              round(p["value"] + adv, 2), 0.0, p["value"], f"{p['working']} = {fmt_money(p['value'])}",
                              {"detail": d, "advance": adv})
    if adv and person is not None:
        from app.services import docflow

        docflow.settle_advances(c, [(person.id, adv)], "")
        await c.db.commit()
    c.session["pending"] = None
    return doc_out(c, "labour_bill", doc, person, say("bill_ready", c.lang, amount=fmt_money(p["value"])))


async def salary(c: C, person_name: str | None, period: str, month: int | None) -> Out:
    reg = next((r for r in c.kinds("attendance") if (c.reg_models[r.id].settings_json or {}).get("salary")), None)
    if reg is None:
        return await labour_bill(c, person_name, False, period, month)
    sal = float(c.reg_models[reg.id].settings_json.get("salary") or 0)
    start, end = _range(period or "month", month)
    rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], start=start, end=end)]
    res = calc.maid_salary(rows, sal)
    name = person_name or c.title(reg)
    text = say("salary", c.lang, name=name, working=res.working, amount=fmt_money(res.value))
    return Out("salary", speak_text=text, card={"title": name, "value": fmt_money(res.value), "working": res.working})


# ── profile ───────────────────────────────────────────────────────────────────────────────
async def update_profile(c: C, add: bool, name: str) -> Out:
    """Add or remove a register by voice. Removing never deletes data (gap G3): the owner
    confirms, the register is archived and its entries hidden; adding the same name again
    brings the register and its entries back."""
    name = name.strip()
    if not name:
        return Out("update_profile", speak_text=say("not_understood", c.lang))
    key = re.sub(r"[^a-z0-9]+", "_", store.romanize(name.lower())).strip("_") or "register"
    if add:
        all_regs = await store.registers(c.db, c.biz, include_archived=True)
        archived = next((r for r in all_regs if store.is_archived(r) and _reg_matches(r, name, key)), None)
        if archived is not None:
            return await restore_register(c, archived)
        live = next((r for r in all_regs if not store.is_archived(r) and _reg_matches(r, name, key)), None)
        if live is not None:
            text = say("profile_exists", c.lang, name=title_in((live.fields_json or {}).get("title") or live.title, c.lang))
            return Out("update_profile", speak_text=text, card={"title": text})
        if any(r.key == key for r in all_regs):
            key = f"{key}_{len(all_regs) + 1}"
        spec = money_register(key, {"en": name.title(), "hi": name, "mr": name}, [name.lower()], "edit_note")
        reg = Register(business_id=c.biz.id, key=key, kind="money", title=name, fields_json=spec, settings_json={},
                       position=len(all_regs))
        c.db.add(reg)
        prof = dict(c.biz.profile_json or {})
        prof["registers"] = list(prof.get("registers", [])) + [spec]
        c.biz.profile_json = prof
        await c.db.commit()
        await _sync_sheets(c)
        text = say("profile_added", c.lang, name=name)
        return Out("update_profile", speak_text=text, card={"title": text, "tone": "received"}, chime=True)
    target = None
    for r in c.regs:
        names = [r.key, c.title(r), *(r.spec.get("title") or {}).values()] if isinstance(r.spec.get("title"), dict) else [r.key]
        if any(store.name_score(name, n) >= 0.8 for n in names):
            target = r
            break
    if target is None:
        return Out("update_profile", speak_text=say("not_understood", c.lang))
    count = len(await store.entries(c.db, c.biz.id, [target.id]))
    if count == 0:
        return await archive_register(c, {"register_id": target.id})
    c.session["pending"] = {"type": "remove_register", "slot": "confirm", "register_id": target.id}
    q = say("profile_remove_q", c.lang, name=c.title(target), count=count)
    return Out("update_profile", output_mode="card", speak_text=q, card={"title": q, "tone": "alert"},
               followup={"question": q, "options": [word(ACTION_LABELS["confirm"], c.lang),
                                                    word(ACTION_LABELS["cancel"], c.lang)], "slot": "confirm"},
               actions=[action(c, "confirm"), action(c, "cancel")], reopen_mic=6)


def _reg_matches(reg: Register, name: str, key: str) -> bool:
    title = (reg.fields_json or {}).get("title")
    names = [reg.key, reg.title, *(title.values() if isinstance(title, dict) else [])]
    return reg.key == key or any(store.name_score(name, str(n)) >= 0.9 for n in names if n)


async def _sync_sheets(c: C) -> None:
    await sheets.configure(c.db, c.biz)


async def archive_register(c: C, p: dict) -> Out:
    """Confirmed removal: hide the register and its live entries under one archive stamp."""
    c.session["pending"] = None
    model = c.reg_models.get(p.get("register_id") or "")
    if model is None or model.business_id != c.biz.id:
        return Out("update_profile", speak_text=say("not_understood", c.lang), ok=False)
    stamp = store.now().replace(microsecond=0)
    for e in await store.entries(c.db, c.biz.id, [model.id]):
        e.deleted_at = stamp
    model.settings_json = {**(model.settings_json or {}), "archived_at": stamp.isoformat()}
    await c.db.execute(delete(Sheet).where(Sheet.business_id == c.biz.id, Sheet.register_id == model.id))
    prof = dict(c.biz.profile_json or {})
    prof["registers"] = [r for r in prof.get("registers", []) if r.get("key") != model.key]
    c.biz.profile_json = prof
    await c.db.commit()
    text = say("profile_removed", c.lang, name=title_in((model.fields_json or {}).get("title") or model.title, c.lang))
    return Out("update_profile", speak_text=text, card={"title": text, "tone": "alert"})


async def restore_register(c: C, model: Register) -> Out:
    """Bring an archived register back with exactly the entries its archive hid."""
    stamp = datetime.fromisoformat((model.settings_json or {})["archived_at"])
    q = select(Entry).where(Entry.business_id == c.biz.id, Entry.register_id == model.id,
                            Entry.deleted_at >= stamp, Entry.deleted_at < stamp + timedelta(seconds=1))
    restored = list((await c.db.execute(q)).scalars())
    for e in restored:
        e.deleted_at = None
    model.settings_json = {k: v for k, v in (model.settings_json or {}).items() if k != "archived_at"}
    prof = dict(c.biz.profile_json or {})
    prof["registers"] = [*[r for r in prof.get("registers", []) if r.get("key") != model.key], model.fields_json or {}]
    c.biz.profile_json = prof
    await c.db.commit()
    await _sync_sheets(c)
    text = say("profile_restored", c.lang, name=title_in((model.fields_json or {}).get("title") or model.title, c.lang),
               count=len(restored))
    return Out("update_profile", speak_text=text, card={"title": text, "tone": "received"}, chime=True)


def week_start() -> datetime:
    now = calc.now_ist()
    return (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
