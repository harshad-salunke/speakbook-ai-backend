"""The brain: one planning call per turn that UNDERSTANDS the owner instead of matching words.

It sees everything a human assistant would: what the owner just said, what is on the phone's
screen (their message box, selected text, the chat they are in, the last message), the last few
turns of this conversation INCLUDING what SpeakBook answered, the business's registers with
their fields, the people and the pinned skills. It returns a strict JSON plan:

    {"understood": "...", "reply_language": "hi", "tool": "...", "args": {...}}

so "मेरे को ये हिंदी में बताओ" after a balance answer becomes
    {"tool": "text_task", "args": {"source": "last_answer", "task": "say_again"}, "reply_language": "hi"}
with no pronoun lists anywhere. The orchestrator then runs the tool; numbers always come from
calc, never from the model. When AI is off or offline the old rules engine is the fallback.
"""

import json
import logging
from dataclasses import dataclass, field

from app.core.config import get_settings
from app.services import calc, gemini, store
from app.services.lang import all_packs, pack
from app.services.turnctx import C

log = logging.getLogger("speakbook")
settings = get_settings()

TOOLS_DOC = """
TOOLS (pick exactly one):
- add_entries {entries:[{register, person, amount, flow, values}]}
    Record what the owner described. register = a register key from PROFILE. person = the name
    as spoken ("@chat" = the person of the open chat). amount = the money number the owner SAID
    (0 if none). flow: credit = person took goods/money on credit (owes us more), in = person paid
    us, out = we paid the person, none = no money moved (measurements, attendance, stock...).
    values = the register's other fields by their KEY, e.g. {"chest": 34} or {"item": "rice", "qty": 5}.
    STOCK (a quantity register): values = {"item", "qty", "unit", "rate"} where rate = the price of
    ONE unit the owner said ("biscuit 50 packet, price 10" -> {"item":"biscuit","qty":50,
    "unit":"packet","rate":10}, amount 0). If the owner said only a total for all units ("50
    biscuit 500 ka"), put it in amount and leave rate out. qty is NEGATIVE when stock was sold,
    used or went out, positive when it came in. Never drop a price the owner said.
- get_balance {person}                 how much one person owes / is owed.
- pending_list {payable: bool}         who owes us (payable=false) / whom we owe (true).
- get_totals {register|null, period}   totals; period: today|yesterday|week|month|all.
- make_bill {person, items:[{name, qty, unit, price}], paid}   An invoice / bill for a customer
    (also a walk-in customer: person null). Use the STOCK ITEMS spelling for each item: the
    name only, never the bracketed stock level ("tel (2 pc)" -> "tel"). price only if the owner
    said it (now or earlier in the conversation), else null: the price is taken from the stock
    automatically and the sold quantity leaves the stock. "Ramesh ko 2 biscuit aur 1 kilo cheeni ka bill" -> make_bill.
- statement {person, period}           account statement PDF for a person.
- labour_bill {person, period}         labour/salary bill PDF.
- undo_last {}                         remove the last saved entry.
- update_profile {action: add_register|remove_register, name}
- run_skill {skill}                    one of the owner's SKILLS by key.
- text_task {source, task, instruction}
    Work on a piece of TEXT. source: box (the owner's own message box) | selected | message (the
    last message in the open chat) | clipboard | last_answer (what SpeakBook itself just said).
    task: read (read it out as it is) | explain (what it means / what the sender wants) |
    translate (convert the text itself into reply_language) | reply (write the owner's answer to
    it, to type in the box) | rewrite (improve / make professional the owner's own draft in the box)
    | summarize | say_again (repeat SpeakBook's own answer, e.g. in another language).
    instruction = the owner's request restated in English.
- react {goal}                         SEVERAL steps over business data, e.g. a customer's order in
    the chat: explain it, check the stock of each item (or a balance), then answer and/or draft
    the reply. goal = the owner's request restated in English. Use it only when one tool is not
    enough; it reads data, never saves or sends.
- ask_followup {question, options}     ONE short question when something essential is missing.
- answer {text}                        small talk / general help that needs no business data
                                       (never state amounts or counts here).
"""

RULES = """
HOW TO THINK:
- Understand meaning, not keywords. The owner may speak Hindi, Marathi, English, any Indian
  language or a mix, and speech-to-text may misspell words.
- "ye / isko / iska / this / it" refers to whatever is most relevant: text the owner selected,
  else their message box, else the open chat's last message, else what SpeakBook just said.
  It is NEVER a customer name. A word is a person only if it is clearly a name.
- If the owner asks to hear / explain / translate something without naming it and there is no
  text on screen, use source last_answer.
- reply_language = the language the owner ASKS for ("Hindi mein batao" -> hi, "in English" -> en,
  "मराठीत सांग" -> mr). If they do not ask, use the language they spoke in (Hinglish = hi), else
  the business's primary language. Text typed into the box keeps the language of that chat
  unless a translation was asked.
- A customer's message on screen that asks for items, availability, prices or dues ("5 kilo
  aata bhej do", "tel hai kya?", "kitna baaki hai?"), when the owner asks what it says, whether
  we have it, or what to answer: use react. It reads the message, checks STOCK ITEMS / balances
  in the books and drafts a reply. Use text_task only for pure language work (read, translate,
  explain a message that needs no business data).
- Prefer acting over asking. Ask only when an entry has no person or a required number is missing.
- Never invent numbers, dates, prices or promises.
Return ONLY the JSON object.
"""


