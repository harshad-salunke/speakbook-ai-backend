"""ReAct agent: multi-step reasoning for one voice request (Reason → Act → Observe, repeated).

The planner (brain.py) picks ONE tool per turn. Some requests need several: a customer's order
arrives on WhatsApp and the owner says "isko Hindi mein batao, aur stock hai kya?". That means
read the message → understand it → check every item's stock → answer, and draft a reply.

Here Gemini thinks one step at a time and may only call READ-ONLY tools; our code runs each tool
and returns an observation. Rules that hold (CLAUDE.md):
  1. No model-generated numbers: every number in the final answer must appear in an observation,
     on the screen or in the owner's words. Otherwise the answer is rebuilt from the
     observations with fixed templates.
  3. Nothing is sent, and tools only read. After a stock check the owner is ASKED whether to
     log the order ("haan" saves it, save_order); nothing is saved without that answer. A reply draft is offered with
     Type / Copy / WhatsApp actions for the owner to send.
  4. Works without AI: offline_order_check() does the same order → stock check with rules.
  5. Privacy: only tool names are logged, never text.
"""

import difflib
import json
import logging
import re
from dataclasses import dataclass, field

from app.services import brain, calc, gemini, store, tools, turnctx
from app.services.lang import all_packs
from app.services.messages import base_lang, say
from app.services.numbers import UNIT_WORDS, fmt_num, numbers_in, tokenize
from app.services.skills_engine import source_text
from app.services.turnctx import C, Out

log = logging.getLogger("speakbook")

MAX_STEPS = 5
ITEM_MATCH = 0.8

TOOLS_DOC = """
READ-ONLY TOOLS (one per step):
- read_screen {source}       source: message (last message in the open chat) | selected | box
                             (the owner's message box) | clipboard | last_answer. Returns the text.
- check_stock {items:[{name, qty, unit}]}
                             For each item a customer asked for: what is in stock and whether it is
                             enough. qty/unit only if written in the text (else null).
- stock_list {}              Every stock item with its quantity and whether it is low.
- get_balance {person}       How much a person owes us (positive) or we owe them (negative).
- find_person {name}         Saved people whose name matches.
- finish {speak, reply, reply_language}
    speak = what to SAY to the owner, in reply_language: what the text says / wants, and what you
    found (stock, balance). Short, spoken style, no markdown.
    reply = OPTIONAL draft message for the owner to send to the customer (in the customer's
    language and script), or "" if the owner did not ask for a reply. It is never sent by itself.
"""

RULES = """
HOW TO WORK:
- Think step by step. Each step: {"thought": short English, "action": tool name, "args": {...}}.
- Look before answering: read the text first, then check stock / balance for what it mentions.
- Every number you write in speak or reply MUST appear in an observation or in the text you read.
  Never invent prices, quantities, dates or promises. If something is unknown, say so.
- Finish as soon as you can answer. Return ONLY the JSON object.
"""

REPLY_TEMPLATES = {
    "en": {"hello": "Hi{name}, ", "enough": "{item} {want}: available", "available": "{item}: available",
           "short": "{item}: only {have} available right now", "out": "{item}: not available right now",
           "unknown": "{item}: I'll confirm shortly", "ask": " Shall I go ahead?"},
    "hi_latn": {"hello": "Namaste{name}, ", "enough": "{item} {want}: available hai",
                "available": "{item}: available hai", "short": "{item}: abhi sirf {have} hai",
                "out": "{item}: abhi available nahi hai", "unknown": "{item}: confirm karke batata hoon",
                "ask": " Bhej doon?"},
    "mr_latn": {"hello": "Namaskar{name}, ", "enough": "{item} {want}: available aahe",
                "available": "{item}: available aahe", "short": "{item}: sadhya fakt {have} aahe",
                "out": "{item}: sadhya available nahi", "unknown": "{item}: confirm karun sangto",
                "ask": " Pathvu ka?"},
}


