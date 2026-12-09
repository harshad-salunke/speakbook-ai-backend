"""The conversational side of a voice turn, and the judgement around the planner.

The planner (brain.py) decides what the owner MEANS. This module holds what sits around it:

- `effect` / `review`: a small policy on the planner's choice. Every tool is conversation, read or
  act. Conversation can never trigger a read or an action, whether the model labelled the message
  "conversation" or the words are only a greeting (`rules.is_pure_small_talk`). New tools are
  treated as act by default, so a new tool cannot fire on "good morning" by accident.
- `run_plan`: runs the planned step(s). A message that asks for several things runs up to 3
  steps (reads first), stops at the first one that asks a question, and returns ONE answer. A
  step that fails becomes a polite message instead of an error.
- Owner-assistant tools with no other home: `chat_reply` (deterministic greeting / thanks
  reply, used without AI and as a safety net), `capabilities` ("what can you do?"),
  `business_insight` (the Intelligence agent's numbers, spoken) and `add_task` (an owner to-do).

Rule 1 holds: every figure spoken here comes from analytics / calc; a model summary that carries
a number which is not in the computed facts is replaced by the plain summary.
"""

import json
import logging
import re
from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError

from app.models import Task
from app.services import calc, gemini, rules, sheets, tools
from app.services.messages import word
from app.services.personas import title_in
from app.services.turnctx import C, Out

log = logging.getLogger("speakbook")

# ── tool effects ──────────────────────────────────────────────────────────────────────────
CONVERSE = {"answer", "capabilities"}
# Looks things up, explains or drafts text for the owner; saves nothing.
READ = {"get_balance", "pending_list", "get_totals", "get_stock", "business_insight", "match_payment", "get_finance_summary",
        "explain_scheme", "text_task", "react", "explain_text", "translate", "write_reply"}


def effect(tool: str) -> str:
    """converse | read | act. Anything not listed (entries, bills, stock, documents, tasks,
    reminders, skills, new tools) acts: it saves, changes or makes something."""
    if tool in CONVERSE:
        return "converse"
    if tool in READ:
        return "read"
    return "act"


def review(plan, said: str) -> tuple[list[tuple[str, dict]], bool]:
    """The steps to run for this plan, and whether the planner was overruled. A conversation
    (by the model's own label, or by the words alone) only ever gets a conversational reply."""
    steps = [(plan.tool, plan.args if isinstance(plan.args, dict) else {})]
    steps += [(str(s["tool"]), s.get("args") if isinstance(s.get("args"), dict) else {}) for s in plan.then]
    chatty = plan.kind == "conversation" or rules.is_pure_small_talk(said)
    if chatty:
        kept = [s for s in steps if effect(s[0]) == "converse"]
        if kept:
            return kept[:1], len(kept) != len(steps)
        return [("answer", {})], True
    # Drop exact repeats; reads and conversation before actions ("balance batao aur 5 kilo likho").
    seen, uniq = set(), []
    for s in steps:
        key = (s[0], json.dumps(s[1], sort_keys=True, ensure_ascii=False, default=str))
        if key not in seen:
            seen.add(key)
            uniq.append(s)
    uniq.sort(key=lambda s: effect(s[0]) == "act")
    return uniq[:3], False


def merge(first: Out, nxt: Out) -> Out:
    """Two step results → one answer: both spoken, the earlier one kept as a line of the card."""
    nxt.speak_text = " ".join(t for t in (first.speak_text, nxt.speak_text) if t) or None
    prev = []
    if first.card and first.card.get("title"):
        prev.append({"label": first.card["title"], "value": first.card.get("value") or ""})
    if first.card:
        prev += list(first.card.get("lines") or [])
    if prev:
        card = dict(nxt.card or {"title": nxt.speak_text or ""})
        card["lines"] = prev + list(card.get("lines") or [])
        nxt.card = card
    ids = {a.get("id") for a in nxt.actions}
    nxt.actions = [a for a in first.actions if a.get("id") not in ids] + nxt.actions
    nxt.entries = first.entries + nxt.entries
    nxt.document = nxt.document or first.document
    nxt.chime = nxt.chime or first.chime
    if first.output_mode == "type" and nxt.output_mode != "followup":
        nxt.output_mode, nxt.type_text = "type", first.type_text
    nxt.ok = nxt.ok and first.ok
    return nxt


