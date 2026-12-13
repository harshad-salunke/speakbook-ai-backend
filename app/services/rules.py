"""Rules engine: the fast, offline layer of the orchestrator (< 50 ms, no network).

Turns one spoken sentence (any mix of Hindi / Marathi / English, Latin or Devanagari) into
Intents: entries to save, questions to answer with code, bills, undo, or a follow-up when a
detail is missing. Anything it is unsure about returns confidence < 0.6 and the orchestrator
hands the turn to Gemini.

Pure functions: register specs, people names and screen context in, Intents out.
"""

import difflib
import re
from dataclasses import dataclass, field

from app.services import personas as P
from app.services.numbers import UNIT_WORDS, Tok, tokenize
from app.services.store import name_score

CONJ = {"aur", "and", "और", "आणि", "ani", "phir", "fir", "then", "तथा", "तसेच"}
CONTEXT_PRONOUNS = {"iska", "iski", "iske", "inka", "inki", "inke", "uska", "uski", "uske", "इसका", "इसकी",
                    "इसके", "इनका", "इनकी", "उसका", "उसकी", "याचे", "याची", "याचा", "ह्याचे", "हिचे", "हिचा",
                    "त्याचे", "इसको", "isko", "inko", "this", "his", "her", "iss"}
CASE_MARKERS = {"ne", "ko", "ka", "ki", "ke", "se", "la", "ji", "chi", "che", "cha", "kade", "kadun",
                "ने", "को", "का", "की", "के", "से", "ला", "जी", "ची", "चे", "चा", "कडे", "कडून", "ना"}
DEV_SUFFIXES = ("कडून", "कडे", "ने", "ला", "चे", "ची", "चा", "ना", "जी", "चं")
Q_WORDS = {"kitna", "kitne", "kitni", "kiti", "kitnа", "kya", "kaun", "kiska", "kiske", "kiski", "kisko", "kisne",
           "kisse", "kaunsa", "kab", "how", "what", "who", "which", "whose", "batao", "bata", "bolo", "sango",
           "kona", "konache", "konala", "किती", "कितना", "कितने", "कितनी", "क्या", "कौन", "किसका", "किसके",
           "किसकी", "किसको", "किसे", "किसने", "कोणाचे", "कोणाला", "कोणी", "कोण", "बताओ", "बताइए", "सांगा", "?"}
WHO_WORDS = {"kiska", "kiske", "kiski", "kisko", "kisse", "kis", "who", "whose", "kaun", "kona", "konache",
             "konala", "konakade", "किसका", "किसके", "किसकी", "किसको", "किसे", "किससे", "कौन", "कोणाचे", "कोणाला",
             "कोणाकडे", "कोण", "sabka", "sabke", "सबका"}
OWE_WORDS = {"baaki", "baki", "bakaya", "pending", "due", "udhaar", "udhar", "lena", "owe", "owes", "balance",
             "बाकी", "बकाया", "उधार", "उधारी", "लेना", "घ्यायचे", "hisaab", "hisab", "हिसाब", "हिशोब"}
PAY_WORDS = {"dena", "dene", "देना", "द्यायचे", "payable", "pay"}
SMALL_TALK = ["hey", "hi", "hello", "helo", "namaste", "namaskar", "नमस्ते", "नमस्कार", "हैलो", "हेलो",
              "how are you", "what are you doing", "what's up", "whats up", "who are you", "what can you do",
              "kaise ho", "kya kar rahe", "kya haal", "tum kaun", "aap kaun", "kya kar sakte",
              "कैसे हो", "क्या कर रहे", "क्या हाल", "तुम कौन", "आप कौन", "कसा आहेस", "काय करतोस", "काय चाललंय",
              "good morning", "good evening", "good night", "thank you", "thanks", "dhanyavad", "shukriya",
              "धन्यवाद", "शुक्रिया", "ok", "okay", "theek hai", "ठीक है",
              "good afternoon", "good day", "bye", "goodbye", "see you", "thank u", "thanku", "thx",
              "suprabhat", "shubh prabhat", "सुप्रभात", "शुभ प्रभात", "ram ram", "राम राम", "jai shri krishna",
              "kaise hain", "कैसे हैं", "aap kaise", "kasa aahes", "kase aahat", "कसे आहात", "कसं काय",
              "abhaar", "आभार", "great", "nice", "awesome", "bahut accha", "बहुत अच्छा", "छान", "mast"]
# "What can you do?" / "help": answered with what this business's SpeakBook can do.
HELP_PHRASES = ["what can you do", "what do you do", "can you help", "help me", "how can you help", "kya kar sakte",
                "kya kya kar", "madad", "मदद", "क्या कर सकते", "क्या-क्या कर", "काय करू शकतोस", "काय करू शकता",
                "मदत", "who are you", "tum kaun", "aap kaun", "तुम कौन", "आप कौन", "तू कोण", "what are your features"]
# Words that only decorate a greeting ("hey there", "good morning ji", "thank you so much bhai").
_CHAT_FILLER = {"ji", "jee", "sir", "madam", "bhai", "bhaiya", "dost", "yaar", "speakbook", "speaky", "there", "dear",
                "to", "you", "too", "u", "so", "very", "much", "a", "and", "have", "nice", "day", "all", "sab", "sabko",
                "aap", "aapko", "bhi", "aur", "boss", "friend", "buddy", "again", "doing", "today", "aaj", "hope",
                "well", "fine", "i", "am", "im", "i'm", "main", "mai", "hoon", "hu", "badhiya", "sahi", "bahut",
                "जी", "भाई", "आप", "आपको", "भी", "और", "सब", "सबको", "मैं", "हूँ", "बढ़िया", "बहुत", "please", "pls",
                "its", "it's", "is", "the", "my", "me", "your", "for", "everything", "all", "everyone", "okay", "ok"}
CORRECTION_RX = re.compile(r"(\d+(?:\.\d+)?)\s*(?:nahi|nahin|nhi|नहीं|नही|nako|नको|ki jagah|ke badle|की जगह|के बदले|ऐवजी)"
                           r"\s*,?\s*(?:balki\s+|बल्कि\s+)?(\d+(?:\.\d+)?)")
CORRECTION_NOT_RX = re.compile(r"\bnot\s+(\d+(?:\.\d+)?)\s*,?\s*(?:but\s+|it\s+is\s+|it's\s+)?(\d+(?:\.\d+)?)")
UNDO_PHRASES = ["galat ho gaya", "galat hua", "wapas karo", "wapas lo", "undo", "cancel last", "pichla hata",
                "last entry hata", "hata do pichli", "गलत हो गया", "वापस करो", "पिछला हटा", "चूक झाली", "मागे घे",
                "रद्द कर", "remove last", "delete last"]
