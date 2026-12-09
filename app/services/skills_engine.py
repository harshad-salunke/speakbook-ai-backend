"""Skills and the communication assistant.

A skill is a JSON recipe: inputs it reads (text box, selected text, clipboard, chat name), the
data it may use, its output (type / speak / pdf) and either a built-in handler or a Gemini
prompt template. Customer-facing text is always typed into the box for the owner to review,
never sent.
"""

import logging
import re

from app.models import Skill
from app.services import ai, calc, gemini, store, tools
from app.services.messages import base_lang, say
from app.services.numbers import fmt_money, numbers_in
from app.services.lang import all_packs, pack
from app.services.turnctx import C, Out

log = logging.getLogger("speakbook")


def _text_out(c: C, intent: str, text: str, mode: str, person=None, replace: bool = False) -> Out:
    """Type into the open box when possible, otherwise speak / show with Copy + send actions."""
    if mode == "type" and c.ctx.can_type:
        return Out(intent, output_mode="type", type_text=text, speak_text=say("written", c.lang),
                   card={"title": text}, replace_box=replace)
    if mode == "type":
        acts = [tools.action(c, "copy", text=text)] + tools.send_actions(c, person, text)
        return Out(intent, output_mode="card", card={"title": text}, actions=acts, type_text=text)
    return Out(intent, output_mode="speak", speak_text=text, card={"title": text})


def _ai_off(c: C, intent: str) -> Out:
    return Out(intent, speak_text=say("ai_off", c.lang), card={"title": say("ai_off", c.lang), "tone": "alert"},
               ok=False)


async def explain_text(c: C) -> Out:
    msg = c.ctx.selected_text or c.ctx.box_text or c.ctx.incoming
    if not msg:
        return Out("explain", speak_text=say("no_text", c.lang), card={"title": say("no_text", c.lang)})
    try:
        text = await ai.explain(msg, c.lang)
    except gemini.AiKeyNotSet:
        return _ai_off(c, "explain")
    except gemini.GeminiError:
        return Out("explain", speak_text=say("offline", c.lang), ok=False)
    c.session["last_incoming"] = msg
    return Out("explain", speak_text=text, card={"title": text, "working": msg[:160]})


async def write_reply(c: C, instruction: str, needs_balance_of: str | None = None) -> Out:
    """Spoken Hindi/Marathi → polished reply in the recipient's language, typed into the chat."""
    person = None
    if c.ctx.chat_title:
        found = store.match_people(c.ctx.chat_title, c.people)
        person = found[0] if found else None
    facts: dict = {}
    who = needs_balance_of or (person.name if person else "")
    if who:
        found = store.match_people(who, c.people)
        if found:
            bal = await tools.person_balance(c, found[0])
            facts["balance_due"] = fmt_money(bal.value)
    # Numbers the owner said are facts too ("1,800 rupaye carton").
    for i, n in enumerate(numbers_in(instruction)):
        facts[f"owner_said_{i + 1}"] = n
    incoming = c.ctx.selected_text or c.ctx.last_message or c.session.get("last_incoming", "")
    draft = c.ctx.box_text.strip() if c.ctx.can_type else ""
    rlang = c.recipient_lang(person)
    sample = draft or incoming
    if sample and not person and _looks_english(sample):
        rlang = "en"  # reply in the language the text is in
    try:
        text = await ai.write_reply(instruction, incoming, rlang, c.biz.owner_name, c.biz.name, facts,
                                    c.ctx.chat_title, box_text=draft)
    except gemini.AiKeyNotSet:
        return _ai_off(c, "write_reply")
    except gemini.GeminiError:
        return Out("write_reply", speak_text=say("offline", c.lang), ok=False)
    out = _text_out(c, "write_reply", text, "type", person, replace=bool(draft))
    # A reply that commits to a price or quantity is probably an order: offer to log it.
    if incoming and numbers_in(instruction):
        c.session["pending"] = {"type": "log_order", "slot": "confirm", "incoming": incoming,
                                "instruction": instruction, "person": c.ctx.chat_title}
        q = say("log_order_q", c.lang)
        out.followup = {"question": q, "options": [tools.word(tools.ACTION_LABELS["confirm"], c.lang),
                                                   tools.word(tools.ACTION_LABELS["cancel"], c.lang)]}
        out.speak_text = f"{out.speak_text or ''} {q}".strip()
        out.reopen_mic = 6
    return out