@dataclass
class Plan:
    tool: str
    args: dict = field(default_factory=dict)
    reply_language: str = ""
    understood: str = ""


def _profile(c: C) -> dict:
    regs = []
    for r in c.regs:
        fields = [{"key": f.get("key"), "type": f.get("type"),
                   "label": (f.get("label") or {}).get("en") if isinstance(f.get("label"), dict) else f.get("label")}
                  for f in (r.spec.get("fields") or []) if isinstance(f, dict)]
        regs.append({"key": r.key, "kind": r.kind, "title": c.title(r), "fields": fields})
    return {"business": c.biz.name, "type": c.biz.persona, "primary_language": c.lang,
            "languages": c.langs, "registers": regs, "people": [p.name for p in c.people[:60]]}


async def stock_items(c: C, limit: int = 40) -> list[str]:
    """Item names the shop actually keeps (with their level), so the planner knows that a
    message naming them is about stock."""
    out: list[str] = []
    for reg in c.kinds("quantity"):
        rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id], limit=500)]
        prices = {str(k).lower(): v for k, v in ((reg.settings or {}).get("prices") or {}).items()}
        for item, lv in calc.stock_levels(rows).items():
            price = prices.get(item) or lv.get("rate")
            label = f"{lv['qty']:g} {lv.get('unit') or ''}".strip() + (f", ₹{float(price):g} each" if price else "")
            out.append(f"{item} ({label})")
    return out[:limit]


def _screen(c: C) -> dict:
    x = c.ctx
    s = {"surface": x.surface, "app": x.app_type or x.app, "chat_with": x.chat_title,
         "message_box": x.box_text[:1500] if x.box_focused or x.box_text else "",
         "can_type_into_box": x.can_type, "selected": x.selected_text[:1500],
         "last_message": x.last_message[:1500], "clipboard": x.clipboard[:600],
         "visible_text": x.visible_text[:2500], "has_image": bool(x.image_id)}
    return {k: v for k, v in s.items() if v not in ("", None, False)}


async def plan(c: C, said: str, skills: list[dict]) -> Plan:
    if not settings.ai_enabled:
        raise gemini.AiKeyNotSet("AI key not set")  # before any work: the rules engine takes over
    codes = ", ".join(f"{p['code']}={p['name']}" for p in all_packs())
    history = [{"owner": h.get("said"), "speakbook": h.get("reply")} for h in c.session.get("history", [])[-5:]]
    profile = _profile(c)
    if c.kinds("quantity"):
        profile["stock_items"] = await stock_items(c)
    prompt = (
        f"PROFILE: {json.dumps(profile, ensure_ascii=False)}\n"
        f"SKILLS: {json.dumps(skills, ensure_ascii=False)}\n"
        f"SCREEN: {json.dumps(_screen(c), ensure_ascii=False)}\n"
        f"CONVERSATION SO FAR: {json.dumps(history, ensure_ascii=False)[:2500]}\n"
        f"LANGUAGE CODES: {codes}\n\n"
        f"OWNER JUST SAID: {said}\n\n"
        'Return {"understood": what the owner wants, in English, "reply_language": code, '
        '"tool": name, "args": {...}}'
    )
    from app.services import finale_voice  # the finale tools (bill agent, stock, screen, Paisa, Yojana)

    system = ("You are the planner of SpeakBook, a voice assistant that keeps the books of a small "
              "Indian business and helps the owner with messages on their phone. " + TOOLS_DOC
              + finale_voice.TOOLS_DOC + RULES)
    if c.session.get("doc"):
        system += "\nA bill is open on the owner's screen: a change to it is edit_document."
    data = None
    try:
        data = await gemini.json_call(system, prompt, max_tokens=1200)
    except gemini.AiKeyNotSet:
        raise
    except gemini.GeminiError as e:
        log.warning("planner: %s", e)
    if not isinstance(data, dict) or not data.get("tool"):
        # One more try on the fallback model before giving up (bad JSON, empty plan, outage).
        fb = settings.gemini_model_fallback
        if fb and fb != settings.gemini_model_primary:
            data = await gemini.json_call(system, prompt, max_tokens=1200, model=fb)
    if not isinstance(data, dict) or not data.get("tool"):
        raise gemini.GeminiError("planner returned no tool")
    lang = str(data.get("reply_language") or "").strip()
    if lang not in {p["code"] for p in all_packs()}:
        lang = c.lang
    p = Plan(tool=str(data["tool"]), args=data.get("args") or {}, reply_language=lang,
             understood=str(data.get("understood") or ""))
    log.info("brain: %s -> %s %s (%s)", p.understood, p.tool, json.dumps(p.args, ensure_ascii=False)[:200],
             p.reply_language)
    return p


def lang_name(code: str) -> str:
    return pack(code).name