BILL_WORDS = {"bill", "बिल", "slip", "parchi", "पर्ची", "पावती", "invoice", "receipt"}
STATEMENT_WORDS = {"statement", "स्टेटमेंट", "khata", "खाता", "hisaab bhejo", "report", "रिपोर्ट"}
PAID_WORDS = {"advance", "एडवांस", "ॲडव्हान्स", "jama", "जमा", "paid", "mila", "mile", "मिले", "diye", "दिए"}
RATE_WORDS = {"rate", "bhav", "dar", "रेट", "भाव", "दर", "rs/", "per", "price", "prices", "mrp", "daam", "dam",
              "keemat", "kimat", "kimmat", "दाम", "कीमत", "किंमत", "मूल्य", "cost", "selling"}
RATE_AFTER = {"each", "per", "rs/", "prati", "pratyek", "प्रति", "har", "ek"}  # "10 each", "10 per packet"
# A price followed by one of these is the TOTAL paid for the quantity, not a per-unit rate:
# "10 kilo cheeni 400 mein" = ₹400 (was 10 × 400 = ₹4,000). "30 rupaye kilo" / "400 each" stay per unit.
TOTAL_AFTER = {"mein", "me", "mai", "में", "मे", "madhe", "madhye", "मध्ये", "मधे", "la", "ला", "total", "kul", "कुल",
               "एकूण", "ekun", "for"}
TOTAL_BEFORE = {"total", "kul", "कुल", "एकूण", "ekun", "for"}
# "aa gaya" = arrived: stock IN, although "gaya" alone is an out word ("10 kilo cheeni aa gaya" was −10).
ARRIVED_WORDS = ["aa gaya", "aa gaye", "aa gayi", "aa gai", "aa chuka", "aa chuke", "आ गया", "आ गए", "आ गई", "आ गयी",
                 "आ चुका", "आला आहे", "आले आहे"]
QTY_WORDS = {"quantity", "qty", "quantities", "nag", "नग", "मात्रा", "sankhya", "संख्या", "count"}
# Words that describe stock but are never the item's name ("inventory of biscuit with price 10").
STOCK_HINTS = {"inventory", "inventry", "stock", "maal", "माल", "स्टॉक", "इन्वेंटरी", "item", "items", "product",
               "products", "saman", "samaan", "सामान"}
ITEM_NOISE = STOCK_HINTS | QTY_WORDS | {"i", "i'm", "im", "have", "having", "has", "had", "with", "add", "added",
                                        "new", "purchase", "purchased", "bought", "buy", "got", "is", "are",
                                        "and", "of", "the", "our", "we", "shop", "store", "dukan", "dukaan"}
DATE_WORDS = {"tarikh", "taarikh", "tareekh", "date", "तारीख", "तारखेला", "tak", "तक", "पर्यंत"}
REGISTER_ADD = ["naya register", "new register", "register banao", "register bana", "नया रजिस्टर", "नवीन रजिस्टर"]
REGISTER_REMOVE = ["register hata", "register delete", "register remove", "रजिस्टर हटा", "रजिस्टर काढ"]
BILL_FILLER = {"banao", "bana", "banado", "bana do", "bhejo", "bhej", "bhejdo", "banaiye", "chahiye", "please",
               "बनाओ", "बना", "भेजो", "भेज", "बनवा", "पाठवा", "करो", "है", "का", "की", "के"}
DAY_SUMMARY_WORDS = {"hisaab", "hisab", "हिसाब", "हिशोब", "summary", "total", "kul", "कुल", "एकूण"}
LOW_STOCK_WORDS = {"khatam", "khtm", "kam", "low", "खत्म", "कम", "संपत"}
# "kya khatam ho raha hai": a low-stock question even without the word stock or an item name.
RUNNING_OUT = ["khatam ho raha", "khatam hone", "khatam ho gaya", "khatam hua", "khtm ho", "running out", "low stock",
               "out of stock", "खत्म हो रहा", "खत्म होने", "खत्म हो गया", "संपत आले", "संपत आहे", "संपले"]
# "sabse zyada kaun sa item bikta hai": best sellers, not low stock (finale audit BUG-11).
BEST_SELLER = ["sabse zyada bik", "sabse jyada bik", "sabse zyada bika", "sabse jyada bika", "zyada bikta", "jyada bikta",
               "zyada bikne", "jyada bikne", "best sell", "top sell", "most sold", "sells the most", "sell the most",
               "fast moving", "सबसे ज़्यादा बिक", "सबसे ज्यादा बिक", "ज़्यादा बिकता", "ज्यादा बिकता", "सर्वात जास्त विक",
               "जास्त विकल", "जास्त खपत"]
# "sabse zyada kaun sa item bikta hai": words may sit between "most" and "sells".
BEST_SELLER_RX = re.compile(r"(?:sabse|sab se|सबसे|सर्वात)\s+(?:zyada|jyada|jada|ज़्यादा|ज्यादा|जास्त).{0,30}?"
                            r"(?:bik|बिक|विक|खप|sell)")
DELIVERY_WORDS = {"delivery", "डिलीवरी", "डिलिव्हरी", "deliveries"}
SALARY_WORDS = {"salary", "pagar", "tankhwah", "vetan", "वेतन", "पगार", "तनख्वाह", "salary"}

STOPWORDS = {
    "main", "mai", "mera", "meri", "mere", "hum", "humara", "aaj", "kal", "abhi", "hai", "hain", "tha", "thi",
    "the", "ho", "hua", "hui", "hue", "gaya", "gayi", "gaye", "ka", "ki", "ke", "ko", "ne", "se", "me", "mein",
    "par", "pe", "to", "toh", "bhi", "na", "ek", "likh", "likho", "likhdo", "do", "de", "dena", "diya", "kar",
    "karo", "karna", "kardo", "please", "plz", "ji", "sir", "bhai", "bhaiya", "wala", "wali", "wale", "yeh",
    "ye", "woh", "wo", "is", "us", "a", "an", "of", "for", "to", "in", "on", "at", "my", "today", "rupaye",
    "rupees", "rs", "total", "kul", "aaya", "aaye", "aayi", "sab", "sabhi", "subah", "shaam", "bolo", "batao",
    "kitna", "kitne", "kitni", "kya", "hisaab", "naam", "sath", "saath", "liye", "liya",
    "lekar", "lena", "bas", "aapka", "aapki", "humne", "maine", "humko", "mujhe", "unko", "unhe",
    "मैं", "मेरा", "मेरी", "आज", "कल", "है", "हैं", "था", "थी", "थे", "हो", "का", "की", "के", "को", "ने", "से",
    "में", "पर", "तो", "भी", "लिख", "लिखो", "दो", "दे", "कर", "करो", "जी", "यह", "ये", "वो", "मी", "माझा", "माझी",
    "आहे", "आहेत", "होते", "होता", "झाले", "केले", "काल", "आणि", "पण", "तर", "ची", "चा", "चे", "ला", "ना", "नी",
    "रुपये", "रुपए", "एकूण", "कुल", "सकाळी", "संध्याकाळी", "सुबह", "शाम", "बोलो", "सांगा", "बताओ",
}


@dataclass
class RegSpec:
    """A register as the rules engine sees it: the profile spec + its DB id + settings."""
    id: str
    key: str
    kind: str
    spec: dict
    settings: dict = field(default_factory=dict)

    @property
    def words(self) -> list[str]:
        return [w.lower() for w in self.spec.get("words", [])]