HINGLISH = {"hai", "hain", "ka", "ki", "ko", "ke", "aap", "aapka", "kya", "nahi", "nahin", "kal", "parso", "aaj",
            "ho", "hoga", "hogi", "dunga", "dungi", "denge", "kab", "mera", "meri", "tum", "haan", "ji", "bhai",
            "didi", "bhaiya", "abhi", "jaldi", "kitna", "paisa", "paise", "rupaye", "theek", "thik", "accha",
            "acha", "karo", "kar", "raha", "rahi", "gaya", "gayi", "payega", "sakta", "sakti", "hu", "hoon",
            "mein", "se", "par", "bhi", "toh", "na", "aahe", "kay", "mala", "tula"}


def _looks_english(text: str) -> bool:
    """Plain English (reply in English) vs Hinglish / romanized Marathi (reply the same way)."""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters or sum(1 for ch in letters if ch.isascii()) / len(letters) <= 0.9:
        return False
    words = re.findall(r"[a-z]+", text.lower())
    return not words or sum(1 for w in words if w in HINGLISH) / len(words) < 0.15


async def log_order(c: C, p: dict) -> Out:
    """'Ye order register mein likh doon?' → haan: extract the order with Gemini, numbers checked."""
    try:
        data = await gemini.json_call(
            "Extract the order the business owner just agreed to. JSON only.",
            'Return {"item": str, "qty": number|null, "price": number|null, "due": str|null}.\n'
            f"Customer message: {p['incoming']}\nOwner's reply: {p['instruction']}")
    except gemini.GeminiError:
        return _ai_off(c, "log_order")
    said = set(numbers_in(p["incoming"] + " " + p["instruction"]))
    qty = data.get("qty") if data.get("qty") in said else None
    price = data.get("price") if data.get("price") in said else None
    reg = next(iter(c.kinds("order")), None)
    if reg is None:
        await tools.update_profile(c, True, {"hi": "ऑर्डर", "mr": "ऑर्डर"}.get(base_lang(c.lang), "Orders"))
        from app.services import turnctx
        fresh = await turnctx.load(c.db, c.biz, c.user_id, None, c.session)
        c.regs, c.reg_models = fresh.regs, fresh.reg_models
        reg = c.regs[-1]
    amount = round((qty or 1) * (price or 0), 2)
    item = {"register_id": reg.id, "person": p.get("person") or None, "amount": amount, "delta": 0.0,
            "values": {"item": data.get("item") or "", "qty": qty or 1, "price": price or 0,
                       "due": data.get("due") or "", "status": "pending",
                       "note": (data.get("item") or "")[:60]}}
    return await tools.save_entries(c, [item])


async def translate(c: C, target: str) -> Out:
    from_box = bool(c.ctx.box_text.strip()) and not c.ctx.selected_text
    src = c.ctx.selected_text or c.ctx.box_text or c.ctx.incoming
    if not src:
        return Out("translate", speak_text=say("no_text", c.lang))
    lang = "en" if target == "en" else c.lang
    try:
        text = await ai.translate(src, lang)
    except gemini.AiKeyNotSet:
        return _ai_off(c, "translate")
    except gemini.GeminiError:
        return Out("translate", speak_text=say("offline", c.lang), ok=False)
    # English for a customer goes into the box (replacing what the owner typed); the owner's
    # own language is spoken.
    # Text from the box is replaced by its translation; otherwise English is typed for a customer
    # and the owner's own language is spoken.
    if from_box and c.ctx.can_type:
        return _text_out(c, "translate", text, "type", replace=True)
    return _text_out(c, "translate", text, "type" if target == "en" else "speak")


