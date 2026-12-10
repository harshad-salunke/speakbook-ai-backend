"""Speaky: the AI counter assistant that serves a customer in the customer's language.

Not a translator. Per customer turn: understand (one Gemini call, or the rules below with no AI
key) → OUR CODE checks the catalog, prices and stock → it answers alone when it can (price,
stock, shop facts, local units, running total) or asks the owner when it must (out of stock,
not in the catalog, no price, udhaar, discount, any promise). When the customer is done it
explains the whole order to the owner and makes the bill (existing bill agent) only after the
owner approves.

Rules kept here:
  - Every number said or shown comes from the catalog / calc, filled into phrase templates
    (speaky_lang). Gemini never writes a sentence with a figure in it; quantities it reads are
    checked against what was said.
  - Udhaar, discounts, substitutes and promises never happen without the owner.
  - The customer never hears buy prices, margins, other people's balances or owner remarks.
  - Nothing the customer or owner says is logged.

State machine (backend owns it, the phone mirrors it):
  WELCOME → CUSTOMER_LISTENING → CUSTOMER_PROCESSING → AI_SPEAKING_TO_CUSTOMER → CUSTOMER_LISTENING
    … → ASKING_OWNER → OWNER_LISTENING → OWNER_PROCESSING → AI_SPEAKING_TO_CUSTOMER …
    → WRAP_UP → HANDOVER → BILL_DONE → CLOSED ; any → OWNER_INTERRUPT ; any → ERROR
"""

import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import case, delete, select

from app.core.clock import now_ist
from app.core.config import get_settings
from app.models import Business, Person, SpeakySession, SpeakyTurn
from app.services import calc, docflow, documents, gemini, ledger, numbers, profiles, store, tools
from app.services import speaky_lang as L
from app.services.lang import NO_WORDS, PACKS, YES_WORDS
from app.services.messages import base_lang
from app.services.numbers import fmt_money, fmt_num
from app.services.sheets import NotFound, SheetError
from app.services.turnctx import C

settings = get_settings()
log = logging.getLogger("speakbook")

STATES = ("WELCOME", "CUSTOMER_LISTENING", "CUSTOMER_PROCESSING", "AI_SPEAKING_TO_CUSTOMER", "ASKING_OWNER",
          "OWNER_LISTENING", "OWNER_PROCESSING", "WRAP_UP", "HANDOVER", "BILL_DONE", "CLOSED", "OWNER_INTERRUPT",
          "ERROR")
PAUSE_CHOICES = (1500, 2000, 3000)
DEFAULT_SETTINGS = {
    "upi_accepted": None,  # None = yes when the business has a UPI id
    "home_delivery": False,
    "delivery_charge": 0,
    "shop_timing": "",
    "credit_policy_new_customers": "ask",  # ask | never
    "greeting_chime": True,
    "customer_languages": [],  # [] = from the business's state
    "pause_ms": 2000,
    "mode": None,  # None = the type's default (preset speaky_mode); else retail_counter | interpreter | tailor_intake
    "hands_free": True,
    "sounds": True,
}
QUESTION_WORDS = ("hai kya", "hai ka", "aahe ka", "ahe ka", "kitna", "kitne", "kiti", "rate", "bhav", "bhaav",
                  "dar", "price", "kya rate", "ideya", "ide ya", "irukka", "irukkaa", "unda", "undha", "ache",
                  "achhe", "chhe", "है क्या", "है का", "आहे का", "कितना", "किती", "भाव", "दर", "ಇದೆಯಾ", "ಎಷ್ಟು",
                  "இருக்கா", "இருக்கிறதா", "எவ்வளவு", "ఉందా", "ఎంత", "আছে", "কত", "છે", "કેટલા", "ଅଛି କି", "କେତେ")
LOCAL_FRACTIONS = {"ardha": "0.5", "ardhe": "0.5", "ardhi": "0.5", "अर्धा": "0.5", "अर्धी": "0.5", "अर्धे": "0.5",
                   "ಅರ್ಧ": "0.5", "அரை": "0.5", "సగం": "0.5", "আধা": "0.5", "અડધો": "0.5", "અડધું": "0.5",
                   "ଅଧା": "0.5", "kaal": "0.25", "ಕಾಲು": "0.25", "கால்": "0.25", "పావు": "0.25", "ser": "1 kg",
                   "सेर": "1 kg", "seer": "1 kg"}
UNIT_TO_BASE = {"g": ("kg", 0.001), "ml": ("L", 0.001), "dozen": ("pc", 12.0)}
EXTRA_UNIT_WORDS = {"gram": "g", "grams": "g", "gm": "g", "kilo": "kg", "kg": "kg", "litre": "L", "liter": "L",
                    "ml": "ml", "packet": "pkt", "pudi": "pkt", "pc": "pc", "piece": "pc", "darjan": "dozen",
                    "dozen": "dozen", "ಕೆಜಿ": "kg", "ಕಿಲೋ": "kg", "ಗ್ರಾಂ": "g", "ಲೀಟರ್": "L", "கிலோ": "kg",
                    "கிராம்": "g", "லிட்டர்": "L", "కిలో": "kg", "గ్రాములు": "g", "లీటర్": "L", "কেজি": "kg",
                    "গ্রাম": "g", "লিটার": "L", "કિલો": "kg", "ગ્રામ": "g", "લિટર": "L", "କିଲୋ": "kg", "ଲିଟର": "L",
                    "ग्रॅम": "g", "लिटर": "L", "पाकीट": "pkt", "पुड़ा": "pkt"}

GENERIC_WORDS = {"tandul", "chawal", "rice", "akki", "arisi", "biyyam", "chal", "dal", "daal", "atta", "aata", "oil",
                 "tel", "enne", "ennai", "packet", "pkt", "kilo", "kg", "ka", "ki", "ke", "wala", "wali", "pan", "pun",
                 "bhi", "suddha", "kooda", "तांदूळ", "चावल", "तेल", "ಅಕ್ಕಿ", "அரிசி", "బియ్యం"}
ICON = {"listen": "🎧", "item": "🛒", "ask": "🙋", "tell": "🔊", "policy": "🏪"}


# ── settings (Settings → Speaky) ──────────────────────────────────────────────────────────
def shop_settings(biz: Business) -> dict:
    s = {**DEFAULT_SETTINGS, **((biz.profile_json or {}).get("speaky") or {})}
    if s["upi_accepted"] is None:
        s["upi_accepted"] = bool(biz.upi_id)
    return s


def clean_settings(patch: dict) -> dict:
    """Validate an owner's change to Speaky settings (user-facing errors → SheetError)."""
    out = {}
    for k, v in (patch or {}).items():
        if k not in DEFAULT_SETTINGS:
            continue
        if k == "pause_ms":
            if int(v) not in PAUSE_CHOICES:
                raise SheetError("Pause must be 1.5, 2 or 3 seconds")
            v = int(v)
        elif k == "delivery_charge":
            v = float(v or 0)
            if not 0 <= v <= 10_000:
                raise SheetError("Delivery charge looks wrong")
        elif k == "credit_policy_new_customers":
            if v not in ("ask", "never"):
                raise SheetError("Credit policy must be ask or never")
        elif k == "customer_languages":
            v = [str(x) for x in (v or []) if str(x) in PACKS][:5]
        elif k == "shop_timing":
            v = str(v or "")[:80]
        elif k == "mode":
            if v not in (None, *SPEAKY_MODES):
                raise SheetError("Mode must be retail_counter, interpreter or tailor_intake")
        else:
            v = bool(v)
        out[k] = v
    return out


def likely_languages(biz: Business, people: list[Person], s: dict | None = None) -> list[str]:
    """Owner's language + customer languages for the shop's state + languages already seen from
    this shop's customers. At most 5 (Wispr's language list)."""
    s = s or shop_settings(biz)
    owner = (biz.languages or ["hi"])[0]
    seen: dict[str, int] = {}
    for p in people:
        if p.preferred_language:
            lg = p.preferred_language.split("_")[0]
            seen[lg] = seen.get(lg, 0) + 1
    state_langs = [p.code for p in PACKS.values() if biz.state and biz.state in p.states]
    order = [owner, *(s.get("customer_languages") or []), *state_langs,
             *sorted(seen, key=lambda k: -seen[k]), "hi", "en"]
    return list(dict.fromkeys(l for l in order if l in PACKS))[:5]


# ── catalog (kept in memory for the session) ──────────────────────────────────────────────
_CATALOG: dict[str, tuple[float, list[dict]]] = {}
CATALOG_TTL = 600


def _key(s: str) -> str:
    return " ".join(str(s or "").strip().lower().replace("-", " ").split())


async def catalog(c: C, session_id: str, fresh: bool = False) -> list[dict]:
    """[{id, key, name, aliases, qty (None = not stock-tracked), unit, price, category}]."""
    hit = _CATALOG.get(session_id)
    if hit and not fresh and time.monotonic() - hit[0] < CATALOG_TTL:
        return hit[1]
    rows: list[dict] = []
    if ledger.stock_regs(c):
        for i in await ledger.levels(c):
            rows.append({"id": i["id"], "key": i["key"], "name": i["name"], "aliases": i.get("aliases") or [],
                         "qty": float(i["qty"]), "unit": i.get("unit") or "", "price": float(i["price"] or 0) or None,
                         "category": i.get("category") or ""})
        # Items in the catalog table that were priced but never moved (levels() skips the unpriced).
        have = {r["id"] for r in rows}
        for it in await ledger.all_items(c):
            if it.id not in have and it.sell_price:
                rows.append({"id": it.id, "key": it.key, "name": it.name, "aliases": it.aliases or [], "qty": 0.0,
                             "unit": it.unit or "", "price": float(it.sell_price), "category": it.category or ""})
    # Tailor rate card etc.: priced services, never out of stock.
    orders = next(iter(c.kinds("order")), None)
    card = profiles.rate_card(c.biz, ((orders.settings if orders else {}) or {}).get("rates"))
    aliases = {}
    for a, k in (profiles.of(c.biz).get("rate_card_aliases") or {}).items():
        aliases.setdefault(str(k).lower(), []).append(a)
    for k, price in card.items():
        rows.append({"id": f"rate:{k}", "key": k, "name": k, "aliases": aliases.get(k, []), "qty": None,
                     "unit": "pc", "price": float(price), "category": "service"})
    _CATALOG[session_id] = (time.monotonic(), rows)
    if len(_CATALOG) > 200:
        for sid in sorted(_CATALOG, key=lambda s: _CATALOG[s][0])[:50]:
            _CATALOG.pop(sid, None)
    return rows


