"""One voice turn, end to end (PRD "Voice pipeline and orchestration").

1. A pending confirmation or follow-up from the previous turn is resolved first
   ("haan" saves, "Ramesh" answers "किसका?").
2. The BRAIN (brain.py) plans the turn: one Gemini call that sees what was said, the screen,
   the conversation (including SpeakBook's own answers) and the business, and returns a JSON
   plan {tool, args, reply_language}. Our code runs the tool and computes every number.
3. Offline / no AI key: the rules engine (< 50 ms, no network) handles entries, balances,
   totals, bills and undo.
4. Output: typed into the focused box, or spoken + card, in the language the owner asked for.
"""

import logging
import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Conversation, Skill
from app.services import (ai, assistant, brain, calc, finale_voice, gemini, inventory, profiles, prompts, react,
                          rules, skills_engine, store, tools, turnctx)
from app.services.lang import is_no, is_yes
from app.services.messages import ALL_WORD, NEW_WORD, base_lang, say, word
from app.services.numbers import fmt_money, fmt_num, numbers_in
from app.services.personas import title_in
from app.services.rules import Intent, has_phrase
from app.services.turnctx import C, Out

log = logging.getLogger("speakbook")

EXPLAIN_PHRASES = ["samjhao", "samjha do", "samjhaao", "explain", "matlab kya", "kya likha", "kya bol raha",
                   "kya keh raha", "समझाओ", "समझा दो", "मतलब", "समजाव", "समजावून", "अर्थ सांग", "what does this"]
TRANSLATE_EN = ["english mein", "english me", "angrezi mein", "in english", "translate", "अंग्रेज़ी में",
                "अंग्रेजी में", "इंग्रजीत", "इंग्रजी मध्ये"]
# "is this in stock?" about a message on screen: the ReAct order check (rules version without AI).
ORDER_CHECK = ["stock", "available", "hai kya", "he kya", "hai ki nahi", "check karo", "check kar", "confirm karo",
               "maal hai", "स्टॉक", "उपलब्ध", "है क्या", "है कि नहीं", "माल है", "आहे का", "शिल्लक आहे"]
TRANSLATE_MINE = ["hindi mein batao", "marathi mein", "meri bhasha", "हिंदी में बताओ", "मराठीत सांग"]
DAY_WORDS = ["din", "day", "daily", "दिन", "दिवस", "रोज"]
HOUR_WORDS = ["ghanta", "ghante", "hour", "hourly", "घंटे", "घंटा", "तास"]
CREDIT_ANSWERS = ["udhaar", "udhar", "credit", "baaki", "उधार", "उधारी", "बाकी", "khate"]
DOC_TURNS = {"document", "bill", "statement", "labour_bill", "ask_price", "ask_bill_paid", "quote_to_bill", "say_again",
             "not_understood", "ask_person", "ask_items", "confirm_activity"}
_STOCK_LABEL = re.compile(r"\s*\([^()]*\)\s*$")  # "tel (2 pc, ₹100 each)" -> "tel"
PAID_ANSWERS = ["paise mile", "mile", "mila", "paid", "cash", "nakad", "jama", "मिले", "मिळाले", "नकद", "रोख", "जमा"]


async def handle_turn(db: AsyncSession, biz: Business, user_id: str, req: dict) -> dict:
    ctx = req.get("context") or {}
    session_id, session = await turnctx.open_session(db, biz.id, req.get("session_id") or "")
    c = await turnctx.load(db, biz, user_id, ctx, session,
                           source="bubble" if ctx.get("surface") == "bubble" else "voice")
    text = (req.get("transcript") or "").strip()
    c.extra["stt_confidence"] = req.get("confidence")  # the phone's recogniser: read back when unsure
    try:
        if req.get("action"):
            out = await handle_action(c, req["action"], req.get("value") or "", text)
        else:
            out = await handle_text(c, text)
    except gemini.AiKeyNotSet:
        out = Out("ai_off", speak_text=say("ai_off", c.lang), ok=False)
    out = await finalize(c, out)
    if not out.document and out.intent not in DOC_TURNS and not (session.get("pending") or {}).get("doc_id"):
        session["doc"] = None  # an unrelated turn ends voice editing of the last bill
    answer = out.type_text or out.speak_text
    if answer and out.intent not in ("say_again", "offline", "ai_off", "ai_busy", "not_understood", "cancelled"):
        session["last_answer"] = answer
    session["history"] = (session["history"] + [{"said": text or req.get("action"), "intent": out.intent,
                                                 "reply": out.speak_text or out.type_text}])[-5:]
    await turnctx.save_session(db, biz.id, session_id, session)
    # Screen text is used for this turn only: the log keeps the app type, never box/clipboard text.
    db.add(Conversation(business_id=biz.id, session_id=session_id,
                        turn_json={"said": text, "intent": out.intent, "reply": out.speak_text, "mode": out.output_mode},
                        context_json={"app_type": c.ctx.app_type, "surface": c.ctx.surface}))
    await db.commit()
    return out.to_json(session_id, c.lang)


def speakable(text: str) -> str:
    """What the voice reads: plain sentences only. The card keeps the working; the voice drops
    bracketed sums like "(500 + 300)", markdown and symbols nobody says out loud."""
    t = re.sub(r"\(([\d\s.,+\-−×x*/=₹]+)\)", "", text)
    t = re.sub(r"[*_#`~>|]+", " ", t)
    t = re.sub(r"https?://\S+", "", t)
    return re.sub(r"\s{2,}", " ", t).strip().replace(" .", ".").replace(" ।", "।")