@dataclass
class Step:
    thought: str
    action: str
    args: dict
    observation: dict | list | str = field(default_factory=dict)


# ── item matching across scripts ("आटा" = "aata" = "atta", but "tea" ≠ "aata") ─────────────
def _norm(word: str) -> str:
    r = store.romanize(word.lower()).replace("w", "v")
    for a, b in (("aa", "a"), ("ee", "i"), ("oo", "u"), ("ph", "f")):
        r = r.replace(a, b)
    return re.sub(r"[^a-z]", "", r)


def item_score(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def best_item(name: str, candidates: list[str]) -> str | None:
    """The best match; on a tie the EARLIER candidate wins, so callers list items that have
    stock entries before the register's spelling variants ("aata" before "आटा")."""
    best, score = None, ITEM_MATCH
    for cand in candidates:
        s = item_score(name, cand)
        if s > score or (best is None and s >= score):
            best, score = cand, s
    return best


# ── stock observations (numbers computed here, never by the model) ────────────────────────
async def _stock(c: C) -> tuple[dict[str, dict], list[str], float]:
    """Levels per item over every quantity register, the known item names, and the low mark."""
    levels: dict[str, dict] = {}
    names: list[str] = []
    low = 5.0
    for reg in c.kinds("quantity"):
        rows = [store.as_dict(e) for e in await store.entries(c.db, c.biz.id, [reg.id])]
        for k, v in calc.stock_levels(rows).items():
            levels.setdefault(k, v)
        names.extend(str(i).lower() for i in reg.spec.get("items") or [])
        low = float(reg.spec.get("low_stock") or low)
    return levels, list(dict.fromkeys([*levels, *names])), low


def _qty(v: float, unit: str) -> str:
    return f"{fmt_num(v)} {unit}".strip()


def stock_status(asked: dict, levels: dict[str, dict], names: list[str]) -> dict:
    name = str(asked.get("name") or "").strip()
    want, want_unit = asked.get("qty"), str(asked.get("unit") or "")
    want_unit = UNIT_WORDS.get(want_unit.lower(), want_unit)
    match = best_item(name, names)
    lv = levels.get(match) if match else None
    out = {"asked": name, "qty_asked": want, "unit_asked": want_unit, "item": match or name}
    if lv is None:
        return {**out, "status": "not_recorded"}
    have, unit = round(lv["qty"], 2), lv.get("unit") or ""
    out.update({"in_stock": have, "unit": unit})
    if have <= 0:
        return {**out, "status": "out"}
    if want is None:
        return {**out, "status": "available"}
    if want_unit and unit and want_unit.lower() != unit.lower():
        return {**out, "status": "unit_differs"}
    return {**out, "status": "enough" if have >= float(want) else "short"}


def order_items(text: str, names: list[str]) -> list[dict]:
    """Rules: items from the stock list named in a message, with the quantity written next to
    them ("5 kilo aata", "tel 2 litre", "आटा 5 किलो")."""
    toks = tokenize(text)
    found: dict[str, dict] = {}
    for i, t in enumerate(toks):
        if t.is_num or len(t.text) < 2 or t.text in UNIT_WORDS:
            continue
        match = best_item(t.text, names)
        if not match or match in found:
            continue
        qty, unit = None, ""
        # "5 kilo aata" / "5 aata" before; "aata 5 kilo" after.
        for j in (i - 1, i - 2, i + 1, i + 2):
            if 0 <= j < len(toks) and toks[j].is_num:
                between = toks[min(i, j) + 1:max(i, j)]
                if all(b.text in UNIT_WORDS for b in between):
                    qty = toks[j].num
                    nxt = toks[j + 1].text if j + 1 < len(toks) else ""
                    unit = UNIT_WORDS.get(nxt, "") or next((UNIT_WORDS[b.text] for b in between), "")
                    break
        found[match] = {"name": t.raw or t.text, "qty": qty, "unit": unit}
    return list(found.values())


# ── composing answers from observations (the fallback and the offline path) ───────────────
def _line(c: C, lang: str, s: dict) -> dict:
    have = _qty(s.get("in_stock", 0), s.get("unit", ""))
    want = _qty(s["qty_asked"], s.get("unit_asked") or s.get("unit", "")) if s.get("qty_asked") is not None else ""
    key, tone = {"enough": ("stock_enough", "received"), "short": ("stock_short", "owed"),
                 "out": ("stock_out", "owed"), "available": ("stock_have", "received"),
                 "unit_differs": ("stock_unit", "alert")}.get(s["status"], ("stock_unknown", "neutral"))
    return {"label": say(key, lang, item=s["item"], have=have, want=want), "value": "", "tone": tone}


def compose(c: C, lang: str, statuses: list[dict], sender: str) -> str:
    if not statuses:
        return say("order_none", lang)
    items = ", ".join(_qty(s["qty_asked"], s.get("unit_asked", "")) + f" {s['item']}" if s.get("qty_asked") is not None
                      else s["item"] for s in statuses)
    head = say("order_from", lang, name=sender or {"hi": "ग्राहक", "mr": "ग्राहक"}.get(base_lang(lang), "The customer"),
               items=items)
    sep = "।" if base_lang(lang) == "hi" else "."
    return f"{head} " + f"{sep} ".join(_line(c, lang, s)["label"] for s in statuses) + sep


def reply_draft(c: C, statuses: list[dict]) -> str:
    """A fact-only reply for the customer (offline / fallback). Nothing is promised that the
    stock register does not show."""
    person = (store.match_people(c.ctx.chat_title, c.people) or [None])[0] if c.ctx.chat_title else None
    rl = c.recipient_lang(person)
    tpl = REPLY_TEMPLATES.get(rl) or REPLY_TEMPLATES["en"]
    parts = []
    for s in statuses:
        have = _qty(s.get("in_stock", 0), s.get("unit", ""))
        want = _qty(s["qty_asked"], s.get("unit_asked", "")) if s.get("qty_asked") is not None else ""
        key = {"enough": "enough", "available": "available", "short": "short", "out": "out"}.get(s["status"], "unknown")
        parts.append(tpl[key].format(item=s["item"], have=have, want=want))
    first = (c.ctx.chat_title or "").split()[0] if c.ctx.chat_title else ""
    ask = tpl["ask"] if any(s["status"] in ("enough", "available", "short") for s in statuses) else ""
    return tpl["hello"].format(name=f" {first}" if first else "") + "; ".join(parts) + "." + ask


def _incoming(c: C) -> str:
    return (c.ctx.selected_text or c.ctx.last_message or c.ctx.incoming or c.ctx.box_text
            or c.session.get("last_incoming") or "").strip()


def _out(c: C, lang: str, speak: str, statuses: list[dict], reply: str, steps: list[str]) -> Out:
    card = {"title": speak, "lines": [_line(c, lang, s) for s in statuses]}
    if steps:
        card["working"] = " → ".join(steps)
    out = Out("react", output_mode="speak", speak_text=speak, card=card, speak_lang=lang)
    _offer_order(c, out, statuses, lang)
    if reply:
        person = (store.match_people(c.ctx.chat_title, c.people) or [None])[0] if c.ctx.chat_title else None
        out.actions = ([tools.action(c, "type", text=reply)] if c.ctx.can_type else []) + \
            [tools.action(c, "copy", text=reply)] + tools.send_actions(c, person, reply)
        out.type_text = reply
    return out


def _offer_order(c: C, out: Out, statuses: list[dict], lang: str) -> None:
    """A customer's order was checked: offer to write it in the order register ("haan" saves).
    Only quantities written in the message are logged, and no price is invented."""
    items = [{"item": s["item"], "qty": s["qty_asked"], "unit": s.get("unit_asked") or s.get("unit") or ""}
             for s in statuses if s.get("qty_asked") is not None]
    if not items or not c.ctx.chat_title:
        return
    c.session["pending"] = {"type": "react_order", "slot": "confirm", "items": items, "person": c.ctx.chat_title}
    q = say("log_order_q", lang)
    out.followup = {"question": q, "options": [tools.word(tools.ACTION_LABELS["confirm"], c.lang),
                                               tools.word(tools.ACTION_LABELS["cancel"], c.lang)], "slot": "confirm"}
    out.speak_text = f"{out.speak_text} {q}".strip()
    out.reopen_mic = 6


async def save_order(c: C, p: dict) -> Out:
    """'haan' after a stock check: one pending order line per item, for the chat's customer."""
    c.session["pending"] = None
    name = {"hi": "ऑर्डर", "mr": "ऑर्डर"}.get(base_lang(c.lang), "Orders")

    def find():
        def titles(r):
            t = r.spec.get("title")
            return [r.key, *(t.values() if isinstance(t, dict) else [t or ""])]
        return next(iter(c.kinds("order")), None) or next(
            (r for r in c.regs if any(store.name_score(name, str(x)) >= 0.9 for x in titles(r))), None)

    reg = find()
    if reg is None:  # an Orders register is added on first use (restored if it was archived)
        await tools.update_profile(c, True, name)
        fresh = await turnctx.load(c.db, c.biz, c.user_id, None, c.session)
        c.regs, c.reg_models = fresh.regs, fresh.reg_models
        reg = find()
    if reg is None:
        return Out("react_order", speak_text=say("not_understood", c.lang), ok=False)
    rows = [{"register_id": reg.id, "person": p.get("person") or None, "amount": 0.0, "delta": 0.0,
             "values": {"item": i["item"], "qty": i["qty"], "unit": i.get("unit") or "", "status": "pending",
                        "note": f"{_qty(i['qty'], i.get('unit') or '')} {i['item']}".strip()}}
            for i in p.get("items") or []]
    if not rows:
        return Out("cancelled", speak_text=say("cancelled", c.lang))
    return await tools.save_entries(c, rows)


async def offline_order_check(c: C, lang: str, said: str = "") -> Out:
    """No AI: find stock items in the message (or in the owner's own words when nothing is on
    screen), check each, answer with templates."""
    text = _incoming(c) or said
    if not text:
        return Out("react", speak_text=say("no_text", lang), card={"title": say("no_text", lang)})
    levels, names, _ = await _stock(c)
    statuses = [stock_status(i, levels, names) for i in order_items(text, names)]
    speak = compose(c, lang, statuses, c.ctx.chat_title)
    log.info("react offline: items=%d", len(statuses))
    return _out(c, lang, speak, statuses, reply_draft(c, statuses) if statuses else "", ["message", "stock"])


# ── the ReAct loop ────────────────────────────────────────────────────────────────────────
async def _act(c: C, step: Step, said: str, seen: list[str]) -> dict | list | str:
    a = step.args if isinstance(step.args, dict) else {}
    if step.action == "read_screen":
        text = source_text(c, str(a.get("source") or "message"))
        seen.append(text)
        return {"text": text[:3000] or "(nothing on screen)", "chat_with": c.ctx.chat_title}
    if step.action == "check_stock":
        levels, names, _ = await _stock(c)
        heard = set(numbers_in(" ".join([said, *seen, _incoming(c)])))
        items = []
        for it in (a.get("items") or [])[:20]:
            if not isinstance(it, dict) or not it.get("name"):
                continue
            q = it.get("qty")
            q = float(q) if isinstance(q, (int, float)) and not isinstance(q, bool) and float(q) in heard else None
            items.append(stock_status({"name": str(it["name"]), "qty": q, "unit": it.get("unit") or ""}, levels, names))
        return items
    if step.action == "stock_list":
        levels, _, low = await _stock(c)
        return [{"item": k, "qty": round(v["qty"], 2), "unit": v.get("unit") or "", "low": v["qty"] <= low}
                for k, v in sorted(levels.items())][:40]
    if step.action == "get_balance":
        found = store.match_people(str(a.get("person") or c.ctx.chat_title or ""), c.people)
        if not found:
            return {"error": "no such person"}
        bal = await tools.person_balance(c, found[0])
        return {"person": found[0].name, "balance": round(bal.value, 2),
                "meaning": "they owe us" if bal.value > 0 else "we owe them" if bal.value < 0 else "settled"}
    if step.action == "find_person":
        return [p.name for p in store.match_people(str(a.get("name") or ""), c.people)][:5]
    return {"error": f"unknown tool {step.action}"}


def _allowed_numbers(said: str, steps: list[Step], seen: list[str], c: C) -> set[float]:
    blob = " ".join([said, _incoming(c), *seen, *(json.dumps(s.observation, ensure_ascii=False) for s in steps)])
    nums = set(numbers_in(blob))
    nums.update(float(len(s.observation)) for s in steps if isinstance(s.observation, list))
    return nums


def numbers_ok(text: str, allowed: set[float]) -> bool:
    return all(n in allowed for n in numbers_in(text or ""))


async def run(c: C, goal: str, said: str, lang: str) -> Out:
    """Reason and act until the model can answer (at most MAX_STEPS tool calls)."""
    system = ("You are the reasoning agent of SpeakBook, a voice assistant for a small Indian business. "
              "You help the owner with messages on their phone using the business's own books. "
              + TOOLS_DOC + RULES)
    base = (f"BUSINESS: {json.dumps(brain._profile(c), ensure_ascii=False)[:2500]}\n"
            f"SCREEN: {json.dumps(brain._screen(c), ensure_ascii=False)}\n"
            f"OWNER SAID: {said}\nGOAL: {goal}\nANSWER LANGUAGE (default): {lang}\n")
    steps: list[Step] = []
    seen: list[str] = []
    final: dict | None = None
    try:
        for _ in range(MAX_STEPS + 1):
            history = [{"thought": s.thought, "action": s.action, "args": s.args, "observation": s.observation}
                       for s in steps]
            data = await gemini.json_call(system, base + f"STEPS SO FAR: {json.dumps(history, ensure_ascii=False)[:6000]}\n"
                                          'Return the next step: {"thought", "action", "args"}', max_tokens=900)
            if not isinstance(data, dict) or not data.get("action"):
                break
            step = Step(str(data.get("thought") or "")[:300], str(data["action"]), data.get("args") or {})
            if step.action == "finish" or len(steps) >= MAX_STEPS:
                final = step.args if step.action == "finish" and isinstance(step.args, dict) else None
                break
            step.observation = await _act(c, step, said, seen)
            steps.append(step)
    except gemini.AiKeyNotSet:
        return await offline_order_check(c, lang, said)
    except gemini.GeminiError as e:
        log.warning("react: model unavailable after %d steps: %s", len(steps), e)
    log.info("react: steps=%s finished=%s", [s.action for s in steps], final is not None)

    statuses = next((s.observation for s in reversed(steps)
                     if s.action == "check_stock" and isinstance(s.observation, list)), [])
    labels = [s.action for s in steps]
    out_lang = str((final or {}).get("reply_language") or lang)
    if out_lang not in {p["code"] for p in all_packs()}:
        out_lang = lang
    allowed = _allowed_numbers(said, steps, seen, c)
    speak = str((final or {}).get("speak") or "").strip()
    reply = str((final or {}).get("reply") or "").strip()
    if not speak or not numbers_ok(speak, allowed):
        if not statuses and not steps:
            msg = say("ai_busy", c.lang)
            return Out("ai_busy", speak_text=msg, card={"title": msg, "tone": "alert"}, ok=False)
        if speak:
            log.warning("react: answer had a number not in any observation; using the template")
        speak = compose(c, base_lang(out_lang), statuses, c.ctx.chat_title) if statuses else say("not_understood", out_lang)
    if reply and not numbers_ok(reply, allowed):
        reply = reply_draft(c, statuses) if statuses else ""
    return _out(c, out_lang, speak, statuses, reply, labels)