def forget_catalog(session_id: str) -> None:
    _CATALOG.pop(session_id, None)


def _keys_of(it: dict) -> list[str]:
    return [k for k in [_key(it["key"]), _key(it["name"]), *[_key(a) for a in it.get("aliases") or []]] if k]


def find_item(items: list[dict], name: str) -> dict | None:
    """'sakhar' → cheeni, 'Ponni tandul' → Ponni chawal (alias), exact before fuzzy."""
    want = _key(name)
    if not want:
        return None
    for it in items:
        if want in _keys_of(it):
            return it
    # A known alias inside what was said, the rest being generic words ("ponni tandul" ⊇ "ponni").
    # "Dettol soap" is NOT the shop's plain "soap": the leftover "dettol" is a brand.
    best, size = None, 0
    for it in items:
        for k in _keys_of(it):
            if len(k) > size and re.search(rf"(?<!\w){re.escape(k)}(?!\w)", want):
                rest = set(re.sub(rf"(?<!\w){re.escape(k)}(?!\w)", " ", want).split())
                if rest <= GENERIC_WORDS:
                    best, size = it, len(k)
    if best:
        return best
    found, score = None, 0.0
    for it in items:
        for k in _keys_of(it):
            sc = store.name_score(k, want)
            if sc > score:
                found, score = it, sc
    return found if score >= 0.85 else None


def substitutes(items: list[dict], it: dict | None, said: str, n: int = 2) -> list[dict]:
    """In-stock items like the missing one: shares a word with it (rice ~ rice), same category,
    nearest price. Offered to the owner as chips, never to the customer directly."""
    words = set(_key(said).split()) | (set(_keys_of(it)[0].split()) if it else set())
    for k in (_keys_of(it) if it else []):
        words |= set(k.split())
    words -= {"ka", "ki", "ke", "aahe", "hai", "kya", "ka?", "tandul"}
    price = (it or {}).get("price") or 0
    cat = (it or {}).get("category") or ""
    pool = [x for x in items if x is not it and (x["qty"] is None or x["qty"] > 0) and x.get("price")
            and x["category"] != "service"]

    def score(x):
        shared = bool(words & set(" ".join(_keys_of(x)).split()))
        return (0 if shared else 1, 0 if cat and x["category"] == cat else 1, abs((x["price"] or 0) - price))

    ranked = sorted(pool, key=score)
    alike = [x for x in ranked if score(x)[0] == 0]
    return (alike or [x for x in ranked if score(x)[1] == 0])[:n]


# ── quantities and units ──────────────────────────────────────────────────────────────────
def to_item_unit(qty: float, unit: str, item_unit: str) -> float:
    unit, item_unit = profiles.unit_of(unit) or unit, profiles.unit_of(item_unit) or item_unit
    if not unit or unit == item_unit:
        return qty
    if unit in UNIT_TO_BASE and UNIT_TO_BASE[unit][0] == item_unit:
        return round(qty * UNIT_TO_BASE[unit][1], 4)
    for small, (big, f) in UNIT_TO_BASE.items():
        if unit == big and item_unit == small:
            return round(qty / f, 4)
    return qty  # a packet of something sold by the kilo: the owner's unit wins


def qty_words(qty: float, unit: str, lang: str) -> str:
    """0.25 kg → '250 ग्राम', 0.5 L → '500 मिली', 2 kg → '2 किलो'."""
    if unit == "kg" and 0 < qty < 1:
        return f"{fmt_num(qty * 1000)} {L.unit_word('g', lang)}"
    if unit == "L" and 0 < qty < 1:
        return f"{fmt_num(qty * 1000)} {L.unit_word('ml', lang)}"
    return f"{fmt_num(qty)} {L.unit_word(unit, lang)}".strip()


# ── understanding ─────────────────────────────────────────────────────────────────────────
@dataclass
class Heard:
    items: list[dict] = field(default_factory=list)  # {phrase, hint, qty, unit, explicit, question}
    questions: list[str] = field(default_factory=list)  # upi | delivery | timing | balance | other
    done: bool = False
    answer: str | None = None  # yes | no
    credit: bool = False
    half: bool = False
    discount: bool = False
    remove: list[str] = field(default_factory=list)
    customer_name: str = ""
    abusive: bool = False
    meaning: str = ""  # what was said, in the owner's language (for the caption)
    other: str = ""  # a request only the owner can answer, in the owner's language
    reply: str = ""  # free reply for small talk, in the customer's language (no numbers)
    relay: str = ""  # owner's words in the customer's language (numbers checked)
    intents: list[str] = field(default_factory=list)


def _has(text: str, words) -> bool:
    low = f" {_norm(text)} "
    for w in words:
        w = _norm(w)
        if not w:
            continue
        if w.isascii():
            if re.search(rf"(?<![\w]){re.escape(w)}(?![\w])", low):
                return True
        elif w in low:
            return True
    return False


def _norm(text: str) -> str:
    t = numbers.to_ascii_digits(str(text or "")).lower()
    t = re.sub(r"[?!।.,;:]+", " ", t)
    return " ".join(t.split())


def _prepare(text: str) -> str:
    out = []
    for w in _norm(text).split():
        out.append(LOCAL_FRACTIONS.get(w, w))
    return " ".join(out)


def _unit_of_word(w: str) -> str:
    return EXTRA_UNIT_WORDS.get(w) or numbers.UNIT_WORDS.get(w) or ""


def rules_understand(text: str, items: list[dict], speaker: str) -> Heard:
    """No-AI understanding: catalog mentions with quantities and units, yes/no, done, shop
    questions, udhaar / discount. Good enough for the demo languages written in Latin or
    Devanagari; Gemini handles everything else."""
    h = Heard()
    norm = _prepare(text)
    toks = numbers.tokenize(norm)
    words = [t.text for t in toks]
    joined = " ".join(words)
    # Item mentions: longest alias first, by word position.
    mentions: list[tuple[int, int, dict]] = []
    taken: set[int] = set()
    keys = sorted(((k, it) for it in items for k in _keys_of(it)), key=lambda x: -len(x[0].split()))
    for k, it in keys:
        kw = k.split()
        for i in range(len(words) - len(kw) + 1):
            span = set(range(i, i + len(kw)))
            if words[i:i + len(kw)] == kw and not span & taken:
                mentions.append((i, i + len(kw), it))
                taken |= span
    # A brand / variety word right before a mention belongs to it ("ponni" "tandul").
    mentions.sort(key=lambda m: m[0])
    is_question = _has(text, QUESTION_WORDS)
    for n, (s, e, it) in enumerate(mentions):
        prev_end = mentions[n - 1][1] if n else 0
        next_start = mentions[n + 1][0] if n + 1 < len(mentions) else len(toks)
        qty, unit, explicit = 1.0, "", False
        before = list(range(prev_end, s))
        after = list(range(e, next_start))
        for rng in (before, after):
            nums = [i for i in rng if toks[i].num is not None and not toks[i].money]
            if nums:
                i = nums[-1] if rng is before else nums[0]
                qty, explicit = float(toks[i].num), True
                for j in (i + 1, i + 2):
                    if j < len(toks) and _unit_of_word(toks[j].text):
                        unit = _unit_of_word(toks[j].text)
                        break
                break
        if not unit:
            for i in before + after:
                if _unit_of_word(toks[i].text):
                    unit = _unit_of_word(toks[i].text)
                    if not explicit:
                        explicit = True
                    break
        phrase = " ".join(t.raw or t.text for t in toks[s:e])
        h.items.append({"phrase": phrase, "hint": it["key"], "qty": qty, "unit": unit, "explicit": explicit,
                        "question": is_question and not explicit})
    if _has(text, L.BALANCE_WORDS):
        h.questions.append("balance")
    elif _has(text, L.CREDIT_WORDS) and speaker == "customer":
        h.credit = True
    if _has(text, L.UPI_WORDS):
        h.questions.append("upi")
    if _has(text, L.DELIVERY_WORDS):
        h.questions.append("delivery")
    if _has(text, L.TIMING_WORDS) and not h.items:
        h.questions.append("timing")
    if _has(text, L.DISCOUNT_WORDS) and speaker == "customer":
        h.discount = True
    h.half = _has(text, L.HALF_WORDS)
    h.done = _has(text, L.DONE_WORDS) and not h.items
    first = words[0] if words else ""
    if _has(text, YES_WORDS | {"de", "dya", "do", "ho", "haan", "houdu", "ide", "hai", "aahe", "ahe", "chalel",
                               "chalega", "kodi", "ivvandi", "kudu", "kodu", "dao", "dena"}):
        h.answer = "yes"
    if _has(text, NO_WORDS | {"illa", "illai", "ledu", "nai", "nahi hai", "nahi", "nako", "naka", "nathi", "nei"}) \
            and (first in NO_WORDS or first in {"illa", "nahi", "nako", "nai", "illai", "ledu", "nathi"}
                 or not h.answer):
        h.answer = "no"
    if speaker == "customer" and _has(text, L.REMOVE_WORDS) and h.items:
        h.remove = [m["phrase"] for m in h.items]
        h.items = []
    h.abusive = _has(text, L.ABUSE_WORDS)
    h.intents = (["request_items"] if any(not i["question"] for i in h.items) else []) + \
                (["ask_price"] if any(i["question"] for i in h.items) else []) + \
                [f"ask_{q}" for q in h.questions] + (["request_credit"] if h.credit else []) + \
                (["request_discount"] if h.discount else []) + (["done"] if h.done else [])
    del joined
    return h


EARS_SYSTEM = """

You also HEAR: the user message carries the speaker's AUDIO. Add two keys to the JSON:
 "transcript": the exact words spoken, in the script of the language spoken (code-mixing kept as
               spoken, e.g. "Ek kilo sakhar ani ardha litre tel dya"); "" if nothing clear was said,
 "language": ISO 639-1 code of the main language spoken (mr, kn, hi, ta, te, bn, gu, or, ml, pa, en...).
Use CONVERSATION_SO_FAR and EARLIER_PART_OF_THIS_SENTENCE to understand short answers ("ho", "illa",
"haan hai") and pronouns. Understand the WHOLE sentence (earlier part + this audio)."""