async def speak_in(c: C, out: Out, lang: str) -> Out:
    """Answer in the language the owner asked for (or spoke in). Typed text is never touched."""
    if not lang or lang == c.lang or out.speak_lang:
        return out
    if out.speak_text:
        out.speak_text = await ai.localize(out.speak_text, lang, force=True)
    if out.followup and out.followup.get("question"):
        out.followup["question"] = await ai.localize(out.followup["question"], lang, force=True)
    if out.card and out.card.get("title") and out.output_mode != "type":
        out.card["title"] = await ai.localize(out.card["title"], lang, force=True)
    out.speak_lang = lang
    return out


async def finalize(c: C, out: Out) -> Out:
    """Spoken lines for owner languages without built-in templates are translated (cached)."""
    if base_lang(c.lang) != c.lang and not out.speak_lang:
        if out.speak_text and out.intent not in ("explain", "translate", "answer", "read", "summarize"):
            out.speak_text = await ai.localize(out.speak_text, c.lang)
        if out.followup and out.followup.get("question"):
            out.followup["question"] = await ai.localize(out.followup["question"], c.lang)
        if out.card and out.card.get("title") and out.output_mode != "type":
            out.card["title"] = await ai.localize(out.card["title"], c.lang)
    if out.output_mode == "type" and not c.ctx.can_type:
        out.output_mode = "card"
    if out.speak_text:
        out.speak_text = speakable(out.speak_text)
    return out


# ── actions (taps on the card / bubble chips) ─────────────────────────────────────────────
async def handle_action(c: C, act: str, value: str, spoken: str) -> Out:
    pending = c.session.get("pending")
    if act == "confirm":
        return await resolve_pending(c, pending, "yes") if pending else Out("noop")
    if act == "cancel":
        c.session["pending"] = None
        return Out("cancelled", speak_text=say("cancelled", c.lang), card={"title": say("cancelled", c.lang)})
    if act == "undo":
        return await tools.undo_last(c)
    if act == "option":
        return await resolve_pending(c, pending, value) if pending else await handle_text(c, value)
    if act == "skill":
        skill = await c.db.get(Skill, value)
        if skill is None or skill.business_id != c.biz.id:
            return Out("skill", speak_text=say("not_understood", c.lang), ok=False)
        return await skills_engine.run_skill(c, skill, spoken)
    if act == "query":
        return await handle_text(c, value)
    if act in ("doc_final", "print", "share") and value:
        from app.services import docflow
        doc = await docflow.finalize(c, await docflow.get(c, value), act)
        return docflow.doc_card(c, doc, docflow.ready_text(c, doc))
    return Out("noop")


# ── text ──────────────────────────────────────────────────────────────────────────────────
async def handle_text(c: C, text: str) -> Out:
    if not text:
        return Out("say_again", speak_text=say("say_again", c.lang), reopen_mic=6)
    c.extra["said"] = text
    pending = c.session.get("pending")
    if pending:
        out = await resolve_pending(c, pending, text)
        if out is not None:
            return out
        c.extra["prev_pending"] = pending  # a re-said bill keeps the prices already given
        c.session["pending"] = None  # not an answer: treat as a fresh command

    norm = text.lower()

    # A voice edit of the bill that is open ("tel 2 litre karo"), finalising it, or the screen
    # image the bubble just captured: follow-ups of this conversation, like pending answers.
    fx = await finale_voice.before_plan(c, text)
    if fx is not None:
        return fx

    # The AI understands every request — conversation, questions, actions, screen text. No
    # keyword shortcuts in front of it: it first decides what KIND of message this is, then the
    # tool(s); assistant.run_plan keeps a conversation from ever triggering a business action
    # and runs multi-part requests step by step.
    try:
        p = await brain.plan(c, text, await _skills_brief(c))
        out = await assistant.run_plan(c, p, text, dispatch)
        return await speak_in(c, out, p.reply_language)
    except gemini.AiKeyNotSet:
        pass  # no AI configured at all (local dev / tests): the rules engine below runs instead
    except gemini.GeminiError as e:
        # AI configured but unreachable: never guess from keywords ("No account found for Hey").
        log.warning("brain unavailable after model fallback: %s", e)
        msg = say("ai_busy", c.lang)
        return Out("ai_busy", speak_text=msg, card={"title": msg, "tone": "alert"}, reopen_mic=6, ok=False)

    # Without AI, conversation is recognised first: "Hey, good morning!" over the home screen is
    # a greeting, not a request about the screen.
    if rules.asks_for_help(text):
        return assistant.capabilities(c, assistant.spoken_lang(c, text))
    if rules.is_pure_small_talk(text):
        return assistant.chat_reply(c, text)
    if assistant.wants_todo(text) and not finale_voice.recurring_reminder(text):
        return await assistant.add_task(c, assistant.todo_title(text), text)

    # Finale requests without AI: bill agent, stock correction, galla, schemes, reminders...
    fx = await finale_voice.rules(c, text)
    if fx is not None:
        return fx

    if (c.ctx.incoming or c.ctx.selected_text or c.ctx.box_text) and has_phrase(norm, ORDER_CHECK)             and c.kinds("quantity"):
        return await react.offline_order_check(c, c.lang, text)
    if has_phrase(norm, EXPLAIN_PHRASES):
        return await skills_engine.explain_text(c)
    if has_phrase(norm, TRANSLATE_EN):
        return await skills_engine.translate(c, "en")
    if has_phrase(norm, TRANSLATE_MINE):
        return await skills_engine.translate(c, "mine")
    # Greetings never become a lookup ("No account found for Hey").
    if rules.is_small_talk(text):
        return assistant.chat_reply(c, text)

    skill = await _skill_by_trigger(c, norm)
    if skill:
        return await skills_engine.run_skill(c, skill, "")

    if rules.negative_amount(text):  # "Ramesh -500 udhaar": never saved as +500
        msg = say("negative_amount", c.lang)
        return Out("invalid_value", speak_text=msg, card={"title": msg, "tone": "alert"}, reopen_mic=6, ok=False)

    known = [p.name for p in c.people] + [a for p in c.people for a in (p.aliases or [])]
    intents = rules.parse(text, c.regs, known, profiles.can(c.biz, "labour_attendance"))
    first = intents[0]

    if first.kind == "ask_register" and c.ctx.register_key:
        scoped = c.reg(c.ctx.register_key)
        if scoped and scoped.kind in ("money", "ledger"):
            return await _ask_register_answered(c, {"amount": first.amount, "person": first.person,
                                                    "is_context": first.person_is_context},
                                                scoped.key + (":credit" if scoped.kind == "ledger" else ""))

    in_chat_reply = c.ctx.can_type and first.kind in ("unknown", "ask_register", "empty")
    if in_chat_reply:
        return await skills_engine.write_reply(c, text)
    if first.kind in ("unknown", "empty") or first.confidence < 0.6:
        return await gemini_fallback(c, text)
    return await execute(c, intents)


