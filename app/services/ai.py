"""Language features on Gemini. Gemini only writes words; it never produces a number that is
shown or saved (numbers come from calc and are passed in as facts).
"""

import json
import logging
from collections import OrderedDict

from app.services import gemini
from app.services.lang import pack
from app.services.messages import base_lang

log = logging.getLogger("speakbook")

STYLE = (
    "You are SpeakBook, a voice assistant for small Indian businesses. Be brief: one or two short "
    "sentences, numbers first, no greetings, no markdown. Never invent amounts; use only numbers "
    "given to you as FACTS."
)

_cache: OrderedDict[tuple[str, str], str] = OrderedDict()


def _lang_name(code: str) -> str:
    p = pack(code)
    return f"{p.name} ({p.native}, {p.script} script)"


async def localize(text: str, lang: str, force: bool = False) -> str:
    """Translate a built-in Hindi/English line into an owner language that has no template
    (force=True: into any language the owner asked to hear). Cached; falls back to the original
    text when AI is off or fails."""
    if not text or (base_lang(lang) == lang and not force):
        return text
    key = (lang, text)
    if key in _cache:
        return _cache[key]
    try:
        out = await gemini.text(
            "Translate the user's line for a shopkeeper. Keep numbers, ₹ amounts, names and "
            "emoji exactly. Output only the translation.",
            f"Target language: {_lang_name(lang)}\nLine: {text}", max_tokens=300, temperature=0.1)
    except gemini.GeminiError:
        return text
    _cache[key] = out or text
    if len(_cache) > 2000:
        _cache.popitem(last=False)
    return _cache[key]


async def explain(message: str, owner_lang: str) -> str:
    return await gemini.text(
        STYLE + " Explain what the message says and what the sender wants, in plain words a "
                "shopkeeper understands.",
        f"Explain in {_lang_name(owner_lang)}.\nMessage:\n{message[:4000]}", max_tokens=300)


async def write_reply(instruction: str, incoming: str, recipient_lang: str, owner_name: str,
                      business_name: str, facts: dict | None = None, chat_name: str = "",
                      box_text: str = "") -> str:
    """Turn what the owner said ("Haan, 1,800 carton, Friday tak bhej denge") into a polished
    reply in the recipient's language, ready to type into the chat."""
    lang = "English" if recipient_lang == "en" else _lang_name(recipient_lang)
    if recipient_lang in ("hi_latn", "mr_latn"):
        lang = ("Hindi" if recipient_lang.startswith("hi") else "Marathi") + " written in Latin script (WhatsApp style)"
    prompt = (
        f"Write the reply the business owner wants to send, in {lang}. Polite, clear, short, "
        f"like a real WhatsApp message from a small business. Output only the message text.\n"
        f"Owner: {owner_name or '-'} · Business: {business_name or '-'} · Recipient: {chat_name or '-'}\n"
        f"FACTS (only these numbers may appear): {json.dumps(facts or {}, ensure_ascii=False)}\n"
        f"Message they received:\n{incoming[:2000] or '(none)'}\n"
    )
    if box_text:
        prompt += (
            f"Text now in the owner's message box:\n{box_text[:3000]}\n"
            "This box text is EITHER the owner's rough draft (then rewrite it into the final message, "
            "keeping its meaning) OR a message from someone else that the owner pasted (then write the "
            "owner's reply to it). Decide which from the wording. Keep the box text's language and "
            "script (Hinglish stays Hinglish) unless the owner asks for another language.\n"
            "Never invent dates, times, prices or promises the owner did not state: if the reply needs "
            "one, keep that part general (e.g. 'main aapko jaldi bata dunga').\n"
        )
    prompt += f"What the owner said they want:\n{instruction or '(nothing - just produce the final message)'}"
    system = ("You draft business messages for a small shop owner. No markdown. HARD RULE: you know nothing "
              "about their orders, stock or schedule except what is written below. Never state a date, day, "
              "time, price, quantity or promise that does not appear in the owner's words or FACTS; when the "
              "customer asks for one and the owner gave none, acknowledge politely and say they will confirm "
              "shortly.")
    return await gemini.text(system, prompt, max_tokens=400, temperature=0.2)


async def translate(text: str, target: str) -> str:
    return await gemini.text("Translate faithfully. Keep numbers, names and emoji. Output only the translation.",
                             f"Target: {'English' if target == 'en' else _lang_name(target)}\n\n{text[:4000]}",
                             max_tokens=800, temperature=0.1)