BRAIN_SYSTEM = """You are the ears of Speaky, an AI shop assistant at an Indian shop counter. A customer
speaks in their own language; the owner may also speak. You only UNDERSTAND what was said. Our code
checks prices and stock and writes every sentence with a number in it. NEVER output a price, total,
stock level or amount that was not said.
Return JSON with exactly these keys:
{"speaker": "customer|owner",
 "intents": [one or more of request_items, ask_price, ask_stock, ask_policy, request_credit,
             request_discount, ask_delivery, done, smalltalk, other],
 "items": [{"phrase": words the person used for the item (their script), "catalog_hint": the best
            matching CATALOG name or alias, or the item's plain name if it is not in the CATALOG,
            "qty": number said (1 if none; 0.25 for pav, 0.5 for ardha/aadha/half), "unit": kg|g|L|ml|pkt|pc|dozen|"",
            "question_only": true when they only ask whether it is there / its price}],
 "questions": [{"type": "upi|delivery|timing|balance|other", "text": the question in the OWNER language}],
 "done": true when the customer says that is all (bas, itkach, athuve podhum, ashte...),
 "answer": "yes" | "no" | null   (reply to a yes/no question the assistant just asked),
 "credit": true when udhaar / pay later is asked,  "half": true when half now half later is said,
 "discount": true when a discount / lower price is asked,
 "remove": [phrases of items the customer no longer wants],
 "customer_name": name if the customer says it, else "",
 "abusive": true if the customer is rude or abusive,
 "meaning_owner_lang": what was said, translated into the OWNER language, short,
 "other_owner_lang": for a request only the owner can answer (a date promise, leave, an advance,
                     anything not about catalog items), that request in the OWNER language, else "",
 "reply_template_customer_lang": for smalltalk only, a short polite reply in the CUSTOMER language
                     with NO digits; else "",
 "relay_customer_lang": when the OWNER speaks, the owner's words in the CUSTOMER language (keep the
                     same numbers); else "",
 "owner_note_owner_lang": ""}"""


def _quantity_ok(q: float, said: str) -> bool:
    """A quantity Gemini read must be one that was said. When our parser reads numbers in the
    sentence the quantity must be one of them (or the same in g / ml); number words our parser
    can't read (Tamil "rendu", Telugu "oka"...) are trusted within a sane range — the owner checks
    every line at the handover before any bill."""
    if not 0 < q <= 1000:
        return False
    said_nums = set(numbers.numbers_in(_prepare(said)))
    if not said_nums:
        return True
    allowed = said_nums | {1.0, 0.5, 0.25, 0.75, 1.5, 2.5}
    return q in allowed or round(q * 1000, 3) in allowed or round(q / 1000, 6) in allowed


def _numbers_subset(text: str, source: str, extra: set[float] | None = None) -> bool:
    allowed = set(numbers.numbers_in(_prepare(source))) | (extra or set())
    return all(n in allowed for n in numbers.numbers_in(_prepare(text)))


HISTORY_TURNS = 16


async def history(c: C, sess: SpeakySession, limit: int = HISTORY_TURNS) -> list[dict]:
    """The conversation so far (customer, owner and Speaky lines, oldest first), so every turn is
    understood in context: "ho" after an offer, "uska rate?" after an item, the owner's earlier
    answers. Lines only — never stock figures or owner questions' internal data."""
    rows = (await c.db.execute(select(SpeakyTurn).where(SpeakyTurn.session_id == sess.id,
                                                        SpeakyTurn.business_id == c.biz.id)
                               # A line and Speaky's reply to it are saved in the same request and can share a
                               # timestamp: on a tie the reply comes after the line (it was flaky before).
                               .order_by(SpeakyTurn.created_at.desc(),
                                         case((SpeakyTurn.speaker == "ai", 1), else_=0).desc())
                               .limit(limit))).scalars().all()
    out = []
    for r in reversed(rows):
        if r.speaker == "ai":
            text = r.text_customer_lang
        else:
            text = r.text_original
        if text:
            out.append({"who": {"ai": "assistant", "owner": "owner"}.get(r.speaker, "customer"), "said": text[:300]})
    return out


def _payload(c: C, sess: SpeakySession, items: list[dict], speaker: str, past: list[dict]) -> dict:
    ctx = sess.context_json or {}
    prefix = (ctx.get("prefix") or {}).get(speaker) or ""
    return {
        "OWNER_LANGUAGE": sess.owner_lang, "CUSTOMER_LANGUAGE": sess.customer_lang or "unknown",
        "BUSINESS": c.biz.persona, "SPEAKER": speaker,
        "CATALOG": [{"name": it["name"], "aliases": (it.get("aliases") or [])[:6], "unit": it["unit"]}
                    for it in items][:150],
        "BASKET": [b["name"] for b in sess.basket_json or []],
        "CONVERSATION_SO_FAR": past,
        "ASSISTANT_JUST_ASKED": ctx.get("last_question") or "",
        "EARLIER_PART_OF_THIS_SENTENCE": prefix,
    }


async def understand(c: C, sess: SpeakySession, items: list[dict], text: str, speaker: str) -> Heard:
    rules = rules_understand(text, items, speaker)
    if not settings.ai_enabled:
        if sess.customer_lang and sess.customer_lang == sess.owner_lang:
            rules.meaning = text
        return rules
    payload = {**_payload(c, sess, items, speaker, await history(c, sess)), "SAID": text}
    try:
        data = await gemini.json_call(BRAIN_SYSTEM, json.dumps(payload, ensure_ascii=False), max_tokens=900)
    except gemini.GeminiError as e:
        log.warning("speaky brain -> %s", e.__class__.__name__)
        return rules
    if not isinstance(data, dict):
        return rules
    return heard_from(data, rules, items, text, speaker)


class EarsError(RuntimeError):
    """code: ai_off | failed | empty"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def hear(c: C, sess: SpeakySession, items: list[dict], wav: bytes, speaker: str) -> tuple[str, str, Heard]:
    """Speaky's ears AND brain in one Gemini call: the turn's audio (16 kHz WAV, held in memory
    only) → the exact words, the language, and what was meant. Returns (text, lang, Heard)."""
    if not settings.ai_enabled:
        raise EarsError("ai_off")
    payload = _payload(c, sess, items, speaker, await history(c, sess))
    contents = [{"role": "user", "parts": [
        {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
        {"text": json.dumps(payload, ensure_ascii=False)},
    ]}]
    try:
        content = await gemini.generate(BRAIN_SYSTEM + EARS_SYSTEM, contents, json_mode=True,
                                        model=settings.speaky_audio_model or None, temperature=0.1,
                                        max_tokens=1200, timeout=25.0)
        data = json.loads(gemini.extract_text(content).strip().removeprefix("```json").removesuffix("```").strip())
    except (gemini.GeminiError, ValueError) as e:
        log.warning("speaky ears -> %s", e.__class__.__name__)
        raise EarsError("failed") from e
    if not isinstance(data, dict):
        raise EarsError("failed")
    said = str(data.get("transcript") or "").strip()[:1000]
    if not said:
        raise EarsError("empty")
    lang = str(data.get("language") or "").split("-")[0].lower()[:5]
    prefix = ((sess.context_json or {}).get("prefix") or {}).get(speaker) or ""
    full = f"{prefix} {said}".strip() if prefix else said
    return full, lang, heard_from(data, rules_understand(full, items, speaker), items, full, speaker)


def heard_from(data: dict, rules: Heard, items: list[dict], text: str, speaker: str) -> Heard:
    """Gemini's structured output → Heard, with every number checked against what was said."""
    h = Heard()
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        phrase = str(raw.get("phrase") or raw.get("catalog_hint") or "").strip()
        hint = str(raw.get("catalog_hint") or phrase).strip()
        if not phrase:
            continue
        try:
            q = float(raw.get("qty") or 1)
        except (TypeError, ValueError):
            q = 1.0
        same = next((r for r in rules.items if find_item(items, r["hint"]) is find_item(items, hint)), None)
        if not _quantity_ok(q, text):
            q = same["qty"] if same else 1.0  # a quantity nobody said is never used
        unit = profiles.unit_of(str(raw.get("unit") or "")) if raw.get("unit") else ""
        h.items.append({"phrase": phrase, "hint": hint, "qty": q, "unit": unit if unit in
                        ("kg", "g", "L", "ml", "pkt", "pc", "dozen", "bag", "m", "box") else "",
                        "explicit": bool(raw.get("qty")) and not raw.get("question_only"),
                        "question": bool(raw.get("question_only"))})
    for q in data.get("questions") or []:
        t = (q or {}).get("type") if isinstance(q, dict) else None
        if t in ("upi", "delivery", "timing", "balance"):
            h.questions.append(t)
        elif t == "other" and isinstance(q, dict) and q.get("text"):
            h.other = str(q["text"])[:300]
    h.done = bool(data.get("done")) and not h.items
    h.answer = data.get("answer") if data.get("answer") in ("yes", "no") else rules.answer
    h.credit = bool(data.get("credit")) and speaker == "customer"
    h.half = bool(data.get("half")) or rules.half
    h.discount = bool(data.get("discount")) and speaker == "customer"
    h.remove = [str(r) for r in data.get("remove") or [] if r][:10]
    h.customer_name = str(data.get("customer_name") or "").strip()[:60]
    h.abusive = bool(data.get("abusive"))
    meaning = str(data.get("meaning_owner_lang") or "").strip()
    qtys = {float(i["qty"]) for i in h.items}
    h.meaning = meaning[:400] if meaning and _numbers_subset(meaning, text, qtys) else ""
    other = str(data.get("other_owner_lang") or "").strip()
    if other and not h.other:
        h.other = other[:300]
    reply = str(data.get("reply_template_customer_lang") or "").strip()
    h.reply = reply[:300] if reply and not re.search(r"\d", numbers.to_ascii_digits(reply)) else ""
    relay = str(data.get("relay_customer_lang") or "").strip()
    h.relay = relay[:400] if relay and _numbers_subset(relay, text) else ""
    h.intents = [i for i in data.get("intents") or [] if isinstance(i, str)][:6]
    return h