async def _skill_by_trigger(c: C, norm: str) -> Skill | None:
    from sqlalchemy import select

    rows = (await c.db.execute(select(Skill).where(Skill.business_id == c.biz.id))).scalars()
    said = norm.strip(" .!?।")
    for s in rows:
        for trig in s.triggers or []:
            t = trig.lower().strip()
            # The utterance must essentially BE the trigger ("bill bhejo", "isko yaad dilao"):
            # "Is month ka bill banao" is a labour-bill request, not the Bill skill.
            if t and (said == t or (t in said and len(said.split()) <= len(t.split()) + 1 and not numbers_in(said))):
                return s
    return None


async def execute(c: C, intents: list[Intent]) -> Out:
    first = intents[0]
    k = first.kind
    if k == "entries":
        return await _entries(c, intents)
    if k == "ask_register":
        return await _ask_register(c, first)
    if k == "undo":
        return await tools.undo_last(c)
    if k == "correct":
        return await tools.correct_last(c, first.amount, first.value)
    if k == "balance":
        return await tools.get_balance(c, first.person, first.person_is_context)
    if k == "pending_list":
        return await tools.pending_list(c)
    if k == "payable_list":
        return await tools.pending_list(c, payable=True)
    if k == "totals" and first.register:
        return await tools.totals(c, first.register, first.period, first.month)
    if k == "attendance_total" and first.register:
        return await tools.attendance_total(c, first.register, first.person, first.period, first.month)
    if k == "absent_days" and first.register:
        return await tools.absent_days(c, first.register, first.person, first.period, first.month)
    if k == "day_summary":
        return await tools.day_summary(c, first.period or "today", first.month)
    if k == "stock" and first.register:
        return await tools.stock(c, first.register, first.person)
    if k == "best_sellers":
        return await tools.best_sellers(c)
    if k == "deliveries":  # "kal kitni delivery hai": tomorrow's list
        return await tools.deliveries(c, True, rules.future_day(c.extra.get("said") or ""))
    if k == "pending_orders":
        return await tools.deliveries(c, False)
    if k == "salary":
        return await tools.salary(c, first.person, first.period, first.month)
    if k == "bill":
        stage, _ = bill_payment(c.extra.get("said") or first.text or "")
        return await tools.make_bill(c, first.person, first.person_is_context, first.items, first.paid, stage or None)
    if k == "statement":
        return await tools.statement(c, first.person, first.person_is_context, first.period, first.month)
    if k == "labour_bill":
        return await tools.labour_bill(c, first.person, first.person_is_context, first.period, first.month)
    if k in ("add_register", "remove_register"):
        return await tools.update_profile(c, k == "add_register", first.text)
    return await gemini_fallback(c, first.text)


async def _entries(c: C, intents: list[Intent]) -> Out:
    items, missing = [], None
    for it in intents:
        for d in it.drafts:
            if d.problem:
                label = title_in(d.problem.get("label") or d.problem["field"], c.lang)
                text = say("invalid_value", c.lang, field=label, value=fmt_num(d.problem['value']))
                return Out("invalid_value", speak_text=text, card={"title": text, "tone": "alert"}, reopen_mic=6)
            person = d.person
            if it.person_is_context and not person:
                person = c.ctx.chat_title or None
                if person:
                    found = store.match_people(person, c.people)
                    person = found[0].name if found else person
            if not person and (d.needs_person or it.person_is_context):
                missing = missing if missing is not None else len(items)
            items.append(tools.serialize(d, person))
    said_text = c.extra.get("said") or intents[0].text or ""
    finale_voice.issue_material(c, said_text, items)
    finale_voice.mark_purchase(c, said_text, items)
    finale_voice.attach_due(c, said_text, items)
    await finale_voice.attach_site(c, said_text, items)
    if missing is not None:
        reg = c.reg_by_id(items[missing]["register_id"])
        return await tools.ask_person(c, {"type": "entries", "items": items, "missing": missing}, reg,
                                      with_new=True)
    return await tools.propose_entries(c, items)


async def _ask_register(c: C, it: Intent) -> Out:
    options = it.options
    labels = []
    for opt in options:
        key, _, flow = opt.partition(":")
        reg = c.reg(key)
        if flow:
            labels.append(word(tools.LEDGER_FLOW_LABELS[flow], c.lang))
        elif reg:
            labels.append(c.title(reg))
    c.session["pending"] = {"type": "ask_register", "slot": "register", "options": options, "labels": labels,
                            "amount": it.amount, "person": it.person, "is_context": it.person_is_context}
    from app.services.messages import join_options
    q = say("ask_register", c.lang, options=join_options(labels, c.lang))
    return tools.followup(c, "ask_register", q, labels)


