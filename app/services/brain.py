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
TOOLS:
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
- get_totals {register|null, period}   money totals of a register; period: today|yesterday|week|month|all.
- get_stock {item|null}                how much of an item is in stock now ("rice kitna bacha?"), or the
    whole stock with what is running low (item null: "what is the current stock?").
- make_bill {person, items:[{name, qty, unit, price}], paid}   An invoice / bill for a customer
    (also a walk-in customer: person null). Use the STOCK ITEMS spelling for each item: the
    name only, never the bracketed stock level ("tel (2 pc)" -> "tel"). price only if the owner
    said it (now or earlier in the conversation), else null: the price is taken from the stock
    automatically and the sold quantity leaves the stock. "Ramesh ko 2 biscuit aur 1 kilo cheeni ka bill" -> make_bill.
- statement {person, period}           account statement PDF for a person.
- labour_bill {person, period}         labour/salary bill PDF.
- undo_last {}                         remove the LAST saved entry, only when the owner asks to undo /
    take back what was just recorded ("galat ho gaya", "undo"). Never for "delete everything",
    "delete all data" or deleting other records: SpeakBook cannot do that by voice.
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
- business_insight {question, period}  How the business is doing, why sales / profit / money are
    going up or down, which items or customers are the problem, what to do next. period: week |
    month | quarter. All numbers are computed from the books. Use it for "sales kam ho rahi hai",
    "I am losing money on some products", "business kaisa chal raha hai?", "what should I do?".
- add_task {title}                     A to-do or reminder for the OWNER ("remind me to call the
    supplier tomorrow", "kal bank jaana hai yaad dilana"). title = the thing to do, short, in the
    owner's words. The date is read from what they said. (schedule_reminder is different: a
    recurring PAYMENT reminder sent to a customer.)
- capabilities {}                      "What can you do?", "how can you help me?", "who are you?",
    "help": lists what SpeakBook can do for THIS business.
- ask_followup {question, options}     ONE short question, only when the owner clearly wants an
    action and something essential for it is missing.
- answer {text}                        Conversation: greetings, thanks, "how are you", chit-chat,
    general knowledge, advice and explanations that need no figures from the books. Write a
    short, warm, natural reply (1-2 sentences, spoken style) in reply_language. Never state
    amounts, counts or figures from the business here.
"""

RULES = """
HOW TO DECIDE (do this in order, every turn):
1. What KIND of message is it? Think like a smart human assistant standing next to the owner.
   - conversation: greeting, thanks, small talk, "how are you", "who are you", a general question
     about the world, an opinion. -> answer (or capabilities for "what can you do / help").
     A greeting is answered with a greeting; it is never a request to record, bill, print,
     share, read the screen or explain anything.
   - question: the owner wants to KNOW something from the books (a balance, today's sales,
     stock, who owes, how the business is doing). -> the matching read tool.
   - action: the owner wants something DONE (record an entry, make a bill, change stock, add a
     reminder / to-do, edit or finalise the open bill). -> the matching tool.
   - screen_work: the owner points at something on the phone ("isko samjhao", "reply likho",
     "is bill ko stock mein daalo", "what does this say"). -> text_task / react / read_screen.
   - unclear: you genuinely cannot tell what they want. -> answer with a short, friendly question
     about what they need (do not guess an action).
   One message may be several kinds ("good morning, Ramesh ka balance batao"): see SAY and THEN.
2. Pick the tool that fits that kind. Never pick an action or screen tool for a conversation.
3. Fill the args only with what the owner said, the conversation, or the books. Never invent
   numbers, dates, prices, names or promises.

THE SCREEN IS BACKGROUND, NOT A REQUEST:
- SCREEN is the TEXT of whatever app happened to be open when the owner tapped the bubble (often
  the home screen or a chat). Use it ONLY when the owner's words refer to it ("ye", "isko",
  "this", "is message", "reply", "explain", "is bill ko", "screen pe"). If the owner's words make
  sense without the screen, ignore the screen completely.
- "ye / isko / iska / this / it" refers to whatever is most relevant: text the owner selected,
  else their message box, else the open chat's last message, else what SpeakBook just said.
  It is NEVER a customer name. A word is a person only if it is clearly a name.
- If the owner asks to hear / explain / translate something without naming it and there is no
  text on screen, use source last_answer.
- A customer's message on screen that asks for items, availability, prices or dues ("5 kilo
  aata bhej do", "tel hai kya?", "kitna baaki hai?"), when the owner asks what it says, whether
  we have it, or what to answer: use react. It reads the message, checks STOCK ITEMS / balances
  in the books and drafts a reply. Use text_task only for pure language work (read, translate,
  explain a message that needs no business data).