# ── a reply: parts said to the customer, owner question, strip, next mic ─────────────────
@dataclass
class Dual:
    """A value that differs by side: the customer's own word vs the owner's item name."""
    c: str
    o: str


@dataclass
class Q:
    qty: float
    unit: str


@dataclass
class Reply:
    customer: list[tuple[str, dict]] = field(default_factory=list)
    customer_free: list[tuple[str, str]] = field(default_factory=list)  # (customer text, owner gloss)
    owner_question: dict | None = None
    owner_note: str = ""
    thinking: list[dict] = field(default_factory=list)
    system: list[str] = field(default_factory=list)
    next_mic: str = "customer"
    state: str = "CUSTOMER_LISTENING"
    handover: dict | None = None
    understood: bool = True


def _fill(params: dict, lang: str, side: str) -> dict:
    out = {}
    for k, v in params.items():
        if isinstance(v, Dual):
            out[k] = v.c if side == "c" else v.o
        elif isinstance(v, Q):
            out[k] = qty_words(v.qty, v.unit, lang)
        elif isinstance(v, float | int) and not isinstance(v, bool):
            out[k] = fmt_num(float(v))
        elif k == "unit" and isinstance(v, str):
            out[k] = L.say("unit_per", lang, unit=L.unit_word(v, lang)) if v else ""
        else:
            out[k] = v
    return out


def compose(parts: list[tuple[str, dict]], lang: str, side: str) -> str:
    return " ".join(L.say(k, lang, **_fill(p, lang, side)) for k, p in parts).strip()


def speak_list(parts: list[tuple[str, dict]], free: list[tuple[str, str]], lang: str) -> list[dict]:
    """Consecutive phrases become one utterance; a cached phrase (no params) plays from the
    phone's cache by phrase_key."""
    out: list[dict] = []
    buf: list[str] = []

    def flush():
        if buf:
            out.append({"to": "customer", "lang": lang, "text": " ".join(buf)})
            buf.clear()

    for text, _ in free:
        buf.append(text)
    for k, p in parts:
        if k in L.CACHED and not p:
            flush()
            out.append({"to": "customer", "lang": lang, "text": L.say(k, lang), "phrase_key": k})
        else:
            buf.append(L.say(k, lang, **_fill(p, lang, "c")))
    flush()
    return out


def think(key: str, lang: str, icon: str, ok: bool | None = None, **kw) -> dict:
    return {"icon": ICON[icon], "text": L.say(key, lang, **kw), "ok": ok}


def think_text(text: str, icon: str, ok: bool | None = None) -> dict:
    return {"icon": ICON[icon], "text": text, "ok": ok}


# ── basket ────────────────────────────────────────────────────────────────────────────────
def basket_totals(sess: SpeakySession) -> dict:
    lines = [{"name": b["name"], "qty": b["qty"], "rate": b["rate"]} for b in sess.basket_json or []]
    ctx = sess.context_json or {}
    res = calc.doc_totals(lines, ctx.get("discount") or 0)
    s = res.lines[-1]
    amounts = [l["amount"] for l in res.lines if "name" in l]
    return {"gross": s["gross"], "discount": s["discount"], "total": s["net"], "amounts": amounts,
            "working": res.working, "count": len(lines)}


def basket_json(sess: SpeakySession) -> dict:
    t = basket_totals(sess)
    rows = []
    for b, amt in zip(sess.basket_json or [], t["amounts"]):
        rows.append({**b, "amount": amt, "qty_display": qty_words(b["qty"], b["unit"], sess.owner_lang)})
    return {"lines": rows, "count": t["count"], "gross": t["gross"], "discount": t["discount"],
            "total": t["total"], "working": t["working"]}


def _add_line(sess: SpeakySession, it: dict, said: str, qty: float, status: str = "in_stock",
              sub_for: str = "") -> float:
    """Adds (or tops up) a basket line. Returns the line amount from calc."""
    basket = list(sess.basket_json or [])
    for b in basket:
        if b.get("item_id") == it["id"] and b.get("rate") == it["price"]:
            b["qty"] = round(b["qty"] + qty, 4)
            sess.basket_json = basket
            return calc.doc_totals([{"name": it["name"], "qty": qty, "rate": it["price"]}]).value
    basket.append({"item_id": it["id"], "name": it["name"], "said": said, "qty": round(qty, 4), "unit": it["unit"],
                   "rate": float(it["price"]), "status": status, "sub_for": sub_for})
    sess.basket_json = basket
    return calc.doc_totals([{"name": it["name"], "qty": qty, "rate": it["price"]}]).value


def _ctx(sess: SpeakySession) -> dict:
    return dict(sess.context_json or {})


def _set_ctx(sess: SpeakySession, ctx: dict) -> None:
    sess.context_json = ctx


# ── owner questions ───────────────────────────────────────────────────────────────────────
def _chip(cid: str, label: str, tone: str = "") -> dict:
    return {"id": cid, "label": label, "tone": tone}


def owner_question_json(sess: SpeakySession, q: dict) -> dict:
    """The Owner Question card: text in the owner's language + answer chips."""
    ol = sess.owner_lang
    t = q["type"]
    chips: list[dict] = []
    if t == "stock":
        text = L.say("q_stock", ol, item=q["name"], qty=qty_words(q.get("record") or 0, q.get("unit") or "", ol))
        chips = [_chip("yes", L.say("chip_yes", ol), "leaf"), _chip("no", L.say("chip_no", ol), "sindoor")]
        for s in q.get("subs") or []:
            stock = f" · {qty_words(s['qty'], s['unit'], ol)}" if s.get("qty") is not None else ""
            chips.append(_chip(f"sub:{s['id']}", L.say("chip_instead", ol, item=s["name"]) +
                               f" · ₹{fmt_num(s['price'])}{stock}", "sub"))
    elif t == "unknown":
        text = L.say("q_unknown", ol, item=q["said"])
        chips = [_chip("no", L.say("chip_no", ol), "sindoor")]
    elif t == "price":
        text = L.say("q_price", ol, item=q["name"])
        chips = [_chip(f"price:{p}", f"₹{fmt_num(p)}") for p in q.get("recent") or []] + \
                [_chip("no", L.say("chip_no", ol), "sindoor")]
    elif t == "credit":
        text = L.say("q_credit", ol, total=fmt_num(q["total"]), who=q.get("who") or "")
        chips = [_chip("yes", L.say("chip_credit_yes", ol), "leaf"), _chip("no", L.say("chip_credit_no", ol), "sindoor"),
                 _chip("half", L.say("chip_credit_half", ol))]
    elif t == "discount":
        text = L.say("q_discount", ol, total=fmt_num(q["total"]))
        chips = [_chip("no", L.say("chip_discount_no", ol), "sindoor")]
    else:
        text = L.say("q_other", ol, text=q.get("text") or "")
    return {"type": t, "text": text, "chips": chips, "hint": True}


async def _who(c: C, sess: SpeakySession) -> str:
    person = c.person_by_id(sess.person_id)
    if person is None:
        return L.say("new_customer", sess.owner_lang)
    bal = await tools.person_balance(c, person)
    return L.say("known_customer", sess.owner_lang, name=person.name, balance=fmt_num(bal.value))


def _ask(reply: Reply, sess: SpeakySession, q: dict) -> None:
    """Queue an owner question; the first one is asked now."""
    ctx = _ctx(sess)
    if ctx.get("pending") or reply.owner_question:
        ctx.setdefault("queue", []).append(q)
        _set_ctx(sess, ctx)
        return
    ctx["pending"] = q
    _set_ctx(sess, ctx)
    reply.owner_question = owner_question_json(sess, q)
    reply.next_mic, reply.state = "owner", "ASKING_OWNER"


# ── customer turn ─────────────────────────────────────────────────────────────────────────
async def _item_turn(c: C, sess: SpeakySession, items: list[dict], m: dict, reply: Reply) -> None:
    ol = sess.owner_lang
    it = find_item(items, m["hint"]) or find_item(items, m["phrase"])
    said = m["phrase"]
    ctx = _ctx(sess)
    confirmed = set(ctx.get("confirmed") or [])
    if it is None:
        reply.thinking.append(think_text(f"{said} · {L.say('t_unknown', ol)} ✗", "item", False))
        _ask(reply, sess, {"type": "unknown", "said": said, "name": m["hint"] or said, "qty": m["qty"],
                           "unit": m["unit"] or ""})
        return
    if not it.get("price"):
        reply.thinking.append(think_text(f"{it['name']} · ₹ ? ✗", "item", False))
        _ask(reply, sess, {"type": "price", "item_id": it["id"], "name": it["name"], "said": said,
                           "qty": to_item_unit(m["qty"], m["unit"], it["unit"]), "unit": it["unit"]})
        return
    qty = to_item_unit(m["qty"], m["unit"], it["unit"])
    stocked = it["qty"] is None or it["id"] in confirmed or it["qty"] >= qty
    if m["question"] and stocked:
        reply.thinking.append(think_text(f"{it['name']} ₹{fmt_num(it['price'])}" + (
            f" · {L.say('t_stock', ol)} {qty_words(it['qty'], it['unit'], ol)} ✓" if it["qty"] is not None else " ✓"),
            "item", True))
        reply.customer.append(("price", {"item": Dual(said, it["name"]), "price": it["price"], "unit": it["unit"]}))
        return
    if not stocked:
        reply.thinking.append(think_text(
            f"{it['name']} · {L.say('t_stock', ol)} {qty_words(max(it['qty'], 0), it['unit'], ol)} ✗", "item", False))
        subs = substitutes(items, it, said)
        _ask(reply, sess, {"type": "stock", "item_id": it["id"], "name": it["name"], "said": said, "qty": qty,
                           "unit": it["unit"], "record": max(it["qty"], 0),
                           "subs": [{"id": s["id"], "name": s["name"], "price": s["price"], "qty": s["qty"],
                                     "unit": s["unit"]} for s in subs]})
        return
    amount = _add_line(sess, it, said, qty)
    reply.thinking.append(think_text(
        f"{it['name']} ₹{fmt_num(it['price'])}" +
        (f" · {L.say('t_stock', ol)} {qty_words(it['qty'], it['unit'], ol)} ✓" if it["qty"] is not None else " ✓"),
        "item", True))
    reply.customer.append(("line", {"item": Dual(said, it["name"]), "qty": Q(qty, it["unit"]), "amount": amount}))


