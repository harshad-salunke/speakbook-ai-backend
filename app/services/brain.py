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
from app.services import calc, gemini, prompts, store
from app.services.lang import all_packs, pack
from app.services.turnctx import C

log = logging.getLogger("speakbook")
settings = get_settings()

# The planner prompt lives in backend/prompts/planner/ and is assembled per business by
# services/prompts.py (PLAN U3): intro.md + tools_core.md + tools_finale.md + rules.md.
TOOLS_DOC = prompts.read("tools_core.md")

RULES = prompts.read("rules.md")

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


def _in_language_script(text: str, lang: str) -> bool:
    """False when text is clearly in another script than its language's (a mixed-script slip)."""
    from app.services.lang import SCRIPT_SIBLINGS, script_language

    if not text:
        return True
    spoken = script_language(text)
    letters = [ch for ch in text if ch.isalpha()]
    import unicodedata

    # Latin letters (names like "Ramesh", "UPI") may sit in any language; two non-Latin scripts = a slip
    mixed = len({unicodedata.name(ch, "X").split(" ")[0] for ch in letters} - {"LATIN"}) > 1
    if spoken is None:
        return not mixed or all(ch.isascii() for ch in letters)
    return lang in SCRIPT_SIBLINGS.get(spoken, {spoken}) and not mixed


# "Hindi" and "English" as other scripts write them: "இந்தியில் சொல்லு" asks for Hindi in Tamil.
ASKED_LANGUAGE_WORDS = ("english", "angrezi", "अंग्रेज़ी", "अंग्रेजी", "इंग्लिश", "hindi", "इंग्रजी",
                        "இந்தி", "ஆங்கில", "హిందీ", "ఇంగ్లీష్", "ఆంగ్ల", "ಹಿಂದಿ", "ಇಂಗ್ಲಿಷ್", "ഹിന്ദി", "ഇംഗ്ലീഷ്",
                        "હિન્દી", "અંગ્રેજી", "ਹਿੰਦੀ", "ਅੰਗਰੇਜ਼ੀ", "হিন্দি", "ইংরেজি", "ହିନ୍ଦୀ", "ଇଂରାଜୀ",
                        "ہندی", "انگریزی", "मराठी", "मराठीत")


def sticky_language_fix(said: str, lang: str, history: list[dict]) -> str:
    """Live eval (D44): after a Telugu turn, a Tamil question was answered in Telugu (the planner kept the
    last reply's language). When the owner's words are clearly in one script's language and the planner
    only repeated the previous reply's language, answer in the language just spoken. An explicit request
    ("Hindi mein batao", in any script) still wins: then the planner's language is not the previous one."""
    from app.services.lang import SCRIPT_SIBLINGS, all_packs, script_language

    spoken = script_language(said)
    if not spoken or lang in SCRIPT_SIBLINGS.get(spoken, {spoken}):
        return lang
    low = (said or "").lower()
    names = {str(p.get(k) or "").lower() for p in all_packs() for k in ("name", "native")} - {""}
    if any(n in low for n in names) or any(w in low for w in ASKED_LANGUAGE_WORDS):
        return lang  # the owner named a language ("Hindi vich dasso"): the planner's choice stands
    return spoken  # spoken in a clear script, no other language asked for: answer in it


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
    # Base + only the tools this business can use + rules (services/prompts.py, PLAN U3).
    system, prompt_version = prompts.planner_system(c)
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
    lang = sticky_language_fix(said, lang, c.session.get("history", []))
    args = data.get("args") if isinstance(data.get("args"), dict) else {}
    kind = str(data.get("kind") or "").strip().lower()
    then = [s for s in (data.get("then") or []) if isinstance(s, dict) and s.get("tool")][:2] \
        if isinstance(data.get("then"), list) else []
    say_text = str(data.get("say") or "").strip()[:160]
    if str(data["tool"]) == "answer" or not _in_language_script(say_text, lang):
        say_text = ""  # the answer already greets; a lead-in that slipped into another script is dropped
    p = Plan(tool=str(data["tool"]), args=args, reply_language=lang,
             understood=str(data.get("understood") or ""), kind=kind if kind in KINDS else "",
             say=say_text, then=then)
    # The plan (tool names, kinds) is logged; the owner's words are not (privacy rule 5).
    log.info("brain: kind=%s tool=%s then=%s (%s) prompt=%s", p.kind or "-", p.tool, [s["tool"] for s in p.then],
             p.reply_language, prompt_version)
    return p


def lang_name(code: str) -> str:
    return pack(code).name