async def run_skill(c: C, skill: Skill, spoken: str = "") -> Out:
    recipe = skill.recipe_json or {}
    handler = recipe.get("handler") or ""
    output = recipe.get("output") or "speak"
    chat = c.ctx.chat_title

    if handler == "open_speaky":
        # The bubble opens the Speaky sheet itself; a run from anywhere else opens the page.
        return Out("skill", output_mode="speak", speak_text="",
                   actions=[{"id": "open_route", "route": "/speaky", "label": "Speaky"}])
    if handler == "explain_text":
        if recipe.get("prompt") or skill.key == "summary":
            try:
                text = await ai.summarize(c.ctx.incoming, c.lang)
            except gemini.GeminiError:
                return _ai_off(c, "skill")
            return Out("skill", speak_text=text, card={"title": text})
        return await explain_text(c)
    if handler == "write_reply":
        if not spoken and c.ctx.can_type and c.ctx.box_text.strip():
            return await write_reply(c, "")
        if not spoken:
            return Out("skill_listen", output_mode="followup", speak_text=None, reopen_mic=8,
                       followup={"question": skill.name, "options": [], "skill_id": skill.id})
        if recipe.get("prompt"):
            try:
                text = await ai.run_prompt(recipe["prompt"], {"input": spoken, "name": chat}, c.recipient_lang(None))
            except gemini.GeminiError:
                return _ai_off(c, "skill")
            return _text_out(c, "skill", text, "type")
        return await write_reply(c, spoken)
    if handler == "translate_en":
        return await translate(c, "en")
    if handler == "translate_mine":
        return await translate(c, "mine")
    if handler == "payment_reminder":
        if not chat:
            return await tools.pending_list(c)
        found = store.match_people(chat, c.people)
        if not found:
            return Out("skill", speak_text=say("unknown_person", c.lang, name=chat))
        bal = await tools.person_balance(c, found[0])
        if bal.value <= 0:
            return Out("skill", speak_text=say("balance_zero", c.lang, name=found[0].name))
        rlang = c.recipient_lang(found[0])
        text = say("reply_reminder", rlang, greeting=pack(rlang.split("_")[0]).reply_greeting,
                   name=found[0].name.split()[0], amount=fmt_money(bal.value))
        return _text_out(c, "skill", text, "type", found[0])
    if handler == "customer_hisaab":
        if not chat and not spoken:
            return await tools.pending_list(c)
        return await tools.get_balance(c, spoken or chat, False)
    if handler == "make_bill":
        if chat or spoken:
            return await tools.statement(c, spoken or chat, False, "all", None)
        return await tools.ask_person(c, {"type": "statement", "period": "all", "month": None})
    if handler == "statement":
        if chat or spoken:
            return await tools.statement(c, spoken or chat, False, "month", None)
        return await tools.ask_person(c, {"type": "statement", "period": "month", "month": None},
                                      next(iter(c.kinds("collection", "ledger")), None))
    if handler == "today_summary":
        return await tools.day_summary(c, "today")
    if handler == "month_summary":
        return await tools.day_summary(c, "month")
    if handler == "payment_due_list":
        return await tools.pending_list(c, payable=bool(c.kinds("collection")))
    if handler == "labour_bill":
        return await tools.labour_bill(c, chat or None, False, "week", None,
                                       {"everyone": not chat})
    if handler == "maid_salary":
        return await tools.salary(c, None, "month", None)
    if handler == "milkman_bill":
        reg = next(iter(c.kinds("quantity")), None)
        return await tools.totals(c, reg, "month") if reg else await tools.day_summary(c, "month")
    if handler == "rate_update":
        coll = next(iter(c.kinds("collection")), None)
        rate = (c.reg_models[coll.id].settings_json or {}).get("rate") if coll else None
        rlang = c.recipient_lang(None)
        return _text_out(c, "skill", say("reply_rate", rlang, amount=fmt_money(float(rate or 0))), "type")
    if handler in ("delivery_reminder", "ready_pickup"):
        person = store.match_people(chat, c.people)[0] if chat and store.match_people(chat, c.people) else None
        if person is None:
            return await tools.deliveries(c, today_only=False)
        orders = await store.entries(c.db, c.biz.id, [r.id for r in c.kinds("order")], person_id=person.id, limit=1)
        v = (orders[0].values_json or {}) if orders else {}
        rlang = c.recipient_lang(person)
        key = "reply_ready" if handler == "ready_pickup" else "reply_delivery"
        text = say(key, rlang, greeting=pack(rlang.split("_")[0]).reply_greeting, name=person.name.split()[0],
                   item=v.get("item") or "order", due=v.get("due") or "")
        if handler == "ready_pickup" and orders:
            orders[0].values_json = {**v, "status": "ready"}
            await c.db.commit()
        return _text_out(c, "skill", text, "type", person)
    if handler == "supplier_order":
        reg = next(iter(c.kinds("quantity")), None)
        low = []
        if reg:
            levels = calc.stock_levels([store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id])])
            low = [k for k, v in levels.items() if v["qty"] <= float(reg.spec.get("low_stock") or 5)]
        items = ", ".join(low) or spoken
        if not items:
            return Out("skill_listen", output_mode="followup", reopen_mic=8,
                       followup={"question": skill.name, "options": [], "skill_id": skill.id})
        try:
            text = await ai.run_prompt("Write a short order message to my supplier asking to send: {input}. "
                                       "From {business}.", {"input": items, "business": c.biz.name},
                                       c.recipient_lang(None))
        except gemini.AiKeyNotSet:
            text = f"Namaste, kripya yeh saaman bhej dijiye: {items}. — {c.biz.name}"
        except gemini.GeminiError:
            return Out("skill", speak_text=say("offline", c.lang), ok=False)
        return _text_out(c, "skill", text, "type")
    if handler == "template":
        person = store.match_people(chat, c.people)[0] if chat and store.match_people(chat, c.people) else None
        rlang = c.recipient_lang(person)
        text = (recipe.get("prompt") or "").format(greeting=pack(rlang.split("_")[0]).reply_greeting,
                                                   name=(person.name.split()[0] if person else chat) or "",
                                                   owner=c.biz.owner_name, business=c.biz.name)
        return _text_out(c, "skill", text.replace("  ", " ").strip(), output, person)

    # Custom skill made by voice: Gemini fills the recipe's prompt template.
    if recipe.get("prompt"):
        try:
            box = c.ctx.box_text.strip() if c.ctx.can_type else ""
            text = await ai.run_prompt(recipe["prompt"], {"name": chat,
                                                          "input": spoken or box or c.ctx.incoming,
                                                          "owner": c.biz.owner_name, "business": c.biz.name},
                                       c.recipient_lang(None) if output == "type" else c.lang)
        except gemini.AiKeyNotSet:
            return _ai_off(c, "skill")
        except gemini.GeminiError:
            return Out("skill", speak_text=say("offline", c.lang), ok=False)
        return _text_out(c, "skill", text, output, replace=bool(box) and not spoken)
    return Out("skill", speak_text=say("not_understood", c.lang), ok=False)