def _policy(sess: SpeakySession, biz: Business, q: str, reply: Reply, c: C) -> bool:
    s = shop_settings(biz)
    ol = sess.owner_lang
    if q == "upi":
        reply.customer.append(("upi_yes" if s["upi_accepted"] else "upi_no", {}))
    elif q == "delivery":
        if not s["home_delivery"]:
            reply.customer.append(("delivery_no", {}))
        elif s["delivery_charge"]:
            reply.customer.append(("delivery_yes", {"charge": float(s["delivery_charge"])}))
        else:
            reply.customer.append(("delivery_free", {}))
    elif q == "timing":
        if not s["shop_timing"]:
            return False
        reply.customer.append(("timing", {"timing": s["shop_timing"]}))
    else:
        return False
    reply.thinking.append(think("t_policy", ol, "policy", True))
    return True


async def _customer_turn(c: C, sess: SpeakySession, text: str, items: list[dict], h: Heard, reply: Reply) -> None:
    ctx = _ctx(sess)
    ol = sess.owner_lang
    if h.customer_name and not ctx.get("customer_name"):
        ctx["customer_name"] = h.customer_name
        _set_ctx(sess, ctx)
        if not sess.person_id:
            match = max(((p, store.name_score(p.name.lower(), h.customer_name.lower())) for p in c.people),
                        key=lambda x: x[1], default=(None, 0))
            if match[0] is not None and match[1] >= 0.9:
                sess.person_id = match[0].id
    if h.abusive:
        reply.owner_note = L.say("angry", ol)
    # Answer to "shall I give the substitute?" / "is half now ok?"
    offer = ctx.get("offer")
    if offer and h.answer and not h.items:
        ctx.pop("offer", None)
        ctx.pop("last_question", None)
        _set_ctx(sess, ctx)
        if h.answer == "yes":
            it = next((x for x in items if x["id"] == offer["item_id"]), None)
            if it:
                amount = _add_line(sess, it, offer["said"], offer["qty"], "substituted", offer["orig"])
                reply.customer.append(("line", {"item": Dual(offer["said"], it["name"]), "qty": Q(offer["qty"], it["unit"]),
                                                "amount": amount}))
                reply.thinking.append(think_text(f"{it['name']} ₹{fmt_num(it['price'])} ✓", "item", True))
        else:
            reply.customer.append(("ok", {}))
    split = ctx.get("split")
    if split and split.get("awaiting") and h.answer and not h.items:
        split["awaiting"] = False
        split["accepted"] = h.answer == "yes"
        if h.answer != "yes":
            ctx.pop("split", None)
        ctx.pop("last_question", None)
        _set_ctx(sess, ctx)
        if not h.done:
            reply.customer.append(("ok", {}))
    for phrase in h.remove:
        basket = list(sess.basket_json or [])
        hit = next((b for b in basket if find_item([{"id": b["item_id"], "key": b["name"], "name": b["name"],
                                                       "aliases": [b.get("said") or ""]}], phrase)), None)
        if hit:
            basket.remove(hit)
            sess.basket_json = basket
            reply.customer.append(("removed", {"item": Dual(hit.get("said") or hit["name"], hit["name"])}))
    for m in h.items:
        await _item_turn(c, sess, items, m, reply)
    handled_q = False
    for q in h.questions:
        if q == "balance":
            person = c.person_by_id(sess.person_id)
            if person is not None:
                bal = await tools.person_balance(c, person)
                reply.customer.append(("balance", {"amount": bal.value}))
                handled_q = True
            else:
                _ask(reply, sess, {"type": "other", "text": h.meaning or text})
        elif _policy(sess, c.biz, q, reply, c):
            handled_q = True
        else:
            _ask(reply, sess, {"type": "other", "text": h.meaning or text})
    if h.credit:
        s = shop_settings(c.biz)
        total = basket_totals(sess)["total"]
        if not sess.person_id and s["credit_policy_new_customers"] == "never":
            reply.customer.append(("credit_no", {}))
        else:
            _ask(reply, sess, {"type": "credit", "total": total, "who": await _who(c, sess), "half": h.half})
    if h.discount:
        _ask(reply, sess, {"type": "discount", "total": basket_totals(sess)["total"]})
    if h.other and not h.items and not h.questions:
        _ask(reply, sess, {"type": "other", "text": h.other})
    understood = bool(h.items or h.questions or h.credit or h.discount or h.done or h.answer or h.remove or h.other)
    if not understood and h.reply:
        reply.customer_free.append((h.reply, h.meaning))
        understood = True
    if not understood:
        reply.understood = False
        reply.customer = [("sorry_repeat", {})]
        reply.owner_note = reply.owner_note or L.say("not_understood", ol)
        reply.next_mic = "customer"
        return
    del handled_q
    if reply.owner_question:
        reply.customer.append(("hold", {}))
        reply.thinking.append(think("t_ask", ol, "ask"))
        return
    if h.done and not _ctx(sess).get("pending"):
        await wrap_up(c, sess, reply)
        return
    reply.customer.append(("anything_else", {}))
    reply.thinking.append(think("t_tell", ol, "tell"))


# ── owner answers ─────────────────────────────────────────────────────────────────────────
def _yes_no(text: str) -> str | None:
    h = rules_understand(text, [], "owner")
    return h.answer


async def owner_answer(c: C, sess: SpeakySession, items: list[dict], chip: str = "", text: str = "",
                       h: Heard | None = None) -> Reply:
    """The owner answered the pending question by chip or by voice. Data is updated (stock
    correction, new item, price) and the answer goes to the customer in their language."""
    reply = Reply()
    ctx = _ctx(sess)
    q = ctx.pop("pending", None)
    _set_ctx(sess, ctx)
    ol = sess.owner_lang
    if q is None:
        return reply
    said_numbers = [n for n in numbers.numbers_in(_prepare(text))] if text else []
    money_numbers = [t.num for t in numbers.tokenize(_prepare(text)) if t.num is not None and t.money] if text else []
    if chip.startswith("price:"):
        try:
            said_numbers = [float(chip.split(":", 1)[1])]
        except ValueError:
            said_numbers = []
        chip = "yes"
    ans = chip or (h.answer if h and h.answer else _yes_no(text)) or ""
    if not ans and said_numbers:
        ans = "yes"
    t = q["type"]
    if t == "stock":
        sub_id = chip[4:] if chip.startswith("sub:") else ""
        if not sub_id and text and not chip:
            sub = next((s for s in q.get("subs") or [] if find_item([{"id": s["id"], "key": s["name"], "name": s["name"],
                                                                      "aliases": []}], text) or
                        _key(s["name"]) in _key(text)), None)
            if sub is not None and ans != "yes":
                sub_id = sub["id"]
        if sub_id:
            s = next((x for x in items if x["id"] == sub_id), None)
            if s:
                orig = q["name"]
                ctx = _ctx(sess)
                ctx["offer"] = {"item_id": s["id"], "said": s["name"], "qty": to_item_unit(q["qty"], q["unit"], s["unit"]),
                                "orig": orig}
                ctx["last_question"] = "offer_substitute"
                _set_ctx(sess, ctx)
                reply.customer.append(("offer_sub", {"item": Dual(q["said"], q["name"]), "sub": s["name"],
                                                     "price": s["price"], "unit": s["unit"]}))
                reply.thinking.append(think_text(f"{s['name']} ₹{fmt_num(s['price'])} ✓", "item", True))
                return await _after_owner(c, sess, reply, offer=True)
        if ans == "yes":
            it = next((x for x in items if x["id"] == q["item_id"]), None)
            if it:
                record = max(it["qty"] or 0, 0)
                await ledger.adjust(c, it["name"], set_to=max(record, 0) + q["qty"], unit=it["unit"],
                                    reason="owner confirmed at counter (Speaky)")
                reply.system.append(L.say("sys_stock", ol, item=it["name"], qty=qty_words(q["qty"], it["unit"], ol)))
                ctx = _ctx(sess)
                ctx["confirmed"] = list(dict.fromkeys([*(ctx.get("confirmed") or []), it["id"]]))
                _set_ctx(sess, ctx)
                if money_numbers and money_numbers[-1] > 0 and money_numbers[-1] != it["price"]:
                    it["price"] = float(money_numbers[-1])  # "haan hai, 70 rupaye kilo"
                    await ledger.set_price(c, it["name"], sell=it["price"])
                amount = _add_line(sess, it, q["said"], q["qty"], "asked_owner")
                reply.customer.append(("line", {"item": Dual(q["said"], it["name"]), "qty": Q(q["qty"], it["unit"]),
                                                "amount": amount}))
        else:
            reply.customer.append(("not_available", {"item": Dual(q["said"], q["name"])}))
            if text and h and h.relay:
                reply.customer_free.append((h.relay, text))
    elif t in ("unknown", "price"):
        price = said_numbers[-1] if said_numbers else None
        if ans == "no" or not price:
            reply.customer.append(("not_available", {"item": Dual(q["said"], q["name"])}))
        else:
            unit = profiles.unit_of(q.get("unit") or "") or "pc"
            it_row = await ledger.resolve_item(c, q["name"], unit)
            it_row.sell_price = float(price)
            if not it_row.unit:
                it_row.unit = unit
            await c.db.flush()
            forget_catalog(sess.id)
            it = {"id": it_row.id, "key": it_row.key, "name": it_row.name, "aliases": it_row.aliases or [], "qty": None,
                  "unit": it_row.unit or unit, "price": float(price), "category": it_row.category or ""}
            ctx = _ctx(sess)
            ctx["confirmed"] = list(dict.fromkeys([*(ctx.get("confirmed") or []), it["id"]]))
            _set_ctx(sess, ctx)
            if t == "unknown":
                reply.system.append(L.say("sys_new_item", ol, item=it["name"], price=fmt_num(price)))
            qty = to_item_unit(q["qty"] or 1, q.get("unit") or "", it["unit"])
            amount = _add_line(sess, it, q["said"], qty, "asked_owner")
            reply.customer.append(("line", {"item": Dual(q["said"], it["name"]), "qty": Q(qty, it["unit"]),
                                            "amount": amount}))
    elif t == "credit":
        total = basket_totals(sess)["total"]
        half = chip == "half" or (not chip and _has(text, L.HALF_WORDS))
        ctx = _ctx(sess)
        if half:
            now = round(total / 2, 2)
            ctx["split"] = {"mode": "split", "now": now, "later": round(total - now, 2), "awaiting": True}
            ctx["last_question"] = "accept_split"
            reply.customer.append(("credit_split", {"now": now, "later": round(total - now, 2)}))
        elif ans == "yes":
            ctx["split"] = {"mode": "credit", "now": 0.0, "later": total, "awaiting": False, "accepted": True}
            reply.customer.append(("credit_yes", {"amount": total}))
        else:
            ctx.pop("split", None)
            reply.customer.append(("credit_no", {}))
        _set_ctx(sess, ctx)
        if half:
            return await _after_owner(c, sess, reply, offer=True)
    elif t == "discount":
        amount = said_numbers[-1] if said_numbers and ans != "no" else None
        total = basket_totals(sess)["gross"]
        if amount and ("%" in text or _has(text, ("percent", "pratishat", "टक्के", "प्रतिशत"))):
            amount = round(total * amount / 100, 2)
        if amount and 0 < amount < total:
            ctx = _ctx(sess)
            ctx["discount"] = float(amount)
            _set_ctx(sess, ctx)
            reply.customer.append(("discount_yes", {"amount": float(amount), "total": basket_totals(sess)["total"]}))
        else:
            reply.customer.append(("discount_no", {}))
    else:  # other: the owner's own words go to the customer
        if h and h.relay:
            reply.customer_free.append((h.relay, text))
        elif text:
            reply.customer.append(("owner_says", {"text": text}))
        else:
            reply.customer.append(("ok", {}))
    return await _after_owner(c, sess, reply)