async def summarize(text: str, owner_lang: str) -> str:
    return await gemini.text(STYLE, f"Summarize in {_lang_name(owner_lang)} in at most 2 sentences:\n{text[:5000]}",
                             max_tokens=250)


async def run_prompt(template: str, inputs: dict, out_lang: str) -> str:
    prompt = template
    for k, v in inputs.items():
        prompt = prompt.replace("{" + k + "}", str(v or ""))
    return await gemini.text(
        "You run a small reusable business 'skill'. Output only the final text, no markdown.",
        f"Write in {'English' if out_lang == 'en' else _lang_name(out_lang)}.\n{prompt}", max_tokens=400)


SKILL_SCHEMA = (
    '{"name": short 1-2 word name, "icon": one of [bolt, favorite, notifications_active, receipt, '
    'local_shipping, check_circle, event, translate, edit_note, campaign, thumb_up], '
    '"triggers": [phrases the owner may say], "output": "type"|"speak", '
    '"prompt": instruction template that may use {name} (chat name), {input} (message on screen), '
    '{owner} and {business}, "sample": one example output}'
)


async def draft_skill(description: str, owner_lang: str) -> dict:
    data = await gemini.json_call(
        "You turn a shop owner's spoken description into a reusable skill recipe. Return JSON only.",
        f"Owner's language: {_lang_name(owner_lang)}. Name and sample in that language "
        f"(messages to customers may be romanized like WhatsApp).\nSchema: {SKILL_SCHEMA}\n"
        f"Description: {description}")
    if not isinstance(data, dict) or not data.get("name"):
        raise gemini.GeminiError("bad skill draft")
    return data


async def custom_profile(business: str, daily_words: str, owner_lang: str) -> dict:
    """Registers for a business type the rules do not know ("Main photographer hoon")."""
    data = await gemini.json_call(
        "You design a simple notebook app for an Indian small business. Return JSON only.",
        "Return {\"title\": {\"en\",\"hi\",\"mr\"}, \"registers\": [{\"key\": snake_case, \"kind\": "
        "\"ledger\"|\"money\"|\"quantity\"|\"attendance\", \"title\": {\"en\",\"hi\",\"mr\"}, \"words\": [spoken "
        "trigger words in Hindi/Marathi/English, Latin and Devanagari], \"icon\": a Material icon name}], "
        "\"examples\": {\"hi\": [3 example sentences]}}. 2 to 5 registers. A 'ledger' tracks money a "
        "person owes. Business: " + business + "\nWhat they write daily: " + (daily_words or "-") +
        f"\nOwner language: {_lang_name(owner_lang)}")
    if not isinstance(data, dict) or not data.get("registers"):
        raise gemini.GeminiError("bad profile")
    return data


async def notebook_rows(image: bytes, mime: str, persona: str, register_titles: list[str]) -> list[dict]:
    data = await gemini.vision_json(
        "You read handwritten Indian shop notebooks (khata) in any Indian script or English.",
        "Extract every row. Return JSON {\"rows\": [{\"name\": person or item, \"amount\": number or null, "
        "\"values\": {other fields like qty, unit, chest, waist, litres, fat}, \"register\": best matching "
        f"register from {register_titles}, \"confidence\": 0..1, \"raw\": the row as written}}]}}. Business type: "
        f"{persona}. Use confidence < 0.7 for any row you are not sure about.",
        image, mime)
    rows = data.get("rows") if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else []


async def parse_onboarding(field: str, text: str) -> dict:
    return await gemini.json_call(
        "Extract onboarding details from what an Indian small business owner said. Return JSON only.",
        f"Field: {field}. Return {{\"name\": person name or null, \"business_name\": or null, \"business_type\": "
        f"one of [kirana, tailor, contractor, dairy, salon, tuition, medical, household, custom] or null, "
        f"\"city\": or null, \"district\": or null, \"state\": or null}}.\nSaid: {text}")


async def translate_ui(strings: dict[str, str], lang: str) -> dict[str, str]:
    data = await gemini.json_call(
        "You localize a mobile app for Indian shopkeepers. Short, everyday words, not formal.",
        f"Translate the JSON values into {_lang_name(lang)}. Keep keys, placeholders like {{name}} and "
        f"emoji unchanged. Return the same JSON object.\n{json.dumps(strings, ensure_ascii=False)}",
        max_tokens=8000)
    return {k: str(v) for k, v in data.items()} if isinstance(data, dict) else {}