# ── text tasks (planned by the brain) ───────────────────────────────────────────────────
def source_text(c: C, source: str) -> str:
    """The text the brain pointed at; if that place is empty, the nearest sensible one."""
    x = c.ctx
    places = {"selected": x.selected_text, "box": x.box_text, "message": x.last_message or x.incoming,
              "clipboard": x.clipboard, "last_answer": c.session.get("last_answer") or ""}
    text = (places.get(source) or "").strip()
    if text:
        return text
    for k in ("selected", "box", "message", "last_answer"):
        if (places[k] or "").strip():
            return places[k].strip()
    return ""


async def text_task(c: C, source: str, task: str, instruction: str, lang: str) -> Out:
    """read / explain / translate / reply / rewrite / summarize / say_again, spoken in `lang`."""
    if task in ("reply", "rewrite"):
        return await write_reply(c, instruction or task)
    text = source_text(c, source)
    if not text:
        return Out("text_task", speak_text=say("no_text", c.lang), card={"title": say("no_text", c.lang)})
    own = source == "last_answer" or task == "say_again"
    try:
        if task == "explain" and not own:
            said = await ai.explain(text, lang)
            c.session["last_incoming"] = text
            return Out("explain", speak_text=said, card={"title": said, "working": text[:160]}, speak_lang=lang)
        if task == "summarize" and not own:
            said = await ai.summarize(text, lang)
            return Out("summarize", speak_text=said, card={"title": said}, speak_lang=lang)
        # read / say_again / translate: the SAME words, in the asked language (never re-interpreted).
        said = await ai.translate(text, lang)
    except gemini.AiKeyNotSet:
        return _ai_off(c, task)
    except gemini.GeminiError:
        return Out(task, speak_text=say("offline", c.lang), ok=False)
    if task == "translate" and source == "box" and c.ctx.can_type:
        return _text_out(c, "translate", said, "type", replace=True)
    out = Out("translate" if task == "translate" else "read", speak_text=said, card={"title": said}, speak_lang=lang)
    if task == "translate" and not own:
        out.actions = [tools.action(c, "copy", text=said)]
        if c.ctx.can_type:
            out.actions.insert(0, tools.action(c, "type", text=said))
    return out