async def _after_owner(c: C, sess: SpeakySession, reply: Reply, offer: bool = False) -> Reply:
    """Next queued question, or back to the customer ("anything else?")."""
    ctx = _ctx(sess)
    queue = list(ctx.get("queue") or [])
    if queue:
        q = queue.pop(0)
        ctx["queue"] = queue
        _set_ctx(sess, ctx)
        if q["type"] == "credit":
            q["total"] = basket_totals(sess)["total"]
        _ask(reply, sess, q)
        reply.customer.append(("hold", {}))
        reply.thinking.append(think("t_ask", sess.owner_lang, "ask"))
        return reply
    if not offer:
        reply.customer.append(("anything_else", {}))
        ctx = _ctx(sess)
        ctx["last_question"] = "anything_else"
        _set_ctx(sess, ctx)
    reply.thinking.append(think("t_tell", sess.owner_lang, "tell"))
    reply.next_mic, reply.state = "customer", "CUSTOMER_LISTENING"
    return reply


# ── wrap-up and handover ──────────────────────────────────────────────────────────────────
def lang_name(code: str, in_lang: str) -> str:
    p = PACKS.get((code or "").split("_")[0])
    if p is None:
        return code
    return p.native if in_lang not in ("en",) else p.name


def handover(sess: SpeakySession, person: Person | None) -> dict:
    """The whole order explained to the owner in the owner's language (card + spoken text)."""
    ol = sess.owner_lang
    b = basket_json(sess)
    ctx = sess.context_json or {}
    lines, spoken = [], [L.say("handover_head", ol, lang=lang_name(sess.customer_lang or ol, ol))]
    item_words = []
    for l in b["lines"]:
        note = L.say("handover_sub", ol, orig=l["sub_for"]) if l.get("sub_for") else ""
        lines.append({"name": l["name"], "qty": l["qty_display"], "amount": l["amount"], "note": note,
                      "status": l.get("status") or "in_stock"})
        item_words.append(f"{l['name']} {l['qty_display']} ₹{fmt_num(l['amount'])}" + (f" {note}" if note else ""))
    if item_words:
        spoken.append(", ".join(item_words) + ".")
    if b["discount"]:
        spoken.append(L.say("handover_discount", ol, amount=fmt_num(b["discount"])))
    spoken.append(L.say("handover_total", ol, total=fmt_num(b["total"])))
    split = ctx.get("split") or {}
    open_requests = []
    payment = "cash"
    if split.get("mode") == "split" and split.get("accepted") is not False:
        now = round(b["total"] / 2, 2)
        split = {**split, "now": now, "later": round(b["total"] - now, 2)}
        spoken.append(L.say("handover_split", ol, now=fmt_num(split["now"]), later=fmt_num(split["later"])))
        open_requests.append(L.say("handover_split", ol, now=fmt_num(split["now"]), later=fmt_num(split["later"])))
        payment = "split"
    elif split.get("mode") == "credit":
        spoken.append(L.say("handover_credit", ol, total=fmt_num(b["total"])))
        open_requests.append(L.say("handover_credit", ol, total=fmt_num(b["total"])))
        payment = "credit"
    who = L.say("known_customer", ol, name=person.name, balance="").split(",")[0] if person else \
        L.say("new_customer", ol)
    return {"title": L.say("order_ready", ol), "customer_lang": sess.customer_lang or ol,
            "customer_lang_name": lang_name(sess.customer_lang or ol, ol), "customer": who,
            "known": person is not None, "lines": lines, "gross": b["gross"], "discount": b["discount"],
            "total": b["total"], "split": split if payment == "split" else None, "payment": payment,
            "open_requests": open_requests, "text": " ".join(spoken), "working": b["working"]}


async def wrap_up(c: C, sess: SpeakySession, reply: Reply) -> None:
    b = basket_totals(sess)
    reply.customer.append(("total_wait", {"total": b["total"]}))
    reply.handover = handover(sess, c.person_by_id(sess.person_id))
    reply.state, reply.next_mic = "HANDOVER", "owner"
    reply.thinking.append(think("t_tell", sess.owner_lang, "tell"))


# ── turns ─────────────────────────────────────────────────────────────────────────────────
def sounds_unfinished(text: str) -> bool:
    """"…ani", "…aur", "…mattu", "…um" at the end: the speaker was not done. A number at the end
    is NOT unfinished ("Parle-G hai, price 10" is a complete answer)."""
    words = _norm(text).split()
    return bool(words) and words[-1] in {w.lower() for w in L.UNFINISHED_ENDINGS}


def _lock_language(sess: SpeakySession, detected: str) -> None:
    """The first customer turn locks the language; two turns in a row in another language
    (a clear switch) change it."""
    d = (detected or "").split("-")[0].lower()
    if not d or d not in PACKS:
        if not sess.customer_lang:
            sess.customer_lang = sess.owner_lang
        return
    if not sess.customer_lang:
        sess.customer_lang = d
        return
    if d == sess.customer_lang:
        ctx = _ctx(sess)
        ctx.pop("switch", None)
        _set_ctx(sess, ctx)
        return
    ctx = _ctx(sess)
    sw = ctx.get("switch") or {}
    if sw.get("lang") == d and sw.get("n", 0) >= 1:
        sess.customer_lang = d
        ctx.pop("switch", None)
    else:
        ctx["switch"] = {"lang": d, "n": (sw.get("n", 0) + 1) if sw.get("lang") == d else 1}
    _set_ctx(sess, ctx)


def result(sess: SpeakySession, reply: Reply, turn: dict | None = None) -> dict:
    """The /turn response the phone renders: captions, speech, owner card, basket, next mic."""
    cl = sess.customer_lang or sess.owner_lang
    ol = sess.owner_lang
    customer_text = " ".join([t for t, _ in reply.customer_free] + [compose(reply.customer, cl, "c")]).strip()
    owner_gloss = " ".join([g for _, g in reply.customer_free if g] + [compose(reply.customer, ol, "o")]).strip()
    speak = speak_list(reply.customer, reply.customer_free, cl) if reply.customer or reply.customer_free else []
    if reply.owner_question:
        speak.append({"to": "owner", "lang": ol, "text": reply.owner_question["text"]})
    if reply.handover:
        speak.append({"to": "owner", "lang": ol, "text": reply.handover["text"]})
    if reply.owner_note:
        speak.append({"to": "owner", "lang": ol, "text": reply.owner_note})
    sess.state = reply.state
    return {"session_id": sess.id, "state": reply.state, "customer_lang": cl, "owner_lang": ol,
            "customer_lang_name": lang_name(cl, ol), "turn": turn,
            "ai": {"customer_text": customer_text, "owner_gloss": owner_gloss} if customer_text else None,
            "owner_question": reply.owner_question, "owner_note": reply.owner_note, "handover": reply.handover,
            "basket": basket_json(sess), "speak": speak, "thinking": reply.thinking, "system": reply.system,
            "next_mic": reply.next_mic, "understood": reply.understood,
            "labels": {"listening": L.say("listening", cl), "wait": L.say("wait", cl)}}


async def turn(c: C, sess: SpeakySession, speaker: str, text: str, detected: str = "",
               latency: dict | None = None) -> dict:
    """A turn given as text (typed, tests, the no-AI path)."""
    t0 = time.monotonic()
    if sess.state in ("BILL_DONE", "CLOSED"):
        raise SheetError("This conversation is finished")
    text = (text or "").strip()[:1000]
    if speaker == "customer":
        _lock_language(sess, detected)
    items = await catalog(c, sess.id)
    h = await understand(c, sess, items, text, speaker)
    return await _core(c, sess, speaker, text, detected, h, items, t0, latency)


async def turn_audio(c: C, sess: SpeakySession, speaker: str, wav: bytes, latency: dict | None = None) -> dict:
    """A turn given as audio: Gemini hears and understands it in one call. A sentence that
    ends unfinished ("…ani") is kept and joined to the next part instead of being answered."""
    t0 = time.monotonic()
    if sess.state in ("BILL_DONE", "CLOSED"):
        raise SheetError("This conversation is finished")
    items = await catalog(c, sess.id)
    text, lang, h = await hear(c, sess, items, wav, speaker)
    ctx = _ctx(sess)
    prefixes = dict(ctx.get("prefix") or {})
    if sounds_unfinished(text) and not prefixes.get(speaker):
        prefixes[speaker] = text
        ctx["prefix"] = prefixes
        _set_ctx(sess, ctx)
        await c.db.commit()
        return {"session_id": sess.id, "state": sess.state, "continue": True, "next_mic": speaker,
                "turn": {"speaker": speaker, "text": text, "partial": True, "lang": lang}, "speak": [],
                "basket": basket_json(sess), "thinking": [], "system": [], "ai": None, "owner_question": None,
                "handover": None, "customer_lang": sess.customer_lang or sess.owner_lang, "owner_lang": sess.owner_lang}
    if prefixes.pop(speaker, None) is not None:
        ctx["prefix"] = prefixes
        _set_ctx(sess, ctx)
    if speaker == "customer":
        _lock_language(sess, lang)
    return await _core(c, sess, speaker, text, lang, h, items, t0, {**(latency or {}),
                                                                   "ears_brain": int((time.monotonic() - t0) * 1000)})