FAILED = {"hi": "माफ़ कीजिए, ये काम अभी नहीं हो पाया। एक बार फिर बोलिए।",
          "mr": "माफ करा, हे काम आत्ता झाले नाही. पुन्हा एकदा सांगा.",
          "en": "Sorry, I couldn't do that just now. Please try once more."}


async def run_step(c: C, dispatch, tool: str, args: dict, text: str, lang: str) -> Out:
    """One step, with recovery: a user-facing SheetError is said as it is; any other failure
    rolls the database back and becomes a polite line (the turn and the session survive).
    AI errors still propagate: the orchestrator answers those with "AI busy"."""
    try:
        return await dispatch(c, tool, args, text, lang)
    except (gemini.AiKeyNotSet, gemini.GeminiError):
        raise
    except sheets.SheetError as e:
        msg = str(e)
        return Out(tool, speak_text=msg, card={"title": msg, "tone": "alert"}, ok=False)
    except Exception as e:
        log.exception("tool %s failed", tool)  # the tool name only, never the owner's words
        if isinstance(e, SQLAlchemyError):
            # A failed statement poisons the session: roll back, then reload the business the
            # rest of the turn (session save, conversation log) still reads.
            await c.db.rollback()
            await c.db.refresh(c.biz)
        msg = word(FAILED, c.lang)
        return Out("tool_failed", speak_text=msg, card={"title": msg, "tone": "alert"}, reopen_mic=6, ok=False)


async def run_plan(c: C, plan, text: str, dispatch) -> Out:
    steps, overruled = review(plan, text)
    if overruled:
        log.info("brain overruled: kind=%s tool=%s -> %s", plan.kind or "-", plan.tool, steps[0][0])
    out: Out | None = None
    for tool, args in steps:
        if out is not None and (c.session.get("pending") or not out.ok):
            break  # a question is open (or a step failed): the rest waits for the owner
        if tool == "answer" and not (args.get("text") or "").strip():
            nxt = chat_reply(c, text, plan.reply_language)
        else:
            nxt = await run_step(c, dispatch, tool, args, text, plan.reply_language)
        out = nxt if out is None else merge(out, nxt)
    lead = plan.say
    if lead and out.output_mode != "type" and effect(steps[0][0]) != "converse" and not re.search(r"\d", lead):
        out.speak_text = f"{lead} {out.speak_text or ''}".strip()
    return out