async def _ask_register_answered(c: C, p: dict, option: str) -> Out:
    key, _, flow = option.partition(":")
    reg = c.reg(key)
    if reg is None:
        return Out("say_again", speak_text=say("say_again", c.lang))
    amount = float(p.get("amount") or 0)
    if reg.kind == "ledger":
        flow = flow or "credit"
        delta = amount if flow == "credit" else -amount
        person = p.get("person") or (c.ctx.chat_title if p.get("is_context") else None)
        item = {"register_id": reg.id, "person": person, "amount": amount, "delta": delta,
                "values": {"flow": "in" if flow == "paid" else flow}}
        if not person:
            return await tools.ask_person(c, {"type": "entries", "items": [item], "missing": 0}, reg, with_new=True)
        return await tools.propose_entries(c, [item])
    item = {"register_id": reg.id, "person": None, "amount": amount, "delta": 0.0, "values": {}}
    return await tools.propose_entries(c, [item])


# ── pending follow-ups ────────────────────────────────────────────────────────────────────
def match_option(text: str, options: list[str]) -> int:
    t = text.strip().lower().strip(" .?!।")
    for i, o in enumerate(options):
        if o.lower() == t:
            return i
    for i, o in enumerate(options):
        ol = o.lower()
        if ol and (ol in t or t in ol) and len(t) >= 2:
            return i
    best, idx = 0.0, -1
    for i, o in enumerate(options):
        for w in t.split():
            s = store.name_score(w, o.split()[0] if o.split() else o)
            if s > best:
                best, idx = s, i
    return idx if best >= 0.8 else -1


async def resolve_pending(c: C, p: dict | None, text: str) -> Out | None:
    """Returns an Out when `text` answers the pending question, None when it does not."""
    if not p:
        return None
    slot = p.get("slot")
    ptype = p.get("type")
    if str(ptype or "").startswith("fx_"):
        return await finale_voice.resolve(c, p, text)
    yes, no = is_yes(text), is_no(text)

    if slot in ("confirm", "pdf"):
        if no:
            c.session["pending"] = None
            return Out("cancelled", speak_text=say("cancelled", c.lang), card={"title": say("cancelled", c.lang)})
        if not yes:
            return None
        if ptype == "confirm_entries":
            return await tools.save_entries(c, p["entries"])
        if ptype == "labour_pdf":
            return await tools.labour_pdf(c, p)
        if ptype == "log_order":
            c.session["pending"] = None
            return await skills_engine.log_order(c, p)
        if ptype == "remove_register":
            return await tools.archive_register(c, p)
        if ptype == "react_order":
            return await react.save_order(c, p)
        return None

    if slot == "person":
        opts = p.get("options") or []
        idx = match_option(text, opts)
        choice = opts[idx] if idx >= 0 else ""
        everyone = choice == word(ALL_WORD, c.lang) or has_phrase(text.lower(), ["sabka", "sab ka", "sabhi", "everyone", "all", "सबका", "सगळ्यांचे"])
        is_new = choice == word(NEW_WORD, c.lang)
        # A free-spoken name answers "किसका?" only when it is short ("Ramesh", "Ramesh Patil");
        # a whole sentence ("hey, explain this in Hindi") is a new request, not a name.
        short = len(text.split()) <= 3 and not rules.is_small_talk(text)
        name = None if (everyone or is_new) else (choice or (_name_from(text, c) if short else None))
        if is_new:
            c.session["pending"] = {**p, "options": []}
            return tools.followup(c, "ask_person", {"hi": "नाम बताइए?", "mr": "नाव सांगा?", "en": "Name?"}.get(base_lang(c.lang), "Name?"), [])
        if not name and not everyone:
            return None
        c.session["pending"] = None
        if ptype == "entries":
            items = p["items"]
            for it in items:
                if not it.get("person"):
                    reg = c.reg_by_id(it["register_id"])
                    if reg and (reg.spec.get("person_required") or reg.kind in ("ledger", "measure", "collection", "order")):
                        it["person"] = name
            return await tools.propose_entries(c, items)
        if ptype == "balance":
            return await tools.get_balance(c, name, False)
        if ptype == "statement":
            return await tools.statement(c, name, False, p.get("period") or "month", p.get("month"))
        if ptype == "labour_bill":
            stage = {k: p[k] for k in ("rate", "rate_type") if p.get(k)}
            if everyone:
                stage["everyone"] = True
            return await tools.labour_bill(c, name, False, p.get("period") or "month", p.get("month"), stage)
        if ptype == "bill":
            return await tools.make_bill(c, name, False, p["items"], p.get("paid") or 0.0, _bill_stage(p))
        return None

    if slot == "register":
        idx = match_option(text, p.get("labels") or [])
        if idx < 0:
            # Register words ("udhaar", "bikri") also answer.
            for i, opt in enumerate(p.get("options") or []):
                key, _, flow = opt.partition(":")
                reg = c.reg(key)
                if flow == "credit" and has_phrase(text.lower(), CREDIT_ANSWERS):
                    idx = i
                elif flow == "paid" and has_phrase(text.lower(), PAID_ANSWERS):
                    idx = i
                elif reg and not flow and any(w in text.lower() for w in reg.words):
                    idx = i
                if idx >= 0:
                    break
        if idx < 0:
            return None
        c.session["pending"] = None
        return await _ask_register_answered(c, p, p["options"][idx])

    if slot == "price":
        toks = [t for t in rules.tokenize(text) if t.is_num]
        if not toks:
            return None
        # "1 litre tel 100 rupaye": the rupee amount (else the last number) is the price.
        price = next((t.num for t in toks if t.money), toks[-1].num)
        item = p["item"]
        for reg in c.kinds("quantity")[:1]:
            m = c.reg_models[reg.id]
            prices = dict((m.settings_json or {}).get("prices") or {})
            prices[item.lower()] = price
            m.settings_json = {**(m.settings_json or {}), "prices": prices}
            reg.settings = m.settings_json
            await c.db.commit()
        items = p["items"]
        for it in items:
            if it["name"] == item and it.get("price") is None:
                it["price"] = price
        c.session["pending"] = None
        return await tools.make_bill(c, p.get("person"), p.get("is_context", False), items, p.get("paid") or 0.0,
                                     _bill_stage(p))

    if slot == "bill_paid":
        low = text.lower()
        opts = [word(tools.LEDGER_FLOW_LABELS["credit"], c.lang), word(tools.LEDGER_FLOW_LABELS["paid"], c.lang)]
        idx = match_option(text, opts)
        if idx == 0 or has_phrase(low, CREDIT_ANSWERS):
            return await tools.settle_bill(c, p, on_credit=True)
        if idx == 1 or has_phrase(low, PAID_ANSWERS) or yes:
            return await tools.settle_bill(c, p, on_credit=False)
        # "2 tel bhi jodo": more items for this bill, never a stock purchase.
        more = rules.bill_additions(text, c.regs)
        if more:
            items = [{k: l.get(k) for k in ("name", "qty", "unit", "price")} for l in p.get("items") or []]
            for it in more:
                same = next((x for x in items if x["name"].lower() == it["name"].lower()), None)
                if same and it.get("price") in (None, same.get("price")):
                    same["qty"] = float(same.get("qty") or 0) + float(it["qty"])
                else:
                    items.append(it)
            c.session["pending"] = None
            return await tools.make_bill(c, p.get("person"), False, items, float(p.get("paid_now") or 0))
        return None

    if slot == "rate":
        low = text.lower()
        rate_type = p.get("rate_type")
        if has_phrase(low, HOUR_WORDS):
            rate_type = "hour"
        elif has_phrase(low, DAY_WORDS):
            rate_type = "day"
        nums = numbers_in(text)
        if not rate_type and not nums:
            return None
        stage = {"rate_type": rate_type, "rate": nums[0] if nums else p.get("rate"), "everyone": p.get("everyone")}
        c.session["pending"] = None
        return await tools.labour_bill(c, p.get("person"), False, p.get("period") or "month", p.get("month"),
                                       {k: v for k, v in stage.items() if v})

    if slot == "free" and ptype == "ai_followup":
        # The planner's own question: the planner reads the answer, with the question and the
        # original request in view, and decides whether it answers it or is a new message
        # ("Kitne ka?" → "500" continues; "thank you" or "Suresh ka balance" does not).
        c.session["pending"] = None
        c.extra["open_question"] = {"question": p.get("question") or "", "about": p.get("original") or ""}
        return None
    return None