SPEAKY_MODES = ("retail_counter", "interpreter", "tailor_intake")
LOWER_GARMENTS = {"pant", "pants", "trouser", "salwar", "pyjama", "jeans", "skirt", "lehenga", "सलवार", "पैंट"}


def _intake_parse(c: C, text: str, it: dict) -> dict:
    """Garment (order items + rate card), measurements (MEASURE_FIELDS words + number) and delivery day
    from what the customer said; only what was said is kept (numbers as said)."""
    from app.services import profiles
    from app.services.finale_voice import _due_from
    from app.services.personas import MEASURE_FIELDS

    low = " ".join(text.lower().split())
    orders = next(iter(c.kinds("order")), None)
    garments = [g.lower() for g in ((orders.spec.get("items") if orders else None) or [])] + \
        list(profiles.rate_card(c.biz).keys())
    for g in garments:
        if re.search(rf"(?<![\wऀ-ॿ]){re.escape(g)}(?![\wऀ-ॿ])", low):
            it["garment"] = profiles.garment_key(c.biz, g)
            break
    meas = dict(it.get("measurements") or {})
    for f in MEASURE_FIELDS:
        for w in f["words"]:
            m = re.search(rf"(?<![\wऀ-ॿ]){re.escape(w)}\s*[:\-]?\s*(\d+(?:\.\d+)?)", low)
            if m:
                meas[f["key"]] = float(m.group(1))
                break
    it["measurements"] = meas
    due = _due_from(text)
    if due:
        it["due"] = due
    return it


def _intake_needed(garment: str) -> list[str]:
    return ["waist", "length"] if garment in LOWER_GARMENTS else ["chest", "length"]


def _field_labels(keys: list[str], lang: str) -> str:
    """Measurement names in the customer's language (built-in hi / mr / en, else the language pack)."""
    from app.services.config import text_in
    from app.services.personas import MEASURE_FIELDS

    by = {f["key"]: f["label"] for f in MEASURE_FIELDS}
    return ", ".join(text_in(by[k], lang)[0] for k in keys if k in by)


def _intake(c: C, sess: SpeakySession, speaker: str, text: str, h: Heard, reply: Reply) -> None:
    """Tailor intake (PLAN U4): the customer describes the garment; Speaky quotes the rate card and asks
    for the measurements it lacks; the owner's words are relayed. Ends ready for the owner's approval
    (a draft order + measurements, never a bill)."""
    from app.services import profiles

    if speaker == "owner":
        _interpret(sess, speaker, text, h, reply)
        reply.state = "INTAKE"
        return
    ctx = _ctx(sess)
    it = _intake_parse(c, text, dict(ctx.get("intake") or {}))
    garment = it.get("garment")
    reply.state, reply.next_mic = "INTAKE", "customer"
    if not garment:
        reply.customer.append(("intake_which", {}))
    else:
        orders = next(iter(c.kinds("order")), None)
        price = profiles.rate_card(c.biz, ((orders.settings if orders else {}) or {}).get("rates")).get(garment)
        if price and not it.get("quoted"):
            reply.customer.append(("intake_quote", {"garment": garment, "price": float(price)}))
            it["quoted"], it["price"] = True, float(price)
        missing = [k for k in _intake_needed(garment) if k not in it["measurements"]]
        if missing:
            reply.customer.append(("intake_need", {"fields": _field_labels(missing, sess.customer_lang or "hi")}))
        else:
            reply.customer.append(("intake_done", {"garment": garment}))
            sizes = ", ".join(f"{k} {fmt_num(v)}" for k, v in it["measurements"].items())
            reply.owner_note = " · ".join(x for x in (garment, sizes, it.get("due", ""),
                                                      fmt_money(it["price"]) if it.get("price") else "") if x)
            reply.state, reply.next_mic, it["ready"] = "INTAKE_READY", "owner", True
    ctx["intake"] = it
    _set_ctx(sess, ctx)


def speaky_mode(biz: Business) -> str:
    """Speaky's mode (D41, PLAN U4): the owner's choice in Speaky settings, else the type's default
    (preset `speaky_mode`: interpreter for contractor and dairy), else retail_counter (today's counter,
    Kirana and tailor unchanged). tailor_intake is chosen by the owner."""
    from app.services import profiles

    mode = shop_settings(biz).get("mode") or profiles.of_persona_speaky_mode(biz.persona) or "retail_counter"
    return mode if mode in SPEAKY_MODES else "retail_counter"


def _interpret(sess: SpeakySession, speaker: str, text: str, h: Heard, reply: Reply) -> None:
    """Interpreter mode: the other person's words reach the owner in the owner's language; the owner's
    reply reaches them in theirs. Numbers only as said (the same guard as every relay)."""
    reply.state = "INTERPRETING"
    if speaker == "owner":
        if h.relay:
            reply.customer_free.append((h.relay, text))
        elif text:
            reply.customer.append(("owner_says", {"text": text}))
        reply.next_mic = "customer"
    else:
        reply.owner_note = h.meaning or text  # without AI: their own words, never a guess
        reply.next_mic = "owner"


async def _core(c: C, sess: SpeakySession, speaker: str, text: str, detected: str, h: Heard, items: list[dict],
                t0: float, latency: dict | None) -> dict:
    reply = Reply()
    reply.thinking.append(think("t_listen", sess.owner_lang, "listen"))
    ctx = _ctx(sess)
    mode = speaky_mode(c.biz)
    if mode == "interpreter":
        _interpret(sess, speaker, text, h, reply)
    elif mode == "tailor_intake":
        _intake(c, sess, speaker, text, h, reply)
    elif speaker == "owner":
        if ctx.get("pending"):
            reply = await owner_answer(c, sess, items, text=text, h=h)
            reply.thinking.insert(0, think("t_listen", sess.owner_lang, "listen"))
        elif sess.state == "HANDOVER":
            reply = await _handover_voice(c, sess, items, text, h)
            if reply.state == "APPROVE":  # the owner said "haan" at the handover = approve
                c.db.add(SpeakyTurn(business_id=c.biz.id, session_id=sess.id, speaker="owner", text_original=text,
                                    lang=sess.owner_lang, intents_json=["approve"]))
                done = await approve(c, sess)
                return {**result(sess, Reply(state="BILL_DONE", next_mic="none")), "approved": done,
                        "speak": done["speak"], "state": "BILL_DONE"}
        else:
            # The owner took over: add what they said to the basket, or tell the customer.
            reply.state = "OWNER_INTERRUPT"
            if h.items:
                for m in h.items:
                    await _item_turn(c, sess, items, m, reply)
            elif h.relay:
                reply.customer_free.append((h.relay, text))
            elif text:
                reply.customer.append(("owner_says", {"text": text}))
            if not reply.owner_question:
                reply = await _after_owner(c, sess, reply)
    else:
        await _customer_turn(c, sess, text, items, h, reply)
    ms = int((time.monotonic() - t0) * 1000)
    row = SpeakyTurn(business_id=c.biz.id, session_id=sess.id, speaker=speaker, text_original=text,
                     lang=(detected or (sess.customer_lang if speaker == "customer" else sess.owner_lang) or ""),
                     text_owner_lang=h.meaning or (text if speaker == "owner" else ""),
                     intents_json=h.intents, facts_json=reply.thinking,
                     owner_question_json=reply.owner_question, latency_ms_json={**(latency or {}), "brain": ms})
    c.db.add(row)
    ai_row = None
    out = result(sess, reply, {"speaker": speaker, "text": text, "meaning": h.meaning if speaker == "customer" else "",
                               "lang": row.lang})
    if out["ai"]:
        ai_row = SpeakyTurn(business_id=c.biz.id, session_id=sess.id, speaker="ai",
                            text_customer_lang=out["ai"]["customer_text"], text_owner_lang=out["ai"]["owner_gloss"],
                            lang=out["customer_lang"])
        c.db.add(ai_row)
    await c.db.commit()
    return out


async def _handover_voice(c: C, sess: SpeakySession, items: list[dict], text: str, h: Heard) -> Reply:
    """At the handover the owner says "haan" (bill), or "badlo: jeera hata do / tel 2 litre"."""
    reply = Reply(state="HANDOVER", next_mic="owner")
    ops = docflow.parse_edit(text, [{"name": b["name"], "qty": b["qty"], "unit": b["unit"], "rate": b["rate"]}
                                    for b in sess.basket_json or []])
    if ops:
        apply_edits(sess, ops)
        reply.handover = handover(sess, c.person_by_id(sess.person_id))
        return reply
    if h.items:
        for m in h.items:
            await _item_turn(c, sess, items, m, reply)
        if not reply.owner_question:
            reply.handover = handover(sess, c.person_by_id(sess.person_id))
            reply.state, reply.next_mic = "HANDOVER", "owner"
        reply.customer = [p for p in reply.customer if p[0] != "anything_else"]
        return reply
    if h.answer == "yes":
        reply.state, reply.next_mic = "APPROVE", "none"
        return reply
    reply.handover = handover(sess, c.person_by_id(sess.person_id))
    return reply


def record(c: C, sess: SpeakySession, speaker: str, text: str, out: dict) -> None:
    """Keep a chip answer and Speaky's reply in the conversation history."""
    if text:
        c.db.add(SpeakyTurn(business_id=c.biz.id, session_id=sess.id, speaker=speaker, text_original=text,
                            lang=sess.owner_lang, owner_answer_json={"chip": text}))
    if out.get("ai"):
        c.db.add(SpeakyTurn(business_id=c.biz.id, session_id=sess.id, speaker="ai",
                            text_customer_lang=out["ai"]["customer_text"], text_owner_lang=out["ai"]["owner_gloss"],
                            lang=out["customer_lang"]))