# ── conversation without the model ────────────────────────────────────────────────────────
CHAT = {
    "thanks": {"hi": "आपका स्वागत है! और कुछ मदद करूँ?", "mr": "आपले स्वागत आहे! अजून काही मदत करू?",
               "en": "You're welcome! Anything else I can help with?"},
    "how": {"hi": "मैं बढ़िया हूँ, पूछने के लिए धन्यवाद! बताइए, आज क्या मदद करूँ?",
            "mr": "मी मस्त आहे, विचारल्याबद्दल धन्यवाद! सांगा, आज काय मदत करू?",
            "en": "I'm doing well, thanks for asking! How can I help you today?"},
    "morning": {"hi": "सुप्रभात! बताइए, आज क्या मदद करूँ?", "mr": "सुप्रभात! सांगा, आज काय मदत करू?",
                "en": "Good morning! How can I help you today?"},
    "afternoon": {"hi": "नमस्ते! बताइए, क्या मदद करूँ?", "mr": "नमस्कार! सांगा, काय मदत करू?",
                  "en": "Good afternoon! How can I help?"},
    "evening": {"hi": "शुभ संध्या! बताइए, क्या मदद करूँ?", "mr": "शुभ संध्याकाळ! सांगा, काय मदत करू?",
                "en": "Good evening! How can I help?"},
    "night": {"hi": "शुभ रात्रि! कल मिलते हैं।", "mr": "शुभ रात्री! उद्या भेटू.", "en": "Good night! See you tomorrow."},
    "bye": {"hi": "ठीक है, फिर मिलते हैं!", "mr": "ठीक आहे, पुन्हा भेटू!", "en": "Okay, see you soon!"},
    "ok": {"hi": "ठीक है।", "mr": "ठीक आहे.", "en": "Okay."},
    "praise": {"hi": "धन्यवाद! और कुछ?", "mr": "धन्यवाद! अजून काही?", "en": "Thank you! Anything else?"},
    "hello": {"hi": "नमस्ते! बताइए, क्या मदद करूँ?", "mr": "नमस्कार! सांगा, काय मदत करू?",
              "en": "Hello! How can I help you today?"},
}
_CHAT_KIND = [
    ("thanks", ["thank", "thanks", "thx", "dhanyavad", "shukriya", "धन्यवाद", "शुक्रिया", "abhaar", "आभार"]),
    ("how", ["how are you", "kaise ho", "kaise hain", "aap kaise", "kya haal", "कैसे हो", "कैसे हैं", "क्या हाल",
             "kasa aahes", "kase aahat", "कसा आहेस", "कसे आहात", "कसं काय"]),
    ("night", ["good night", "shubh ratri", "शुभ रात्रि"]),
    ("morning", ["good morning", "suprabhat", "shubh prabhat", "सुप्रभात", "शुभ प्रभात"]),
    ("afternoon", ["good afternoon"]),
    ("evening", ["good evening"]),
    ("bye", ["bye", "goodbye", "see you", "alvida"]),
    ("praise", ["great", "nice", "awesome", "bahut accha", "बहुत अच्छा", "छान", "mast"]),
    ("ok", ["ok", "okay", "theek hai", "ठीक है"]),
]
# Words that say an ASCII sentence is Hinglish / Marathi in Latin script, not English.
_INDIC_LATIN = {"kaise", "kaisa", "ho", "hai", "hain", "ji", "namaste", "namaskar", "kya", "aap", "tum", "shukriya",
                "dhanyavad", "haal", "theek", "bhai", "ram", "suprabhat", "shubh", "kasa", "aahes", "aahat", "mast",
                "bahut", "accha", "abhaar", "alvida", "yaar"}


def spoken_lang(c: C, text: str) -> str:
    """English when the owner plainly spoke English ("Hey, good morning!"), else their language."""
    words = set(re.findall(r"[a-z']+", text.lower()))
    if text.isascii() and words and not (words & _INDIC_LATIN):
        return "en"
    return c.lang


def chat_reply(c: C, text: str, lang: str = "") -> Out:
    """A natural reply to a greeting, thanks or "how are you" — no model, no business question."""
    low = text.lower()
    lang = lang if lang and lang != c.lang else spoken_lang(c, text)
    if rules.asks_for_help(text):
        return capabilities(c, lang)
    kind = next((k for k, words in _CHAT_KIND if rules.has_phrase(low, words)), "hello")
    msg = word(CHAT[kind], lang)
    return Out("answer", speak_text=msg, card={"title": msg}, reopen_mic=0 if kind in ("bye", "night", "ok") else 6,
               speak_lang=lang if lang != c.lang else None)


CAP = {
    "intro": {"hi": "मैं आपका बिज़नेस सहायक हूँ। मैं ये कर सकता हूँ:", "mr": "मी तुमचा व्यवसाय सहाय्यक आहे. मी हे करू शकतो:",
              "en": "I'm your business assistant. I can:"},
    "ask": {"hi": "बताइए, क्या करूँ?", "mr": "सांगा, काय करू?", "en": "What would you like to do?"},
    "entries": {"hi": "बोलकर एंट्री लिखना ({regs})", "mr": "बोलून नोंद लिहिणे ({regs})", "en": "write entries by voice ({regs})"},
    "dues": {"hi": "किसका कितना बाकी है बताना", "mr": "कोणाचे किती बाकी आहे ते सांगणे", "en": "tell who owes you and how much"},
    "bills": {"hi": "बिल, कोटेशन और स्टेटमेंट बनाना", "mr": "बिल, कोटेशन आणि स्टेटमेंट बनवणे",
              "en": "make bills, quotations and statements"},
    "stock": {"hi": "स्टॉक देखना और सुधारना", "mr": "स्टॉक पाहणे आणि दुरुस्त करणे", "en": "check and correct stock"},
    "screen": {"hi": "स्क्रीन का मैसेज पढ़ना, समझाना और जवाब लिखना", "mr": "स्क्रीनवरचा मेसेज वाचणे, समजावणे आणि उत्तर लिहिणे",
               "en": "read, explain and reply to messages on your screen"},
    "insight": {"hi": "बिज़नेस कैसा चल रहा है और आगे क्या करें, बताना", "mr": "व्यवसाय कसा चालला आहे आणि पुढे काय करावे ते सांगणे",
                "en": "show how the business is doing and what to do next"},
    "tasks": {"hi": "याद दिलाने वाले काम लिखना", "mr": "आठवणीची कामे लिहून ठेवणे", "en": "keep reminders and to-dos"},
}