@dataclass
class Draft:
    register: RegSpec
    person: str | None = None
    amount: float = 0.0
    delta: float = 0.0
    values: dict = field(default_factory=dict)
    problem: dict | None = None  # {"field", "value", "label"} when a value is out of range
    needs_person: bool = False


@dataclass
class Intent:
    kind: str
    person: str | None = None
    person_is_context: bool = False
    register: RegSpec | None = None
    period: str = ""
    month: int | None = None
    drafts: list[Draft] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    paid: float = 0.0
    amount: float | None = None
    value: float | None = None  # "correct": the new number (amount = the old one)
    options: list[str] = field(default_factory=list)
    text: str = ""
    confidence: float = 1.0


# ── helpers ───────────────────────────────────────────────────────────────────────────────
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def has_phrase(text: str, phrases) -> bool:
    for p in phrases:
        p = p.lower()
        if " " in p or not p.isascii():
            if p in text:
                return True
        elif re.search(rf"(?<![a-z]){re.escape(p)}(?![a-z])", text):
            return True
    return False


def _strip_dev_suffix(word: str) -> tuple[str, str]:
    if word.isascii():
        return word, ""
    for suf in DEV_SUFFIXES:
        # Keep at least 3 letters: "मीना" is a name, not "मी" + "ना".
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[: -len(suf)], suf
    return word, ""


def detect_period(text: str) -> tuple[str, int | None]:
    from app.services.calc import MONTHS

    for w in re.findall(r"[^\s,।.?!]+", text):
        if w in MONTHS:
            return "month", MONTHS[w]
    for period in ("week", "month", "yesterday", "today"):
        if has_phrase(text, P.PERIOD_WORDS[period]):
            return period, None
    return "", None


def sounds_like(word: str, candidates) -> bool:
    """Field words heard with a different spelling or script: chhaati ≈ chhati, चेस्ट ≈ chest."""
    from app.services.store import romanize, skeleton

    w = word.lower()
    if w in candidates:
        return True
    if len(w) < 3:
        return False
    sw, rw = skeleton(w), romanize(w)
    if len(sw) < 2:
        return False
    for c in candidates:
        c = c.lower()
        if " " in c or len(c) < 3:
            continue
        sc = skeleton(c)
        if sc == sw and difflib.SequenceMatcher(None, rw, romanize(c)).ratio() >= 0.7:
            return True
    return False


class Vocab:
    """Every word that is part of the business language (never a person's name)."""

    def __init__(self, regs: list[RegSpec]):
        words = set(STOPWORDS) | CONJ | Q_WORDS | OWE_WORDS | PAY_WORDS | BILL_WORDS | PAID_WORDS | RATE_WORDS
        words |= DATE_WORDS | DAY_SUMMARY_WORDS | LOW_STOCK_WORDS | DELIVERY_WORDS | SALARY_WORDS | CONTEXT_PRONOUNS
        words |= CASE_MARKERS | set(UNIT_WORDS) | ITEM_NOISE | RATE_AFTER - {"ek"}
        for group in P.PERIOD_WORDS.values():
            words |= {w.lower() for w in group}
        for phrase in P.MONEY_IN_WORDS + P.MONEY_OUT_WORDS + P.CREDIT_WORDS:
            words |= set(phrase.lower().split())
        for r in regs:
            words |= set(r.words)
            for k in ("in_words", "out_words", "set_words", "present_words", "absent_words", "half_words",
                      "morning_words", "evening_words", "items"):
                for phrase in r.spec.get(k, []):
                    words |= set(phrase.lower().split())
            for f in r.spec.get("fields", []):
                words |= {w.lower() for w in f.get("words", [])}
                words.add(f["key"])
        self.words = words
        self.field_words = {w.lower() for r in regs for f in r.spec.get("fields", []) for w in f.get("words", [])}

    def is_vocab(self, w: str) -> bool:
        base, _ = _strip_dev_suffix(w)
        return w in self.words or base in self.words or sounds_like(w, self.field_words)


# ── person detection ──────────────────────────────────────────────────────────────────────
@dataclass
class PersonHit:
    name: str | None
    is_context: bool = False
    marker: str = ""  # case marker that followed the name ("ne", "ko", "ला"…)
    index: int = -1


PLACE_MARKERS = {"pe", "par", "पर", "पे", "वर", "site", "साइट"}


def find_person(toks: list[Tok], vocab: Vocab, known: list[str], allow_unknown: bool = True) -> PersonHit:
    words = [t.text for t in toks]

    def is_place(i: int) -> bool:  # "Kothrud pe 8 mazdoor": a site, never a worker's name
        return i + 1 < len(words) and words[i + 1] in PLACE_MARKERS
    for i, w in enumerate(words):
        if w in CONTEXT_PRONOUNS:
            nxt = words[i + 1] if i + 1 < len(words) else ""
            return PersonHit(None, True, nxt if nxt in CASE_MARKERS else "", i)
    # Known people first. A multi-word name said in full ("Ramesh Patil", "Kamla Bai") is matched
    # as one span, before single words: otherwise "Patil ko" or "Bai ka" became a new person.
    for n in (3, 2):
        span_best: tuple[float, int, int] | None = None
        for i in range(len(toks) - n + 1):
            span = toks[i:i + n]
            if any(t.is_num or t.text in (",", ":", "।") for t in span) or is_place(i + n - 1):
                continue
            said = " ".join(_strip_dev_suffix(t.text)[0] if j == n - 1 else t.text for j, t in enumerate(span))
            for ki, k in enumerate(known):
                if len(k.split()) != n:
                    continue
                s = name_score(said, k)
                if s >= 0.9 and (span_best is None or s > span_best[0]):
                    span_best = (s, i + n - 1, ki)
        if span_best:
            _, i, ki = span_best
            return PersonHit(known[ki], False, _marker_after(toks, i), i)
    best: tuple[float, int, int] | None = None
    for i, t in enumerate(toks):
        if t.is_num or is_place(i):
            continue
        base, _ = _strip_dev_suffix(t.text)
        for k in known:
            for cand in (base, t.text):
                s = name_score(cand, k)
                if s >= 0.85 and (best is None or s > best[0]):
                    best = (s, i, known.index(k))
    if best:
        _, i, ki = best
        return PersonHit(known[ki], False, _marker_after(toks, i), i)
    if not allow_unknown:
        return PersonHit(None)
    # Unknown name: a non-vocab word followed by a case marker, or carrying a Devanagari suffix.
    for i, t in enumerate(toks):
        if t.is_num or vocab.is_vocab(t.text) or len(t.text) < 2 or t.text in (",", ":", "।") or is_place(i):
            continue
        base, suf = _strip_dev_suffix(t.text)
        if suf and not vocab.is_vocab(base):
            return PersonHit(_display(base, t), False, suf, i)
        marker = _marker_after(toks, i)
        if marker:
            return PersonHit(_display(t.text, t), False, marker, i)
    # Otherwise the first non-vocab word at the start of the clause ("Ramesh 250 udhaar").
    for i, t in enumerate(toks[:3]):
        if t.is_num or t.text in (",", ":", "।") or is_place(i):
            continue
        if not vocab.is_vocab(t.text) and len(t.text) >= 2 and not t.text.isdigit():
            return PersonHit(_display(t.text, t), False, "", i)
        break
    return PersonHit(None)