def _bill_stage(p: dict) -> dict | None:
    """The payment already decided for a bill that stopped for a question (its price, whose)."""
    return {k: p[k] for k in ("pay", "payment") if p.get(k)} or None


def _name_from(text: str, c: C) -> str | None:
    vocab = rules.Vocab(c.regs)
    toks = [t for t in rules.tokenize(text) if not t.is_num]
    hit = rules.find_person(toks, vocab, [p.name for p in c.people])
    if hit.name:
        return hit.name
    words = [t.raw for t in toks if not vocab.is_vocab(t.text) and len(t.text) >= 2]
    return " ".join(words[:2]) if words else None


# ── bills by voice ────────────────────────────────────────────────────────────────────────
# Paid in the same sentence ("…, paise de diye", "cash mein", "UPI se"): the bill is settled as paid.
# Without these words (or the planner's `paid`) a customer's bill stays pending on their account.
BILL_PAID_WORDS = ["paise de diye", "paise diye", "paise mile", "paise mil gaye", "paisa mil gaya", "paid", "cash",
                   "nakad", "upi", "online", "पैसे दिए", "पैसे दे दिए", "पैसे मिले", "नकद", "पैसे दिले",
                   "पैसे मिळाले", "रोख"]
UPI_WORDS = ["upi", "online", "gpay", "phonepe", "paytm", "यूपीआई"]


def bill_payment(text: str, planned: object = None) -> tuple[dict, float]:
    """({"pay": "full", "payment": "cash"|"upi"} when the whole bill was paid, else {}), part paid.
    `planned` is make_bill's cleaned `paid` (prompts.bill_payment: "full", a number or None)."""
    low = text.lower()
    credit = has_phrase(low, CREDIT_ANSWERS)
    if planned == "full" or (not credit and has_phrase(low, BILL_PAID_WORDS)):
        return {"pay": "full", "payment": "upi" if has_phrase(low, UPI_WORDS) else "cash"}, 0.0
    return {}, float(planned) if isinstance(planned, float) else 0.0


async def _same_open_bill(c: C, person: str | None, is_ctx: bool, items: list[dict]) -> Out | None:
    """The planner re-plans a bill this conversation has just made ("tel 100 ka tha", the same bill
    said again): that bill is updated as a new version, never booked a second time. None when the
    open bill is not this customer's, or the last turn was not that bill."""
    from app.services import docflow

    sid = c.session.get("doc")
    last = (c.session.get("history") or [{}])[-1]
    if not sid or last.get("intent") not in ("bill", "document"):
        return None
    try:
        doc = await docflow.get(c, sid)
    except Exception:
        return None
    owner = c.person_by_id(doc.person_id) if doc.person_id else None
    pname = person or (c.ctx.chat_title if is_ctx else None)
    if (doc.status == "cancelled" or doc.kind not in docflow.BOOKABLE or owner is None or not pname
            or store.name_score(pname, owner.name) < 0.85):
        return None
    lines = list(doc.lines_json or [])
    same = lambda a, b: store.name_score(str(a), str(b)) >= 0.85  # noqa: E731
    sets, adds, removes = [], [], []
    for i, line in enumerate(lines):
        it = next((x for x in items if same(x["name"], line.get("name"))), None)
        if it is None:
            removes.append(i)
            continue
        qty = float(it.get("qty") or 1)
        if qty != float(line.get("qty") or 0):
            sets.append({"op": "set_qty", "index": i, "value": qty})
        if it.get("price") is not None and float(it["price"]) != float(line.get("rate") or 0):
            sets.append({"op": "set_rate", "index": i, "value": float(it["price"])})
    for it in items:
        if not any(same(it["name"], l.get("name")) for l in lines):
            adds.append({"op": "add", "name": it["name"], "qty": float(it.get("qty") or 1), "unit": it.get("unit") or "",
                         "rate": it.get("price")})
    ops = sets + adds + [{"op": "remove", "index": i} for i in sorted(removes, reverse=True)]
    if not ops:  # the same bill said again: show it, book nothing
        return docflow.doc_card(c, doc, docflow.ready_text(c, doc))
    return await finale_voice._edit(c, doc, ops=ops)