def capabilities(c: C, lang: str = "") -> Out:
    """What SpeakBook can do for THIS business (its registers and modules decide the list)."""
    lang = lang or c.lang
    regs = [title_in(r.spec.get("title") or r.key, lang) for r in c.regs if r.kind not in ("rate",)][:4]
    keys = ["entries"] + (["dues"] if c.kinds("ledger") else []) + ["bills"] + \
        (["stock"] if c.kinds("quantity") else []) + ["screen", "insight", "tasks"]
    items = [word(CAP[k], lang).format(regs=", ".join(regs)) if k == "entries" else word(CAP[k], lang) for k in keys]
    if not regs:
        items[0] = re.sub(r"\s*\(\)", "", items[0])
    speak = f"{word(CAP['intro'], lang)} {', '.join(items[:5])}. {word(CAP['ask'], lang)}"
    return Out("capabilities", speak_text=speak,
               card={"title": word(CAP["intro"], lang), "lines": [{"label": i, "value": ""} for i in items]},
               reopen_mic=6, speak_lang=lang if lang != c.lang else None)


# ── business insight (Intelligence agent) ─────────────────────────────────────────────────
NO_DATA = {"hi": "अभी किताब में इतना हिसाब नहीं है कि रुझान दिखे। बिक्री लिखते रहिए, फिर बताऊँगा क्या बदल रहा है।",
           "mr": "अजून पुरेसा हिशोब नाही की कल दिसेल. विक्री लिहीत रहा, मग काय बदलत आहे ते सांगेन.",
           "en": "There isn't enough in the books yet to see a trend. Keep recording sales and I'll tell you what is changing."}


async def business_insight(c: C, question: str, period: str) -> Out:
    """'Sales kam ho rahi hai', 'I am losing money on some products': the BI agent's analysis
    (pure analytics over the books), spoken briefly with the top findings on the card."""
    from app.agents.base import AgentContext, AgentRequest
    from app.agents.intelligence import IntelligenceAgent, plain_summary

    ctx = AgentContext(c.db, c.biz, c.user_id)
    ctx._c = c
    period = period if period in ("week", "month", "quarter") else "month"
    res = await IntelligenceAgent().handle(ctx, AgentRequest(text=question, intent="bi.ask", payload={"period": period},
                                                             source="voice"))
    data = res.data or {}
    if not data.get("has_data"):
        msg = word(NO_DATA, c.lang)
        return Out("business_insight", speak_text=msg, card={"title": msg}, reopen_mic=6)
    found = data.get("insights") or [{"title": r.get("title"), "detail": r.get("detail")}
                                     for r in data.get("recommendations") or []]
    summary = (res.speak_text or "").strip()
    facts = json.dumps({k: data.get(k) for k in ("kpis", "insights", "pillars", "recommendations", "score")},
                       ensure_ascii=False, default=str)
    if any(n not in facts and n.replace(",", "") not in facts for n in re.findall(r"\d[\d,]*(?:\.\d+)?", summary)):
        summary = plain_summary(data) if "insights" in data else (data.get("summary") or "")  # rule 1
    lines = [{"label": str(i.get("title") or ""), "value": str(i.get("detail") or "")} for i in found[:4] if i.get("title")]
    return Out("business_insight", speak_text=summary or word(NO_DATA, c.lang),
               card={"title": summary or word(NO_DATA, c.lang), "lines": lines}, reopen_mic=6)


# ── owner to-dos ──────────────────────────────────────────────────────────────────────────
TODO_W = ["remind me", "mujhe yaad", "yaad dilana", "yaad dila dena", "मुझे याद", "याद दिलाना", "याद दिला देना",
          "मला आठवण", "आठवण करून दे", "to-do", "todo", "add a task", "task add", "kaam likh"]