def _marker_after(toks: list[Tok], i: int) -> str:
    base, suf = _strip_dev_suffix(toks[i].text)
    if suf:
        return suf
    if i + 1 < len(toks) and toks[i + 1].text in CASE_MARKERS:
        return toks[i + 1].text
    return ""


def _display(word: str, tok: Tok) -> str:
    raw = tok.raw or word
    base, _ = _strip_dev_suffix(raw)
    return base[:1].upper() + base[1:] if base.isascii() else base


# ── register scoring ──────────────────────────────────────────────────────────────────────
def score_register(r: RegSpec, text: str, words: set[str]) -> float:
    s = 0.0
    for w in r.words:
        if (" " in w and w in text) or w in words or (not w.isascii() and len(w) >= 3 and any(x.startswith(w) for x in words)):
            s += 1.0
    if r.kind == "measure":
        s += sum(0.8 for f in r.spec.get("fields", []) if any(sounds_like(w, f.get("words", [])) for w in words))
    if r.kind == "quantity" and not r.spec.get("daily"):
        known = {it.lower() for it in r.spec.get("items", [])} | {str(k).lower() for k in
                                                                   ((r.settings or {}).get("prices") or {})}
        s += sum(0.9 for it in known if it in words)
        if any(UNIT_WORDS.get(w) for w in words):
            s += 0.3
        if words & STOCK_HINTS or (words & QTY_WORDS and words & RATE_WORDS):
            s += 1.0
    elif r.kind == "quantity":
        s += sum(0.9 for it in r.spec.get("items", []) if it.lower() in words)
        if any(UNIT_WORDS.get(w) for w in words):
            s += 0.3
    if r.kind == "collection":
        if any(w in words for w in ("litre", "liter", "लीटर", "लिटर", "fat", "फैट", "फॅट", "l")):
            s += 0.8
    if r.kind == "order":
        s += sum(0.9 for it in r.spec.get("items", []) if it.lower() in words)
    if r.kind == "attendance":
        if has_phrase(text, r.spec.get("absent_words", []) + r.spec.get("half_words", [])):
            s += 0.6
        elif not re.search(r"\d", text) and has_phrase(text, r.spec.get("present_words", [])):
            s += 0.5  # "Ramesh aaya" — but "Ramu ke 5,000 aaye" is money, not attendance
    return s


def best_register(regs: list[RegSpec], text: str, words: set[str], kinds: set[str] | None = None) -> RegSpec | None:
    scored = [(score_register(r, text, words), i, r) for i, r in enumerate(regs) if not kinds or r.kind in kinds]
    scored = [x for x in scored if x[0] > 0]
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored[0][2]


def first_ledger(regs: list[RegSpec]) -> RegSpec | None:
    return next((r for r in regs if r.kind == "ledger"), None)


# ── validation ────────────────────────────────────────────────────────────────────────────
def check_range(reg: RegSpec, key: str, value: float) -> dict | None:
    for f in reg.spec.get("fields", []):
        if f["key"] == key:
            lo, hi = f.get("min"), f.get("max")
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                return {"field": key, "value": value, "label": f.get("label", key)}
    return None


# ── main entry point ──────────────────────────────────────────────────────────────────────
def parse(text: str, regs: list[RegSpec], known_people: list[str], labour_bills: bool = True) -> list[Intent]:
    """labour_bills: the business can bill labour (capability `labour_attendance`); a bill request
    with no items then means a labour bill when there is an attendance register."""
    norm = _norm(text)
    if not norm:
        return [Intent("empty", confidence=0.0)]
    vocab = Vocab(regs)
    toks = tokenize(text)
    words = {t.text for t in toks if not t.is_num}
    period, month = detect_period(norm)

    m = CORRECTION_RX.search(norm) or CORRECTION_NOT_RX.search(norm)
    if m:  # "galat, 300 nahi 350": the last entry's number was misheard
        return [Intent("correct", amount=float(m.group(1)), value=float(m.group(2)))]

    if has_phrase(norm, UNDO_PHRASES):
        return [Intent("undo")]

    if has_phrase(norm, REGISTER_ADD) or has_phrase(norm, REGISTER_REMOVE):
        return [_profile_update(text, norm)]

    if words & BILL_WORDS or (words & STATEMENT_WORDS and not _is_question(toks, norm)):
        return [_bill(text, toks, regs, vocab, known_people, labour_bills, period, month)]

    if _is_question(toks, norm):
        return [_question(norm, toks, regs, vocab, known_people, period, month)]

    intents = []
    for clause in _clauses(toks, regs):
        it = _entry_clause(clause, regs, vocab, known_people)
        if it:
            intents.append(it)
    intents = _merge_measure_clauses(intents)
    if not intents:
        return [Intent("unknown", text=text, confidence=0.0)]
    return intents


def _is_question(toks: list[Tok], norm: str) -> bool:
    words = {t.text for t in toks}
    if norm.endswith("?") or words & Q_WORDS:
        return True
    # "aaj ka hisaab" / "Ramesh ka hisaab" with no number to log
    return bool(words & DAY_SUMMARY_WORDS) and not any(t.is_num for t in toks)


def _clauses(toks: list[Tok], regs: list[RegSpec] | None = None) -> list[list[Tok]]:
    """Split on conjunctions always; split on commas only when the next part is about a
    different register ("12 mazdoor aaye, cement 40 bori") — "chhati 34, kamar 28" and
    "6 litre, fat 4.2" stay one clause."""
    out, cur = [], []
    for i, t in enumerate(toks):
        nxt = toks[i + 1].text if i + 1 < len(toks) else ""
        if t.text in CONJ and (nxt in RATE_WORDS or nxt in QTY_WORDS) and cur:
            continue  # "biscuit, price 10 and quantity 50": one entry, not two
        if t.text in CONJ:
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    if not regs:
        return out
    final: list[list[Tok]] = []
    for clause in out:
        segs, seg = [], []
        for t in clause:
            if t.text in (",", "।"):
                if seg:
                    segs.append(seg)
                seg = []
            else:
                seg.append(t)
        if seg:
            segs.append(seg)
        merged: list[list[Tok]] = []
        prev_reg = None
        for sg in segs:
            text = " ".join(t.text for t in sg)
            reg = best_register(regs, text, {t.text for t in sg if not t.is_num})
            prev_has_num = bool(merged) and any(t.is_num for t in merged[-1])
            if merged and (reg is None or reg is prev_reg or not prev_has_num):
                merged[-1] = merged[-1] + sg
                prev_reg = prev_reg or reg
            else:
                merged.append(list(sg))
                prev_reg = reg
        final.extend(merged)
    return final