# ── planner helpers ───────────────────────────────────────────────────────────────────────
async def _skills_brief(c: C) -> list[dict]:
    from sqlalchemy import select

    rows = (await c.db.execute(select(Skill).where(Skill.business_id == c.biz.id))).scalars()
    return [{"key": s.key, "name": s.name, "triggers": (s.triggers or [])[:3],
             "does": str((s.recipe_json or {}).get("description") or (s.recipe_json or {}).get("handler") or "")[:120]} for s in rows][:30]


async def gemini_fallback(c: C, text: str) -> Out:
    """The rules engine did not understand. This runs only without AI (with AI the planner has
    already answered), so it says so. The old one-shot tool chooser and its second tool schema
    (`ai.TOOLS`) were retired in PLAN U3 (F3 / G2): the planner prompt is the one tool list."""
    msg = say("not_understood", c.lang)
    return Out("not_understood", speak_text=msg, card={"title": msg, "working": say("ai_off", c.lang)},
               reopen_mic=6, ok=False)


def _planned_register(c: C, e: dict):
    """The register the planner named: its key, any capitalisation, or its title in any
    language ("Stock", "स्टॉक"). An item + quantity with no usable register is stock."""
    name = str(e.get("register") or "").strip().lower()
    for r in c.regs:
        titles = r.spec.get("title")
        names = {r.key.lower()} | ({str(v).lower() for v in titles.values()} if isinstance(titles, dict) else
                                   {str(titles or "").lower()})
        if name and name in names:
            return r
    values = e.get("values") if isinstance(e.get("values"), dict) else {}
    if values.get("item") and values.get("qty") not in (None, ""):
        return next(iter(c.kinds("quantity")), None)
    return None


def _is_register_word(c: C, name: str) -> bool:
    """'Milk Collection', 'doodh': a register's own title or words, never a person."""
    vocab = set()
    for r in c.regs:
        titles = r.spec.get("title")
        vocab |= {str(v).lower() for v in (titles.values() if isinstance(titles, dict) else [titles or ""])}
        vocab |= {str(w).lower() for w in r.spec.get("words") or []}
        vocab.add(r.key.lower())
    toks = [t for t in re.split(r"\s+", name.lower().strip()) if t]
    return name.lower().strip() in vocab or bool(toks) and all(
        t in vocab or any(v.startswith(t) for v in vocab if " " in v or len(t) >= 5) for t in toks)


def _name_said(name: str, text: str) -> bool:
    """Was this name said in the sentence, in any script ("रमेश" = "Ramesh")?"""
    words = re.findall(r"[^\s,.!?।]+", text or "")
    spans = [" ".join(words[i:i + n]) for n in (1, 2) for i in range(len(words) - n + 1)]
    return any(store.name_score(name, sp) >= 0.8 for sp in spans)


# Names the planner sometimes puts in an empty person slot (live eval): never a real person.
PLACEHOLDER_NAMES = {"unknown", "none", "null", "n/a", "na", "-", "?", "someone", "customer", "farmer", "supplier",
                     "client", "worker", "buyer", "koi", "grahak", "kisan", "ग्राहक", "किसान", "शेतकरी", "कोई"}