def apply_edits(sess: SpeakySession, ops: list[dict]) -> None:
    """docflow edit ops ({op: set_qty|set_rate|remove|add, index...}) on the basket."""
    basket = list(sess.basket_json or [])
    lines = [{"name": b["name"], "qty": b["qty"], "unit": b["unit"], "rate": b["rate"]} for b in basket]
    from app.models import Document

    doc = Document(lines_json=lines, discount=0, advance=0, paid=0, data_json={})
    if docflow.apply_ops(doc, ops):
        new = []
        for l in doc.lines_json or []:
            old = next((b for b in basket if b["name"] == l["name"]), None)
            new.append({**(old or {"item_id": None, "said": l["name"], "status": "in_stock", "sub_for": ""}),
                        "name": l["name"], "qty": float(l["qty"]), "unit": l.get("unit") or "", "rate": float(l["rate"])})
        sess.basket_json = new


# ── session ───────────────────────────────────────────────────────────────────────────────
async def open_session(c: C, mode: str = "app", person_id: str | None = None,
                       owner_lang: str = "") -> SpeakySession:
    """owner_lang: the language the owner chose to speak in the app; the business's primary
    language when it is empty or not one Speaky knows."""
    person = c.person_by_id(person_id) if person_id else None
    ol = (owner_lang or "").split("_")[0].lower()
    sess = SpeakySession(business_id=c.biz.id, person_id=person.id if person else None,
                         owner_lang=ol if ol in PACKS else c.lang,
                         customer_lang=(person.preferred_language.split("_")[0] if person and person.preferred_language
                                        else ""), mode=mode if mode in ("bubble", "app", "counter") else "app",
                         state="WELCOME", basket_json=[], context_json={})
    c.db.add(sess)
    await c.db.flush()
    return sess


async def get_session(c: C, session_id: str) -> SpeakySession:
    sess = await c.db.get(SpeakySession, session_id)
    if sess is None or sess.business_id != c.biz.id:
        raise NotFound("Session not found")
    return sess


def session_json(sess: SpeakySession) -> dict:
    return {"id": sess.id, "state": sess.state, "owner_lang": sess.owner_lang, "customer_lang": sess.customer_lang,
            "mode": sess.mode, "person_id": sess.person_id, "basket": basket_json(sess),
            "pending": bool((sess.context_json or {}).get("pending")), "outcome": sess.outcome,
            "document_id": sess.document_id}


def dictionary_context(c: C, items: list[dict]) -> list[str]:
    words: list[str] = []
    for it in items:
        words.append(it["name"])
        words.extend((it.get("aliases") or [])[:8])
    words.extend(p.name for p in sorted(c.people, key=lambda p: p.created_at or now_ist(), reverse=True)[:40])
    return list(dict.fromkeys(w for w in words if w and len(w) < 40))[:150]


def phrase_manifest(langs: list[str]) -> list[dict]:
    return [{"lang": lg, "key": k, "text": L.say(k, lg)} for lg in langs for k in L.CACHED]


def welcome(langs: list[str], owner_lang: str) -> dict:
    return {"headlines": [{"lang": lg, "text": L.say("welcome", lg)} for lg in langs],
            "owner_hint": L.say("owner_hint", owner_lang),
            "listening": {lg: L.say("listening", lg) for lg in langs}}


async def approve(c: C, sess: SpeakySession, payment: str = "") -> dict:
    """Owner approved: one bill through the bill agent (owner + customer language), stock out,
    payment / udhaar booked, the customer's language saved. Idempotent per session."""
    if sess.document_id:
        doc = await docflow.get(c, sess.document_id)
        return {"document": docflow.doc_json(c, doc), "already": True}
    ctx = _ctx(sess)
    if speaky_mode(c.biz) == "tailor_intake":
        return await _approve_intake(c, sess, ctx)
    if not sess.basket_json:
        raise SheetError("The basket is empty")
    split = ctx.get("split") or {}
    payment = payment or ("split" if split.get("mode") == "split" and split.get("accepted") is not False
                          else "credit" if split.get("mode") == "credit" else "cash")
    if payment not in ("cash", "upi", "credit", "split"):
        raise SheetError("Payment must be cash, upi, credit or split")
    person = c.person_by_id(sess.person_id)
    if person is None and (payment in ("credit", "split") or ctx.get("customer_name")):
        name = ctx.get("customer_name") or f"Grahak {lang_name(sess.customer_lang or sess.owner_lang, 'en')} " \
                                            f"{now_ist().strftime('%d %b %H:%M')}"
        person = next((p for p in c.people if p.name.lower() == name.lower()), None)
        if person is None:
            person = Person(business_id=c.biz.id, name=name, role="customer")
            c.db.add(person)
            await c.db.flush()
            c.people.append(person)
    totals = basket_totals(sess)
    paid = 0.0
    if payment == "split":
        paid = round(totals["total"] / 2, 2)
    kind = docflow.default_kind(c)
    notes = []
    for b in sess.basket_json:
        if b.get("sub_for"):
            notes.append(f"{b['name']} ({b['sub_for']})")
    data = {"source": "speaky", "speaky_session": sess.id, "customer_language": sess.customer_lang, "notes": notes}
    doc = await docflow.create(c, kind, person, [{"name": b["name"], "qty": b["qty"], "unit": b["unit"],
                                                  "rate": b["rate"]} for b in sess.basket_json],
                               discount=ctx.get("discount") or 0, paid=paid, data=data)
    await docflow.finalize(c, doc, how="speaky", payment="credit" if payment == "split" else payment)
    await customer_copy(c, doc, sess.customer_lang)
    if person is not None and sess.customer_lang:
        person.preferred_language = sess.customer_lang
        sess.person_id = person.id
    sess.document_id = doc.id
    sess.outcome = "bill"
    sess.state = "BILL_DONE"
    sess.ended_at = now_ist()
    forget_catalog(sess.id)
    await c.db.commit()
    cl = sess.customer_lang or sess.owner_lang
    dj = docflow.doc_json(c, doc)
    return {"document": dj, "payment": payment,
            "paid": paid if payment == "split" else 0.0 if payment == "credit" else totals["total"],
            "due": dj["due"] if payment in ("credit", "split") else 0.0,
            "speak": [{"to": "customer", "lang": cl, "text": L.say("thanks", cl), "phrase_key": "thanks"}],
            "upi_id": c.biz.upi_id or "", "session": session_json(sess)}


async def _approve_intake(c: C, sess: SpeakySession, ctx: dict) -> dict:
    """Owner approved a tailor intake: the order (rate-card price, delivery day) and the measurements
    are saved for the customer, together (one Undo). No bill: that comes at delivery."""
    from app.services import tools

    it = ctx.get("intake") or {}
    if not it.get("ready"):
        raise SheetError("The order is not complete yet")
    if it.get("saved"):
        return {"order": it, "already": True, "speak": []}
    orders = next(iter(c.kinds("order")), None)
    meas = next(iter(c.kinds("measure")), None)
    if orders is None:
        raise SheetError("This business has no orders register")
    person = c.person_by_id(sess.person_id)
    name = person.name if person else (ctx.get("customer_name") or
                                       f"Grahak {lang_name(sess.customer_lang or sess.owner_lang, 'en')} "
                                       f"{now_ist().strftime('%d %b %H:%M')}")
    price = float(it.get("price") or 0)
    items = [{"register_id": orders.id, "person": name, "amount": price, "delta": price,
              "values": {"item": it["garment"], "qty": 1, "price": price, "due": it.get("due", ""),
                         "status": "pending", "source": "speaky"}, "confidence": 1.0}]
    if meas is not None and it.get("measurements"):
        items.append({"register_id": meas.id, "person": name, "amount": 0, "delta": 0,
                      "values": dict(it["measurements"]), "confidence": 1.0})
    await tools.save_entries(c, items)
    it["saved"] = True
    ctx["intake"] = it
    _set_ctx(sess, ctx)
    sess.state = "ORDER_DONE"
    await c.db.commit()
    return {"order": it, "speak": [{"to": "owner", "lang": sess.owner_lang,
                                    "text": f"{name} · {it['garment']} · {fmt_money(price)}"}]}


async def customer_copy(c: C, doc, customer_lang: str) -> str:
    """The bill again with headings in the customer's language (hi / mr / en templates; other
    languages get English headings). Stored next to the owner's copy."""
    cl = base_lang(customer_lang or "")
    if not customer_lang or cl == base_lang(c.lang):
        return ""
    res = docflow.totals(doc)
    s = res.lines[-1]
    lines = [l for l in res.lines if "name" in l]
    headers, rows = documents.bill_table([{**l, "price": l["rate"]} for l in lines], cl)
    person = c.person_by_id(doc.person_id)
    biz = {"name": c.biz.name, "city": c.biz.city, "state": c.biz.state, "phone": c.biz.phone, "upi_id": c.biz.upi_id}
    html = documents.render_html(doc.kind or "sale_bill", cl, PACKS.get(customer_lang, PACKS["hi"]).rtl, biz,
                                 person.name if person else "", "", headers, rows, s["gross"], s["paid"], s["due"],
                                 res.working, number=(doc.data_json or {}).get("number", ""),
                                 notes=list((doc.data_json or {}).get("notes") or []))
    path = await documents.store(f"{doc.id}-customer", html)
    data = dict(doc.data_json or {})
    data["customer_copy"] = path
    doc.data_json = data
    return path


async def cancel(c: C, sess: SpeakySession) -> None:
    if sess.outcome == "bill":
        raise SheetError("A bill was already made; cancel the bill instead")
    sess.outcome, sess.state, sess.ended_at = "cancelled", "CLOSED", now_ist()
    forget_catalog(sess.id)
    await c.db.commit()


def remove_line(sess: SpeakySession, index: int) -> None:
    basket = list(sess.basket_json or [])
    if not 0 <= index < len(basket):
        raise SheetError("No such line")
    basket.pop(index)
    sess.basket_json = basket


async def purge(db, days: int) -> None:
    """Turns are deleted after N days unless their session ended in a bill."""
    cutoff = now_ist() - timedelta(days=days)
    old = select(SpeakySession.id).where(SpeakySession.started_at < cutoff, SpeakySession.outcome.is_distinct_from("bill"))
    await db.execute(delete(SpeakyTurn).where(SpeakyTurn.session_id.in_(old)))
    await db.execute(delete(SpeakySession).where(SpeakySession.started_at < cutoff,
                                                 SpeakySession.outcome.is_distinct_from("bill")))