CONVERSATION AND CONTEXT:
- CONVERSATION SO FAR holds the last turns, with the tool SpeakBook used. Follow-ups ("aur
  Suresh ka?", "kal ka bhi batao", "usko bill bhejo") continue the previous turn's subject.
- OPEN QUESTION (when present) is what SpeakBook just asked. If the owner's words answer it,
  continue that request with the answer; if they say something else, handle the new message.
- Run a skill only when the owner's request matches what that skill does, not because one word
  of a trigger appears.

WHEN TO ASK:
- Act when the request and the essential details are clear. Ask (ask_followup) only when an
  action is clearly wanted and something essential is missing: an entry with no person, a bill
  with no items, a required number. Never ask "what do you want to add / share / print?" when the
  owner did not ask to add, share or print anything.
- A vague request for help ("can you help me?", "kuch karna hai") is a conversation: say briefly
  what you can do and ask what they need (capabilities).
- Print / share / send a bill or report: the open bill -> finalize_document; a named person's
  account -> statement; a period's figures -> get_totals; when nothing says which one, ask which
  report or bill (ask_followup). Never read_screen when SCREEN has no text.
- Something SpeakBook cannot do (book a ticket, send money, delete all data, call someone): say so
  in one friendly sentence and mention what you can do instead (answer). Never swap in a
  different action that sounds close to it.

LANGUAGE:
- reply_language = the language the owner ASKS for ("Hindi mein batao" -> hi, "in English" -> en,
  "मराठीत सांग" -> mr). If they do not ask, use the language they spoke in: a plain English
  sentence -> en, Hinglish (Hindi words in Latin letters) -> hi, Marathi -> mr; else the
  business's primary language. Text typed into the box keeps the language of that chat unless a
  translation was asked.

SAY AND THEN (optional):
- "say": a short conversational lead-in spoken before the tool's result, when the owner also
  greeted or thanked you ("Good morning!"). No numbers. Leave it out otherwise.
- "then": up to 2 more steps [{"tool", "args"}] when ONE message clearly asks for several
  separate things ("Ramesh ka balance batao aur Suresh ka bhi", "aaj ki bikri batao aur stock
  bhi"). Several entries in one sentence stay ONE add_entries. Put questions before actions.

Return ONLY the JSON object.
"""

KINDS = ("conversation", "question", "action", "screen_work", "unclear")


@dataclass
class Plan:
    tool: str
    args: dict = field(default_factory=dict)
    reply_language: str = ""
    understood: str = ""
    kind: str = ""  # one of KINDS, as the planner classified the message
    say: str = ""  # optional conversational lead-in ("Good morning!") before the tool's result
    then: list[dict] = field(default_factory=list)  # extra steps [{tool, args}] for multi-part requests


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
         "visible_text": x.visible_text[:2500]}
    return {k: v for k, v in s.items() if v not in ("", None, False)}


async def plan(c: C, said: str, skills: list[dict]) -> Plan:
    if not settings.ai_enabled:
        raise gemini.AiKeyNotSet("AI key not set")  # before any work: the rules engine takes over
    codes = ", ".join(f"{p['code']}={p['name']}" for p in all_packs())
    history = [{"owner": h.get("said"), "speakbook": h.get("reply"), "tool": h.get("intent")}
               for h in c.session.get("history", [])[-6:]]
    profile = _profile(c)
    if c.kinds("quantity"):
        profile["stock_items"] = await stock_items(c)
    # Newest turns matter most: when the history is long, drop the oldest, never the latest.
    hist = json.dumps(history, ensure_ascii=False)
    while len(hist) > 3000 and len(history) > 1:
        history = history[1:]
        hist = json.dumps(history, ensure_ascii=False)
    open_q = c.extra.get("open_question")
    prompt = (
        f"PROFILE: {json.dumps(profile, ensure_ascii=False)}\n"
        f"SKILLS: {json.dumps(skills, ensure_ascii=False)}\n"
        f"SCREEN (background only): {json.dumps(_screen(c), ensure_ascii=False)}\n"
        f"CONVERSATION SO FAR: {hist[:3000]}\n"
        + (f"OPEN QUESTION: SpeakBook asked {json.dumps(open_q, ensure_ascii=False)}\n" if open_q else "")
        + f"LANGUAGE CODES: {codes}\n\n"
        f"OWNER JUST SAID: {said}\n\n"
        'Return {"kind": one of ' + "|".join(KINDS) + ', "understood": what the owner wants, in English, '
        '"reply_language": code, "say": optional lead-in, "tool": name, "args": {...}, '
        '"then": optional [{"tool", "args"}]}'
    )
    from app.services import finale_voice  # the finale tools (bill agent, stock, screen, Paisa, Yojana)

    system = ("You are the brain of SpeakBook, an intelligent voice assistant for the owner of a small "
              "Indian business. You talk with the owner like a capable, friendly human assistant would: "
              "you chat naturally, answer questions, keep their books, and help with messages on their "
              "phone. First understand what the owner MEANS, then decide whether to simply reply, look "
              "something up, or do something. " + TOOLS_DOC + finale_voice.TOOLS_DOC + RULES)
    if c.session.get("doc"):
        system += ("\nA bill is open on the owner's screen: a change to it is edit_document; "
                   "'print / share / pakka karo' about it is finalize_document.")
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
    args = data.get("args") if isinstance(data.get("args"), dict) else {}
    kind = str(data.get("kind") or "").strip().lower()
    then = [s for s in (data.get("then") or []) if isinstance(s, dict) and s.get("tool")][:2] \
        if isinstance(data.get("then"), list) else []
    p = Plan(tool=str(data["tool"]), args=args, reply_language=lang,
             understood=str(data.get("understood") or ""), kind=kind if kind in KINDS else "",
             say=str(data.get("say") or "").strip()[:160], then=then)
    # The plan (tool names, kinds) is logged; the owner's words are not (privacy rule 5).
    log.info("brain: kind=%s tool=%s then=%s (%s)", p.kind or "-", p.tool, [s["tool"] for s in p.then],
             p.reply_language)
    return p


def lang_name(code: str) -> str:
    return pack(code).name