def _merge_measure_clauses(intents: list[Intent]) -> list[Intent]:
    merged: list[Intent] = []
    for it in intents:
        prev = merged[-1] if merged else None
        if (prev and it.kind == "entries" and prev.kind == "entries" and it.drafts and prev.drafts
                and it.drafts[0].register.kind == "measure" and prev.drafts[-1].register.kind == "measure"
                and not it.drafts[0].person):
            prev.drafts[-1].values.update(it.drafts[0].values)
            prev.drafts[-1].problem = prev.drafts[-1].problem or it.drafts[0].problem
            continue
        merged.append(it)
    return merged


# ── entries ───────────────────────────────────────────────────────────────────────────────
def _entry_clause(toks: list[Tok], regs: list[RegSpec], vocab: Vocab, known: list[str]) -> Intent | None:
    toks = [t for t in toks if t.text not in (",", ":", "।")]
    if not toks:
        return None
    text = " ".join(t.text for t in toks)
    words = {t.text for t in toks if not t.is_num}
    nums = [t for t in toks if t.is_num]
    reg = best_register(regs, text, words)
    hit = find_person(toks, vocab, known)
    person = hit.name

    # Money moving with a person and no register word → the primary ledger.
    flow = _money_flow(text, hit.marker)
    if (reg is None or reg.kind in ("money",)) and flow and (person or hit.is_context) and nums:
        ledger = (reg if reg and reg.kind == "ledger" else None) or first_ledger(regs)
        if ledger and (reg is None or score_register(reg, text, words) < 1):
            reg = ledger

    if reg is None:
        if nums:
            options = [r.key for r in regs if r.kind in ("ledger", "money")]
            return Intent("ask_register", person=person, person_is_context=hit.is_context,
                          amount=nums[0].num, options=options, text=text, confidence=0.7)
        return None

    kind = reg.kind
    if kind == "ledger":
        if not nums:
            return None
        amount = nums[0].num
        if flow == "in":
            delta = -amount
        elif flow in ("out", "credit"):
            delta = amount
        else:
            # "Ramesh 250" with no udhaar/diye word: ask which way it went.
            return Intent("ask_register", person=person, person_is_context=hit.is_context, amount=amount,
                          options=[f"{reg.key}:credit", f"{reg.key}:paid"], text=text, confidence=0.7)
        d = Draft(reg, person, amount, delta, {"flow": flow}, check_range(reg, "amount", amount),
                  needs_person=not person and not hit.is_context)
        return Intent("entries", person=person, person_is_context=hit.is_context, drafts=[d])

    if kind == "money":
        if not nums:
            return None
        amount = nums[0].num
        note = " ".join(t.raw for t in toks if not t.is_num and not vocab.is_vocab(t.text) and t.raw != person)[:80]
        d = Draft(reg, person if hit.marker else None, amount, 0.0, {"note": note} if note else {},
                  check_range(reg, "amount", amount))
        return Intent("entries", drafts=[d])

    if kind == "quantity":
        return _quantity(reg, toks, text, words, vocab, person, hit)

    if kind == "attendance":
        return _attendance(reg, toks, text, words, person, hit)

    if kind == "measure":
        values, problem = {}, None
        for i, t in enumerate(toks):
            if t.is_num:
                continue
            for f in reg.spec.get("fields", []):
                if sounds_like(t.text, [w.lower() for w in f.get("words", [])]):
                    num = next((x for x in toks[i + 1:i + 3] if x.is_num), None)
                    if num:
                        values[f["key"]] = num.num
                        problem = problem or check_range(reg, f["key"], num.num)
        if not values:
            return None
        d = Draft(reg, person, 0.0, 0.0, values, problem, needs_person=not person and not hit.is_context)
        return Intent("entries", person=person, person_is_context=hit.is_context, drafts=[d])

    if kind == "collection":
        return _collection(reg, toks, text, person, hit)

    if kind == "order":
        return _order(reg, toks, words, person, hit)

    if kind == "rate":
        if not nums:
            return None
        rate = nums[0].num
        d = Draft(reg, None, rate, 0.0, {"rate": rate}, check_range(reg, "rate", rate))
        return Intent("entries", drafts=[d])
    return None


REPAY_WORDS = ["chukaya", "chukaye", "chuka diya", "lautaya", "lautaye", "wapas kiya", "wapas kiye", "jama kiya",
               "jama kiye", "bhar diya", "चुकाया", "चुकाए", "लौटाया", "लौटाए", "वापस किए", "जमा किए", "जमा किया",
               "परत केले", "फेडले", "जमा केले", "repaid", "paid back"]
GAVE_WORDS = ["diye", "diya", "di", "दिए", "दिया", "दी", "दिले", "दिली", "gave", "lent"]


def said_yesterday(text: str) -> bool:
    """'Ramesh kal aaya tha', 'काल 12 मजूर आले', 'yesterday': the entry belongs to yesterday.
    Hindi 'kal' is also 'tomorrow', so it needs a past-tense marker (tha / the / thi)."""
    low = " ".join((text or "").lower().split())
    if re.search(r"(?<!\w)(yesterday|काल)(?!\w)", low):
        return True
    return bool(re.search(r"(?<!\w)(kal|कल)(?!\w)", low) and re.search(r"(?<!\w)(tha|the|thi|था|थे|थी)(?!\w)", low))


_NEGATIVE_RX = re.compile(r"(?:^|[\s,:(])[-−–]\s*\d|(?<![a-z])minus\s+\d|माइनस\s*\d|उणे\s*\d")


def negative_amount(text: str) -> bool:
    """'Ramesh -500 udhaar', 'minus 200': a negative amount, which is never what a ledger
    entry means (the direction is udhaar / mila, not the sign). Not '10-12' or a date."""
    return bool(_NEGATIVE_RX.search((text or "").lower()))


def future_day(text: str) -> str:
    """ISO date for 'kal' / 'parso' / 'tomorrow' / 'उद्या' meant as the future ("kal dena hai",
    "kal kitni delivery hai"). Hindi 'kal' with a past-tense marker is yesterday: empty then."""
    from datetime import timedelta

    from app.core.clock import now_ist

    if said_yesterday(text):
        return ""
    low = _norm(text)
    today = now_ist().date()

    def said(words: list[str]) -> bool:  # whole words only: "कल" is not "निकला"
        return any(re.search(rf"(?<![\wऀ-ॿ]){re.escape(w)}(?![\wऀ-ॿ])", low) for w in words)
    if said(["day after tomorrow", "parso", "parson", "परसों", "परवा"]):
        return (today + timedelta(days=2)).isoformat()
    if said(["tomorrow", "kal", "कल", "udya", "udyaa", "उद्या"]):
        return (today + timedelta(days=1)).isoformat()
    return ""


def ambiguous_credit(text: str) -> bool:
    """'Ramesh ne 500 rupaye udhaar diye': a giver, a credit word and a giving verb, no repay word.
    Lent to us, or took on credit? The direction cannot be told: ask (both paths use this)."""
    low = " ".join((text or "").lower().split())
    giver = bool(re.search(r"(?<!\w)(ne|ने|se|से|kadun|कडून)(?!\w)", low))
    return giver and has_phrase(low, P.CREDIT_WORDS) and has_phrase(low, GAVE_WORDS) and not has_phrase(low, REPAY_WORDS)