WHEN = {"today": {"hi": "आज", "mr": "आज", "en": "today"}, "tomorrow": {"hi": "कल", "mr": "उद्या", "en": "tomorrow"},
        "day_after": {"hi": "परसों", "mr": "परवा", "en": "the day after tomorrow"}}
TASK_T = {"added": {"hi": "आपकी काम की सूची में जोड़ दिया: {title}{when}।",
                    "mr": "तुमच्या कामाच्या यादीत टाकले: {title}{when}.",
                    "en": "Added to your to-do list: {title}{when}."},
          "what": {"hi": "किस बात की याद दिलाऊँ?", "mr": "कशाची आठवण करून देऊ?", "en": "What should I remind you about?"}}


def wants_todo(text: str) -> bool:
    return rules.has_phrase(text.lower(), TODO_W)


def due_from(text: str) -> tuple[str, str]:
    """(ISO date, label key or weekday) read from the owner's words — the model never sets dates."""
    low = text.lower()
    today = calc.now_ist().date()
    if rules.has_phrase(low, ["day after tomorrow", "parso", "परसों", "परवा"]):
        return (today + timedelta(days=2)).isoformat(), "day_after"
    if rules.has_phrase(low, ["tomorrow", "kal", "कल", "udya", "उद्या"]):
        return (today + timedelta(days=1)).isoformat(), "tomorrow"
    if rules.has_phrase(low, ["today", "aaj", "आज", "tonight", "aaj raat"]):
        return today.isoformat(), "today"
    from app.services.finance import WEEKDAYS
    for name, wd in WEEKDAYS.items():
        if rules.has_phrase(low, [name]):
            return (today + timedelta(days=(wd - today.weekday()) % 7 or 7)).isoformat(), name
    return "", ""


_TODO_STRIP = re.compile(r"^(?:please\s+|pls\s+|hey\s+)?(?:can you\s+)?(?:remind me\s+(?:to\s+|about\s+)?|add a task\s+(?:to\s+)?)",
                         re.IGNORECASE)


_DAY_WORDS = ["day after tomorrow", "tomorrow", "today", "tonight", "kal", "parso", "aaj", "कल", "परसों", "आज", "उद्या",
              "परवा"]
_REMIND_WORDS = ["mujhe yaad dila dena", "mujhe yaad dilana", "yaad dila dena", "yaad dilana", "मुझे याद दिला देना",
                 "मुझे याद दिलाना", "याद दिला देना", "याद दिलाना", "मला आठवण करून दे"]


def _strip_words(t: str, words: list[str]) -> str:
    for w in words:
        t = re.sub(rf"(?<![\wऀ-ॿ]){re.escape(w)}(?![\wऀ-ॿ])", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+(?:on|by|for)\s*$", "", " ".join(t.split()), flags=re.IGNORECASE)
    return t.strip(" ,.।")


def todo_title(text: str) -> str:
    """Without AI: the owner's words minus 'remind me to' / 'yaad dilana' and the day word."""
    return _strip_words(_TODO_STRIP.sub("", text.strip()), _REMIND_WORDS + _DAY_WORDS)


async def add_task(c: C, title: str, said: str, lang: str = "") -> Out:
    """'Remind me to call the supplier tomorrow' → a to-do for the owner (a Task, `proposed` like
    every task; nothing is sent to anyone). The day comes from the owner's words, so it is not
    repeated in the title."""
    lang = lang or c.lang
    title = _strip_words(" ".join(str(title or "").split()), _DAY_WORDS)[:200]
    if not title:
        return tools.followup(c, "ask_task", word(TASK_T["what"], lang), [])
    due, key = due_from(said)
    tk = Task(business_id=c.biz.id, title=title, detail="", action="manual",
              payload_json={"due": due, "source": "voice"})
    c.db.add(tk)
    await c.db.commit()
    label = word(WHEN[key], lang) if key in WHEN else (key.title() if key else "")
    when = f" ({label})" if label else ""
    msg = word(TASK_T["added"], lang).format(title=title, when=when)
    return Out("task_added", speak_text=msg, card={"title": msg, "task_id": tk.id, "due": due},
               speak_lang=lang if lang != c.lang else None)