async def dispatch(c: C, name: str, args: dict, text: str, lang: str) -> Out:
    """Run one planned tool. Every number shown or saved is computed here, not by the model."""
    log.info("tool=%s", name)
    if name in prompts.all_tools() and name not in prompts.allowed_tools(c):
        # A plan for a tool this business does not have (not offered in its prompt, PLAN U3): never
        # run it; say what SpeakBook can do here instead.
        log.warning("refused tool=%s: not enabled for this business", name)
        return assistant.capabilities(c, lang)
    args, dropped = prompts.clean_args(name, args)
    if dropped:
        log.info("tool=%s: dropped invalid args %s", name, dropped)  # key names only, no values (rule 5)
    slot = prompts.missing_slot(name, args)
    if slot:  # U3: one short question for the missing detail; the answer goes back to the planner
        q = word(prompts.SLOT_QUESTIONS[slot], lang)
        c.session["pending"] = {"type": "ai_followup", "slot": "free", "question": q, "original": text}
        return tools.followup(c, "ask_followup", q, [])
    fx = await finale_voice.dispatch(c, name, args if isinstance(args, dict) else {}, text)
    if fx is not None:
        return fx
    person = args.get("person")
    if not isinstance(person, str):
        person = None
    is_ctx = person == "@chat" or (bool(person) and person.lower() in rules.CONTEXT_PRONOUNS)
    if is_ctx:
        person = None
    if name == "add_entries":
        items = []
        entries = args.get("entries")
        if not entries and args.get("register"):  # the planner sometimes sends one entry flat (live eval)
            entries = [args]
        low = " ".join(text.lower().split())
        for e in entries or []:
            if not isinstance(e, dict):
                continue
            reg = _planned_register(c, e)
            if reg is None:
                continue
            amount = float(e.get("amount") or 0)
            flow = e.get("flow") or "none"
            delta = amount if flow in ("credit", "out") else -amount if flow == "in" else 0.0
            if reg.kind == "collection":
                delta = -amount
            values = {k: v for k, v in (e.get("values") or {}).items() if isinstance(v, (str, int, float, bool))}
            if reg.kind == "quantity":
                # "biscuit, price 10, quantity 50": the price may arrive as price/mrp/amount; it is
                # the register's `rate` (price of one unit) and must never be dropped.
                values = inventory.normalize_stock_values(values)
                if values.get("unit"):  # "kilo" / "bori" → kg / bag, as on the rules path (one item, one unit)
                    values["unit"] = profiles.unit_of(str(values["unit"]))
            if reg.kind == "collection" and (has_phrase(low, rules.MILK_OUT_WORDS)
                                             or re.search(r"(?<!\w)(ko|को|ला)(?!\w)", low)):
                # Milk given / sold TO someone is never milk collected FROM them (money direction):
                # it is a delivery to a buyer (rate said or his last rate), else the old refusal.
                delivered = await finale_voice.milk_delivery(c, text)
                if delivered is not None:
                    return delivered
                t = say("milk_out_not_collection", c.lang, name=e.get("person") or "")
                return Out("not_understood", speak_text=t, card={"title": t, "tone": "alert"}, reopen_mic=6, ok=False)
            if reg.kind == "ledger" and rules.ambiguous_credit(low):
                # "Ramesh ne 500 rupaye udhaar diye": lent us, or took credit? Ask (money-direction rule).
                return await _ask_register(c, Intent("ask_register", person=e.get("person"), amount=amount,
                                                     options=[f"{reg.key}:credit", f"{reg.key}:paid"], text=text))
            for key, val in values.items():
                if isinstance(val, (int, float)):
                    prob = rules.check_range(reg, key, float(val))
                    if prob:
                        label = title_in(prob.get("label") or key, c.lang)
                        t = say("invalid_value", c.lang, field=label, value=fmt_num(val))
                        return Out("invalid_value", speak_text=t, card={"title": t, "tone": "alert"})
            p_name = e.get("person")
            if p_name == "@chat":
                p_name = c.ctx.chat_title or None
            if isinstance(p_name, str) and p_name.strip().lower() in PLACEHOLDER_NAMES:
                p_name = None  # the planner filled a slot it did not hear ("unknown"): ask instead
            if reg.kind == "collection" and p_name and (not _name_said(p_name, text) or _is_register_word(c, p_name)):
                p_name = None  # whose milk is never invented: the farmer must be named in this sentence
            # A number the owner did not say is the only reason to ask before saving.
            said_nums = set(numbers_in(text))
            # 0 is never an invented number, and one item ("Rahul ka shirt") implies a quantity of 1.
            heard = (not amount or amount in said_nums) and all(
                abs(v) in said_nums for k, v in values.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v and not (k == "qty" and v == 1))
            if reg.kind == "order":  # as on the rules path: rate-card price when none was said, weekday → date
                if not values.get("price") and values.get("item"):
                    card = profiles.rate_card(c.biz, (reg.settings or {}).get("rates"))
                    price = card.get(profiles.garment_key(c.biz, str(values["item"])))
                    if price:
                        values["price"] = price
                        amount = amount or round(float(values.get("qty") or 1) * price, 2)
                        delta = amount
                due = finale_voice._due_from(text)
                if due:
                    values["due"] = due
            if reg.kind == "quantity":
                qty = abs(float(values.get("qty") or 0))
                rate = float(values.get("rate") or 0)
                if not rate and amount and qty and amount != qty:
                    # Only a total was said ("50 biscuit 500 ka"): price per unit = total ÷ qty.
                    values["rate"] = round(amount / qty, 2)
                elif rate and qty and not amount:
                    amount = round(qty * rate, 2)
                delta = 0.0
            items.append({"register_id": reg.id, "person": p_name or (c.ctx.chat_title if is_ctx else None),
                          "amount": amount, "delta": delta, "values": values, "confidence": 0.95 if heard else 0.4})
        if not items:
            return Out("not_understood", speak_text=say("not_understood", c.lang), reopen_mic=6)
        for i, it in enumerate(items):  # milk collected with no farmer: ask whose (no farmer-less totals)
            reg = c.reg_by_id(it["register_id"])
            if reg and reg.kind == "collection" and not it.get("person"):
                return await tools.ask_person(c, {"type": "entries", "items": items, "missing": i}, reg, with_new=True)
        finale_voice.issue_material(c, text, items)
        finale_voice.mark_purchase(c, text, items)
        finale_voice.attach_due(c, text, items)
        await finale_voice.attach_site(c, text, items)
        return await tools.propose_entries(c, items, spoken_check=True)
    if name == "correct_last":
        old_n, new_n = args.get("old"), args.get("new")
        said = set(numbers_in(text))
        if isinstance(old_n, float) and isinstance(new_n, float) and old_n in said and new_n in said:
            return await tools.correct_last(c, old_n, new_n)  # both numbers were said (rule 1)
        return Out("not_understood", speak_text=say("not_understood", c.lang), reopen_mic=6)
    if name == "get_balance":
        return await tools.get_balance(c, person, is_ctx)
    if name == "get_totals":
        reg = c.reg(args.get("register", ""))
        if reg:
            return await tools.totals(c, reg, args.get("period") or "today")
        return await tools.day_summary(c, args.get("period") or "today")
    if name == "make_bill":
        # The planner sometimes copies the stock label too ("tel (2 pc)"): keep the name only.
        items = [{"name": _STOCK_LABEL.sub("", str(i.get("name") or "")).strip(), "qty": i.get("qty") or 1,
                  "unit": i.get("unit") or "", "price": i.get("price")}
                 for i in args.get("items") or [] if isinstance(i, dict) and i.get("name")]
        items = [i for i in items if i["name"]]
        if not items:
            # "Harshad ka bill banao" with no items: the bill agent checks what Harshad already took
            # today and offers to add more, or asks what he took (never an empty bill).
            from app.services import docflow
            return await finale_voice.doc_start(c, person, is_ctx, docflow.default_kind(c), text)
        # A price counts when the owner said it: this turn or earlier in this conversation (a
        # follow-up like "tel 100 ka, ab bill banao" re-plans the bill without repeating prices).
        said = set(numbers_in(text))
        for h in c.session.get("history", [])[-4:]:
            said.update(numbers_in(str(h.get("said") or "")))
        prev = c.extra.get("prev_pending") or {}
        known = {}
        if prev.get("type") == "bill":
            known = {str(i.get("name") or "").lower(): i["price"] for i in prev.get("items") or []
                     if isinstance(i, dict) and i.get("price") is not None}
            said.update(float(v) for v in known.values())
        for i in items:  # a price Gemini invented is dropped and asked instead
            try:
                i["price"] = float(i["price"]) if i["price"] not in (None, "") else None
            except (TypeError, ValueError):
                i["price"] = None
            if i["price"] is not None and i["price"] not in said:
                i["price"] = None
            if i["price"] is None:
                i["price"] = next((v for k, v in known.items() if store.name_score(k, i["name"]) >= 0.85), None)
        stage, paid = bill_payment(text, args.get("paid"))
        if paid and paid not in said:
            paid = 0.0  # a part payment nobody said is not booked (rule 1)
        again = await _same_open_bill(c, person, is_ctx, items)
        if again is not None:
            return again
        out = await tools.make_bill(c, person, is_ctx, items, paid, stage or None)
        from app.services import docflow

        disc = docflow.discount_in(text)
        if disc and out.document:  # "…, apply a 5 percent discount": the bill gets it at once (U5)
            doc = await docflow.get(c, out.document["id"])
            doc, _ = await docflow.edit(c, doc, ops=[disc])
            out.speak_text = docflow.ready_text(c, doc)
            out.card = {**(out.card or {}), **docflow.doc_card(c, doc, out.speak_text).card}
        return out
    if name == "pending_list":
        return await tools.pending_list(c, payable=bool(args.get("payable")))
    if name == "statement":
        return await tools.statement(c, person, is_ctx, args.get("period") or "month", None)
    if name == "labour_bill":
        return await tools.labour_bill(c, person, is_ctx, args.get("period") or "month", None)
    if name == "text_task":
        return await skills_engine.text_task(c, str(args.get("source") or ""), str(args.get("task") or "read"),
                                             str(args.get("instruction") or text), lang)
    if name == "make_report_pdf":
        if args.get("type") == "labour_bill":
            return await tools.labour_bill(c, person, is_ctx, args.get("period") or "month", None)
        return await tools.statement(c, person, is_ctx, args.get("period") or "month", None)
    if name == "write_reply":
        return await skills_engine.write_reply(c, args.get("instruction") or text, args.get("needs_balance_of"))
    if name == "explain_text":
        return await skills_engine.explain_text(c)
    if name == "translate":
        return await skills_engine.translate(c, "en" if args.get("target", "en") == "en" else "mine")
    if name == "run_skill":
        from sqlalchemy import select
        skill = (await c.db.execute(select(Skill).where(Skill.business_id == c.biz.id,
                                                         Skill.key == args.get("skill", "")))).scalar_one_or_none()
        if skill:
            return await skills_engine.run_skill(c, skill, "")
    if name == "react":
        return await react.run(c, str(args.get("goal") or text), text, lang)
    if name == "ask_followup":
        q = args.get("question") or say("say_again", c.lang)
        c.session["pending"] = {"type": "ai_followup", "slot": "free", "original": text, "question": q}
        return tools.followup(c, "ask_followup", q, [str(o) for o in (args.get("options") or [])][:4])
    if name == "undo_last":
        return await tools.undo_last(c)
    if name == "update_profile":
        return await tools.update_profile(c, args.get("action") != "remove_register", args.get("name") or "")
    if name == "get_stock":
        reg = next(iter(c.kinds("quantity")), None)
        if reg is None:
            return Out("stock", speak_text=say("not_understood", c.lang), reopen_mic=6)
        item = str(args.get("item") or "").strip() or None
        if item:
            rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id])]
            item = react.best_item(item, list(calc.stock_levels(rows))) or item  # "चावल" / "chawal" → "rice"
        return await tools.stock(c, reg, item)
    if name == "capabilities":
        return assistant.capabilities(c, lang)
    if name == "business_insight":
        return await assistant.business_insight(c, str(args.get("question") or text), str(args.get("period") or "month"))
    if name == "add_task":
        return await assistant.add_task(c, str(args.get("title") or ""), text, lang)
    if name == "answer":
        if not str(args.get("text") or "").strip():
            return assistant.chat_reply(c, text, lang)
        answer = str(args.get("text"))
        # Gemini text never carries a number we did not compute: drop the answer if it does.
        if re.search(r"₹\s?\d", answer):
            answer = say("not_understood", c.lang)
            lang = c.lang
        # Already written in the reply language: no second translation pass in speak_in.
        return Out("answer", speak_text=answer, card={"title": answer}, speak_lang=lang if lang != c.lang else None)
    return Out("not_understood", speak_text=say("not_understood", c.lang), reopen_mic=6)


def money(v: float) -> str:
    return fmt_money(v)