def _money_flow(text: str, marker: str) -> str:
    if marker in ("ko", "को", "ला") and has_phrase(text, ["diye", "diya", "di", "दिए", "दिया", "दिले", "दिली",
                                                         "bheje", "paid", "advance"]):
        return "out"
    giver = marker in ("ne", "ने", "se", "से", "kadun", "कडून")
    if has_phrase(text, P.CREDIT_WORDS) and has_phrase(text, REPAY_WORDS):
        return "in"  # "Ramesh ne udhaar chukaya / lautaya / jama kiya": credit paid back
    if giver and has_phrase(text, P.MONEY_IN_WORDS) and not has_phrase(text, P.CREDIT_WORDS):
        return "in"  # the person GAVE: "Priya ne 500 advance diye" is an advance paid to us, not by us
    if giver and has_phrase(text, P.CREDIT_WORDS) and has_phrase(text, GAVE_WORDS):
        # "Ramesh ne 500 udhaar diye": he lent us, or he took credit? Never guess money direction:
        # an empty flow asks with two choices (credit / money received). Money-direction rule, U4.
        return ""
    if has_phrase(text, P.MONEY_OUT_WORDS):
        return "out"
    if has_phrase(text, P.CREDIT_WORDS):
        return "credit"
    if has_phrase(text, P.MONEY_IN_WORDS) or marker in ("ne", "ने", "से", "se", "kadun", "कडून"):
        return "in" if has_phrase(text, P.MONEY_IN_WORDS) or marker else ""
    return ""


def _quantity(reg, toks, text, words, vocab, person, hit) -> Intent | None:
    nums = [(i, t) for i, t in enumerate(toks) if t.is_num]
    if not nums:
        return None
    items = [it.lower() for it in reg.spec.get("items", [])] +         [str(k).lower() for k in ((reg.settings or {}).get("prices") or {})]
    # A name only blocks a word when it was marked as a person ("Ramesh ko"); "Parle G 40
    # packet" is an item. Adjacent unknown words form one name ("Parle G", "Good Day").
    skip = person if hit.marker else None
    # "aaya", "lagaya", "becha" say what happened to the item; they are never part of its name.
    verbs = {w.lower() for k in ("in_words", "out_words", "set_words") for p in reg.spec.get(k, []) for w in p.split()}
    verbs |= {w.lower() for p in ARRIVED_WORDS for w in p.split()}
    verbs |= {"lagaya", "lagayi", "lagaye", "lagwaya", "bheja", "bheje", "gaya", "diya", "diye", "kiya"}
    ok = [not t.is_num and not vocab.is_vocab(t.text) and t.raw != skip and t.text not in ITEM_NOISE
          and t.text not in verbs
          and t.text not in RATE_WORDS and t.text not in (",", ":", "।", "-") for t in toks]
    known = next((i for i, t in enumerate(toks) if t.text in items), None)
    item = None
    if known is not None:
        # A known word keeps the words spoken with it: "Parle-G biscuit" is not "biscuit", "crude
        # oil" is not "oil" (2026-12-13: both were saved as the bare word, a second item row).
        lo, hi = known, known
        while lo > 0 and ok[lo - 1]:
            lo -= 1
        while hi + 1 < len(toks) and ok[hi + 1]:
            hi += 1
        item = " ".join(t.raw for t in toks[lo:hi + 1])
    if not item:
        run: list[str] = []
        for i, t in enumerate(toks):
            if ok[i]:
                run.append(t.raw)
            elif run:
                break
        item = " ".join(run) if run else (reg.spec.get("items") or [""])[0] if reg.spec.get("daily") else None
    unit, qty, rate, total = "", None, None, None

    def before(i: int) -> set[str]:
        # the two words before a number, skipping fillers: "price is 10", "quantity of 50"
        out, j = set(), i - 1
        while j >= 0 and len(out) < 2:
            if toks[j].is_num:
                break
            if toks[j].text not in ("is", "of", "hai", "=", ":", "-", "the", "rs", "₹"):
                out.add(toks[j].text)
            j -= 1
        return out

    for i, t in nums:
        nxt = toks[i + 1].text if i + 1 < len(toks) else ""
        prev = before(i)
        if prev & QTY_WORDS and not prev & RATE_WORDS:
            qty = t.num
            unit = UNIT_WORDS.get(nxt, unit)
        elif qty is not None and not prev & RATE_WORDS and (nxt in TOTAL_AFTER or prev & TOTAL_BEFORE):
            total = t.num  # "20 bag 8000 mein": the whole amount paid
        elif t.money or prev & RATE_WORDS or nxt in RATE_AFTER - {"ek"}:
            rate = t.num
        elif qty is None:
            qty = t.num
            unit = UNIT_WORDS.get(nxt, "")
        else:
            rate = t.num
    if qty is None:
        return None
    if not unit:
        unit = (reg.settings or {}).get("unit") or reg.spec.get("default_settings", {}).get("unit", "")
    sign = 1
    is_set = has_phrase(text, reg.spec.get("set_words", []))
    if not is_set and has_phrase(text, reg.spec.get("out_words", [])) and not has_phrase(text, reg.spec.get("in_words", [])) \
            and not has_phrase(text, ARRIVED_WORDS):
        sign = -1
    values = {"item": item or "", "qty": sign * qty, "unit": unit}
    if is_set:
        values["set"] = True
        values["qty"] = qty
    amount = 0.0
    if total is not None and rate is None:
        values["rate"] = round(total / qty, 2) if qty else total
        d = Draft(reg, None, round(total, 2), 0.0, values, check_range(reg, "qty", qty))
        return Intent("entries", drafts=[d], confidence=0.9 if item else 0.65)
    rate = rate or (reg.settings or {}).get("prices", {}).get((item or "").lower()) or (
        (reg.settings or {}).get("rate") if reg.spec.get("daily") else None)
    if rate:
        values["rate"] = rate
        amount = round(qty * rate, 2)
    d = Draft(reg, None, amount, 0.0, values, check_range(reg, "qty", qty))
    return Intent("entries", drafts=[d], confidence=0.9 if item else 0.65)


def _attendance(reg, toks, text, words, person, hit) -> Intent | None:
    nums = [t for t in toks if t.is_num]
    if has_phrase(text, reg.spec.get("absent_words", [])):
        status = "absent"
    elif has_phrase(text, reg.spec.get("half_words", [])):
        status = "half"
    else:
        status = "present"
    if nums and not person and not hit.is_context:
        count = nums[0].num
        d = Draft(reg, None, 0.0, 0.0, {"count": count, "status": "present"}, check_range(reg, "count", count))
        return Intent("entries", drafts=[d])
    if not person and not hit.is_context:
        # "Bai aaj nahi aayi": the register word itself names the person.
        word = next((t.raw for t in toks if t.text in reg.words), None)
        if word and reg.key in ("maid",):
            person = word[:1].upper() + word[1:] if word.isascii() else word
    if not person and not hit.is_context:
        return Intent("entries", drafts=[Draft(reg, None, 0.0, 0.0, {"status": status}, needs_person=True)])
    d = Draft(reg, person, 0.0, 0.0, {"status": status})
    return Intent("entries", person=person, person_is_context=hit.is_context, drafts=[d])