# ── Orchestrator fallback: Gemini picks the tool ──────────────────────────────────────────
TOOLS = [
    {"name": "add_entries", "description": "Log one or more register entries the owner described.",
     "parameters": {"type": "object", "properties": {"entries": {"type": "array", "items": {
         "type": "object", "properties": {
             "register": {"type": "string", "description": "register key"},
             "person": {"type": "string"}, "amount": {"type": "number"},
             "flow": {"type": "string", "enum": ["credit", "in", "out", "none"],
                      "description": "credit=person took on credit, in=person paid us, out=we paid person"},
             "values": {"type": "object", "description": "other fields, e.g. item, qty, unit, chest, litres, status"},
         }, "required": ["register"]}}}, "required": ["entries"]}},
    {"name": "get_balance", "description": "How much a person owes or is owed.",
     "parameters": {"type": "object", "properties": {"person": {"type": "string"}}, "required": ["person"]}},
    {"name": "get_totals", "description": "Total of a register over a period.",
     "parameters": {"type": "object", "properties": {
         "register": {"type": "string"}, "period": {"type": "string", "enum": ["today", "yesterday", "week", "month", "all"]}},
         "required": ["register"]}},
    {"name": "make_bill", "description": "Make a bill for a person from spoken items.",
     "parameters": {"type": "object", "properties": {
         "person": {"type": "string"}, "paid": {"type": "number"},
         "items": {"type": "array", "items": {"type": "object", "properties": {
             "name": {"type": "string"}, "qty": {"type": "number"}, "unit": {"type": "string"},
             "price": {"type": "number"}}}}}, "required": ["items"]}},
    {"name": "make_report_pdf", "description": "Statement / report PDF for a person or register.",
     "parameters": {"type": "object", "properties": {
         "type": {"type": "string", "enum": ["statement", "labour_bill"]}, "person": {"type": "string"},
         "period": {"type": "string"}}}},
    {"name": "write_reply", "description": "Draft a reply to type into the open chat, from what the owner said.",
     "parameters": {"type": "object", "properties": {"instruction": {"type": "string"},
                                                    "needs_balance_of": {"type": "string"}}, "required": ["instruction"]}},
    {"name": "explain_text", "description": "Explain the message on screen in the owner's language.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "translate", "description": "Translate the message on screen.",
     "parameters": {"type": "object", "properties": {"target": {"type": "string", "description": "en or owner"}}}},
    {"name": "run_skill", "description": "Run one of the owner's skills by key.",
     "parameters": {"type": "object", "properties": {"skill": {"type": "string"}}, "required": ["skill"]}},
    {"name": "ask_followup", "description": "Ask one short question when a needed detail is missing.",
     "parameters": {"type": "object", "properties": {"question": {"type": "string"},
                                                    "options": {"type": "array", "items": {"type": "string"}}},
                    "required": ["question"]}},
    {"name": "undo_last", "description": "Remove the last saved entry.", "parameters": {"type": "object", "properties": {}}},
    {"name": "update_profile", "description": "Add or remove a register.",
     "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["add_register", "remove_register"]},
                                                    "name": {"type": "string"}}, "required": ["action", "name"]}},
    {"name": "answer", "description": "Answer a general question that needs no business data.",
     "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
]


async def choose_tool(transcript: str, profile_summary: dict, context: dict, history: list[dict],
                      owner_langs: list[str]) -> tuple[str, dict]:
    system = (
        STYLE + " Pick exactly ONE tool for the owner's request. The owner speaks Hindi, Marathi, "
        "English or a mix. 'iska/iski/this' means the person in the open chat. Use register keys from the "
        "profile. When writing text in 'answer' or 'ask_followup', use the owner's primary language "
        f"({_lang_name(owner_langs[0] if owner_langs else 'hi')})."
    )
    ctx = {k: context.get(k) for k in ("app", "app_type", "chat_title", "box_text", "selected_text", "clipboard")
           if context.get(k)}
    prompt = (
        f"PROFILE: {json.dumps(profile_summary, ensure_ascii=False)}\n"
        f"SCREEN: {json.dumps(ctx, ensure_ascii=False)[:2500]}\n"
        f"RECENT TURNS: {json.dumps(history[-5:], ensure_ascii=False)[:1500]}\n"
        f"OWNER SAID: {transcript}"
    )
    content = await gemini.generate(system, [{"role": "user", "parts": [{"text": prompt}]}], tools=TOOLS,
                                    max_tokens=600, timeout=12.0)
    call = gemini.extract_function_call(content)
    if call:
        return call
    txt = gemini.extract_text(content).strip()
    return "answer", {"text": txt}