MILK_OUT_WORDS = ["deliver", "delivery", "deliver kiya", "becha", "beche", "bheja", "bheje", "डिलीवरी", "डिलिव्हरी",
                  "बेचा", "बेचे", "भेजा", "विकले", "पाठवले"]


def _collection(reg, toks, text, person, hit) -> Intent | None:
    # Milk going TO someone ("Ramesh ko 2 litre deliver kiya") is a sale or delivery, never a collection
    # FROM them: booking it here would turn what a buyer owes into what we owe (money direction, U4).
    if hit.marker in ("ko", "को", "ला") or has_phrase(text, MILK_OUT_WORDS):
        return None
    litres, fat = None, None
    for i, t in enumerate(toks):
        if not t.is_num:
            continue
        prev = toks[i - 1].text if i > 0 else ""
        nxt = toks[i + 1].text if i + 1 < len(toks) else ""
        if prev in ("fat", "फैट", "फॅट", "फट"):
            fat = t.num
        elif UNIT_WORDS.get(nxt) == "L" or litres is None:
            litres = t.num if litres is None else litres
    if litres is None:
        return None
    shift = "evening" if has_phrase(text, reg.spec.get("evening_words", [])) else "morning"
    rate = float((reg.settings or {}).get("rate") or reg.spec.get("default_settings", {}).get("rate") or 0)
    amount = round(litres * rate, 2)
    values = {"shift": shift, "litres": litres, "rate": rate}
    problem = check_range(reg, "litres", litres)
    if fat is not None:
        values["fat"] = fat
        problem = problem or check_range(reg, "fat", fat)
    d = Draft(reg, person, amount, -amount, values, problem, needs_person=not person and not hit.is_context)
    return Intent("entries", person=person, person_is_context=hit.is_context, drafts=[d])


def _order(reg, toks, words, person, hit) -> Intent | None:
    items = [it.lower() for it in reg.spec.get("items", [])]
    item_tok = next((i for i, t in enumerate(toks) if t.text in items), None)
    if item_tok is None:
        return None
    nums = [(i, t) for i, t in enumerate(toks) if t.is_num]
    qty, price, due = 1.0, 0.0, ""
    for i, t in nums:
        nxt = toks[i + 1].text if i + 1 < len(toks) else ""
        if nxt in DATE_WORDS:
            due = str(int(t.num))
        elif i < item_tok and qty == 1.0 and not t.money:
            qty = t.num
        else:
            price = t.num
    values = {"item": toks[item_tok].raw, "qty": qty, "price": price, "status": "pending"}
    if due:
        values["due"] = due
    amount = round(qty * price, 2)
    d = Draft(reg, person, amount, amount, values, check_range(reg, "qty", qty),
              needs_person=not person and not hit.is_context)
    return Intent("entries", person=person, person_is_context=hit.is_context, drafts=[d])


# ── questions ─────────────────────────────────────────────────────────────────────────────
def _question(norm, toks, regs, vocab, known, period, month) -> Intent:
    words = {t.text for t in toks if not t.is_num}
    toks_np = [t for t in toks if t.text not in (",", ":", "।", "?")]
    hit = find_person(toks_np, vocab, known, allow_unknown=True)
    who = bool(words & WHO_WORDS)
    reg = best_register(regs, norm, words)

    if who and words & PAY_WORDS:
        return Intent("payable_list", period=period)
    if who and (words & OWE_WORDS or "pending" in norm):
        return Intent("pending_list", period=period)
    if has_phrase(norm, BEST_SELLER) or BEST_SELLER_RX.search(norm):
        return Intent("best_sellers", period=period or "month")
    if words & DELIVERY_WORDS:
        return Intent("deliveries", period=period or "today")
    if reg and reg.kind == "order" and words & OWE_WORDS:
        return Intent("pending_orders")
    if words & SALARY_WORDS:
        return Intent("salary", person=hit.name, period=period or "month", month=month)

    if reg and reg.kind == "attendance":
        absent = has_phrase(norm, reg.spec.get("absent_words", []))
        person = hit.name
        if not person and reg.key == "maid":
            word = next((t.raw for t in toks if t.text in reg.words), None)
            person = (word[:1].upper() + word[1:]) if word and word.isascii() else word
        if absent:
            return Intent("absent_days", person=person, register=reg, period=period or "month", month=month)
        return Intent("attendance_total", person=person, person_is_context=hit.is_context, register=reg,
                      period=period or "today", month=month)

    if reg and reg.kind == "quantity" and (words & LOW_STOCK_WORDS or has_phrase(norm, reg.spec.get("set_words", []))
                                           or not period):
        item = next((t.raw for t in toks if t.text in [i.lower() for i in reg.spec.get("items", [])]), None)
        if reg.spec.get("daily") and period:
            return Intent("totals", register=reg, period=period, month=month)
        return Intent("stock", register=reg, person=item, period=period)

    if has_phrase(norm, RUNNING_OUT) and not reg:
        stock_reg = next((r for r in regs if r.kind == "quantity" and not r.spec.get("daily")), None)
        if stock_reg:
            return Intent("stock", register=stock_reg)

    if reg and reg.kind == "collection" and not (hit.name or hit.is_context):
        return Intent("totals", register=reg, period=period or "today", month=month)

    # A name the owner already has (or "iska" / the open chat) + any question = a balance ask.
    # An UNKNOWN word only counts as a name when the owner also talks about money owed:
    # otherwise "Hey, what are you doing?" becomes "No account found for Hey".
    known_hit = find_person(toks_np, vocab, known, allow_unknown=False) if hit.name else hit
    if (known_hit.name or hit.is_context) and (words & OWE_WORDS or words & Q_WORDS or not reg
                                               or reg.kind == "ledger"):
        return Intent("balance", person=hit.name, person_is_context=hit.is_context, period=period)
    if hit.name and words & OWE_WORDS:
        return Intent("balance", person=hit.name, period=period)

    if reg and reg.kind in ("money", "collection", "order", "quantity"):
        return Intent("totals", register=reg, period=period or "today", month=month)

    if words & DAY_SUMMARY_WORDS or period:
        return Intent("day_summary", period=period or "today", month=month)
    return Intent("unknown", text=norm, confidence=0.0)


# ── bills and statements ──────────────────────────────────────────────────────────────────
def _bill(text, toks, regs, vocab, known, labour_bills, period, month) -> Intent:
    hit = find_person([t for t in toks if t.text not in BILL_WORDS | STATEMENT_WORDS], vocab, known)
    norm = _norm(text)
    if set(t.text for t in toks) & STATEMENT_WORDS and not set(t.text for t in toks) & BILL_WORDS:
        return Intent("statement", person=hit.name, person_is_context=hit.is_context, period=period or "month",
                      month=month)
    # Items are what follows the ':' (or the word "bill").
    idx = next((i for i, t in enumerate(toks) if t.text == ":"), None)
    if idx is None:
        idx = next((i for i, t in enumerate(toks) if t.text in BILL_WORDS), -1)
    tail = toks[idx + 1:]
    items, paid = [], 0.0
    seg: list[Tok] = []
    for t in tail + [Tok(",")]:
        if t.text in (",", "।") or t.text in CONJ:
            if seg:
                item, p = _bill_item(seg, vocab)
                paid += p
                if item:
                    items.append(item)
            seg = []
        else:
            seg.append(t)
    has_labour = any(r.kind == "attendance" for r in regs)
    if not items and has_labour and labour_bills:
        return Intent("labour_bill", person=hit.name, person_is_context=hit.is_context, period=period or "month",
                      month=month)
    if not items:
        return Intent("statement", person=hit.name, person_is_context=hit.is_context, period=period or "month",
                      month=month)
    return Intent("bill", person=hit.name, person_is_context=hit.is_context, items=items, paid=paid)


def _bill_item(seg: list[Tok], vocab: Vocab) -> tuple[dict | None, float]:
    words = [t.text for t in seg]
    nums = [(i, t) for i, t in enumerate(seg) if t.is_num]
    if any(w in PAID_WORDS for w in words) and nums:
        return None, nums[0][1].num
    period_words = {w.lower() for g in P.PERIOD_WORDS.values() for w in g}
    name_toks = [t for t in seg if not t.is_num and t.text not in UNIT_WORDS and t.text not in STOPWORDS
                 and t.text not in RATE_WORDS and t.text not in CASE_MARKERS and t.text not in BILL_FILLER
                 and t.text not in period_words]
    if not name_toks:
        return None, 0.0
    name = " ".join(t.raw for t in name_toks)
    name_idx = seg.index(name_toks[0])
    qty, unit, price = 1.0, "", None
    for i, t in nums:
        nxt = seg[i + 1].text if i + 1 < len(seg) else ""
        prev = seg[i - 1].text if i > 0 else ""
        if t.money or prev in RATE_WORDS:
            price = t.num
        elif UNIT_WORDS.get(nxt):
            qty, unit = t.num, UNIT_WORDS[nxt]
        elif i < name_idx and qty == 1.0:
            qty = t.num
        elif price is None:
            price = t.num
    return {"name": name, "qty": qty, "unit": unit, "price": price}, 0.0


# "2 tel bhi jodo" while a bill waits for "udhaar ya paise mile?": more items for that bill.
BILL_ADD_WORDS = {"bhi", "jodo", "jod", "jodna", "jodiye", "add", "plus", "dalo", "daalo", "daal", "aur", "also",
                  "भी", "जोड़ो", "जोडो", "जोड़", "जोड", "डालो", "और", "पण", "आणखी", "जोडा", "टाका", "taka"}


def bill_additions(text: str, regs: list[RegSpec]) -> list[dict]:
    """Items said as an addition to an open bill ("2 tel bhi jodo", "aur 1 kilo cheeni").
    Empty unless the sentence has an add word and a quantity, and no money/register word."""
    toks = tokenize(text)
    words = {t.text for t in toks if not t.is_num}
    if not words & BILL_ADD_WORDS or not any(t.is_num for t in toks):
        return []
    if words & (OWE_WORDS | PAID_WORDS | PAY_WORDS):
        return []
    vocab = Vocab(regs)
    items, seg = [], []
    for t in toks + [Tok(",")]:
        if t.text in (",", "।") or (t.text in CONJ and seg):
            if seg:
                item, _ = _bill_item(seg, vocab)
                if item:
                    items.append(item)
            seg = []
        elif t.text not in BILL_ADD_WORDS:
            seg.append(t)
    return items


def _profile_update(text: str, norm: str) -> Intent:
    remove = has_phrase(norm, REGISTER_REMOVE)
    name = re.split(r"[:,]", text, maxsplit=1)
    target = name[1].strip() if len(name) > 1 else ""
    if not target:
        cleaned = norm
        for p in REGISTER_ADD + REGISTER_REMOVE + ["ek", "do", "banao", "karo", "hata", "the", "a", "एक", "बनाओ"]:
            cleaned = cleaned.replace(p, " ")
        target = " ".join(w for w in cleaned.split() if w not in STOPWORDS and w != "register").strip()
    return Intent("remove_register" if remove else "add_register", text=target.strip(" .") or "", confidence=0.9)


def is_small_talk(text: str) -> bool:
    """Greetings / chit-chat with nothing to record or look up (no numbers, no money words)."""
    norm = text.lower().strip()
    if not norm or any(ch.isdigit() for ch in norm):
        return False
    words = set(re.findall(r"[\w']+", norm))
    if words & (OWE_WORDS | PAY_WORDS | BILL_WORDS | SALARY_WORDS | DELIVERY_WORDS):
        return False
    return has_phrase(norm, SMALL_TALK)


def is_pure_small_talk(text: str) -> bool:
    """The WHOLE utterance is conversation ("Hey, good morning!", "thank you so much", "how are
    you?"): nothing is left once the greeting words are taken out. "Good morning, Ramesh ka
    balance batao" is NOT pure: it carries a request. Used as a safety net so a greeting never
    saves, bills or asks a business question, whatever the model or a shortcut picked."""
    if not is_small_talk(text):
        return False
    return not _leftover(text, SMALL_TALK, _CHAT_FILLER)


_PUNCT = re.compile(r"[!?.,;:।॥\"“”()\-–—…]+")
_WORD = re.compile(r"[\w'ऀ-ॿ]+")  # Devanagari vowel signs are not \w: keep the whole block


def _leftover(text: str, phrases, filler: set[str]) -> list[str]:
    """The words of `text` that are neither one of `phrases` nor filler."""
    norm = " " + _PUNCT.sub(" ", text.lower()) + " "
    norm = " ".join(norm.split())
    norm = f" {norm} "
    for p in sorted(phrases, key=len, reverse=True):
        p = p.lower()
        norm = norm.replace(f" {p} ", "  ") if p.isascii() else norm.replace(p, " ")
    return [w for w in _WORD.findall(norm) if w not in filler]


_HELP_FILLER = _CHAT_FILLER | {"can", "could", "would", "will", "what", "how", "else", "all", "things", "kya", "kar",
                               "karo", "karna", "karoge", "kijiye", "sakte", "sakta", "ho", "hain", "hai", "tum",
                               "mujhe", "meri", "meko", "mera", "need", "want", "with", "something", "kuch", "chahiye",
                               "do", "does", "this", "app", "करो", "कीजिए", "चाहिए", "मेरी", "मुझे", "कुछ", "क्या", "हो"}


def asks_for_help(text: str) -> bool:
    """'What can you do?', 'Can you help me?', 'madad karo' — with nothing more specific.
    'Help me make Ramesh's bill' is a bill request, not a question about SpeakBook."""
    norm = text.lower().strip()
    if not norm or any(ch.isdigit() for ch in norm) or not has_phrase(norm, HELP_PHRASES):
        return False
    return not _leftover(text, HELP_PHRASES + SMALL_TALK, _HELP_FILLER)
