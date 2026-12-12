"""Spoken numbers → values, and Indian money formatting.

Handles: digits in every Indic script, "4,500" / "₹250" / "1.5", Hindi/Marathi/English
number words in Latin or Devanagari ("dhai sau" = 250, "saade 14" = 14.5,
"saade teen sau" = 350, "dedh hazaar" = 1500, "do hazaar paanch sau" = 2500).

The output of `tokenize()` is a list of Tok where number phrases are collapsed into a
single token with `.num` set, so the rules engine never has to think about number words.
"""

import re
from dataclasses import dataclass

# Indic digit blocks → ASCII (Devanagari, Bengali, Gurmukhi, Gujarati, Odia, Tamil, Telugu,
# Kannada, Malayalam, Meetei Mayek, Ol Chiki, Arabic-Indic, Extended Arabic-Indic).
_DIGIT_ZEROS = [0x0966, 0x09E6, 0x0A66, 0x0AE6, 0x0B66, 0x0BE6, 0x0C66, 0x0CE6, 0x0D66,
                0xABF0, 0x1C50, 0x0660, 0x06F0]
_DIGIT_MAP = {z + i: str(i) for z in _DIGIT_ZEROS for i in range(10)}

UNITS: dict[str, float] = {}


def _add(value: float, *words: str) -> None:
    for w in words:
        UNITS[w] = value


_add(0, "zero", "shunya", "शून्य")
_add(1, "ek", "one", "एक", "ik")
_add(2, "do", "two", "दो", "don", "दोन", "dono")
_add(3, "teen", "tin", "three", "तीन")
_add(4, "char", "chaar", "four", "चार")
_add(5, "paanch", "panch", "pach", "five", "पांच", "पाँच", "पाच")
_add(6, "chhe", "chhah", "chah", "che", "six", "छह", "छः", "छे", "सहा", "saha")
_add(7, "saat", "sat", "seven", "सात")
_add(8, "aath", "aath", "eight", "आठ")
_add(9, "nau", "nine", "नौ", "नऊ", "nav")
_add(10, "das", "dus", "ten", "दस", "दहा", "daha")
_add(11, "gyarah", "gyara", "eleven", "ग्यारह", "अकरा", "akra")
_add(12, "barah", "bara", "twelve", "बारह", "बारा")
_add(13, "terah", "tera", "thirteen", "तेरह", "तेरा")
_add(14, "chaudah", "choudah", "chauda", "fourteen", "चौदह", "चौदा")
_add(15, "pandrah", "pandra", "fifteen", "पंद्रह", "पंधरा")
_add(16, "solah", "sola", "sixteen", "सोलह", "सोळा")
_add(17, "satrah", "satra", "seventeen", "सत्रह", "सतरा")
_add(18, "atharah", "athara", "eighteen", "अठारह", "अठरा")
_add(19, "unnis", "unees", "nineteen", "उन्नीस", "एकोणीस")
_add(20, "bees", "bis", "twenty", "बीस", "वीस", "vees")
_add(21, "ikkis", "इक्कीस", "एकवीस")
_add(22, "baais", "bais", "बाईस", "बावीस")
_add(25, "pachchis", "pachees", "पच्चीस", "पंचवीस")
_add(30, "tees", "thirty", "तीस", "तीस")
_add(40, "chalis", "chaalis", "forty", "चालीस", "चाळीस")
_add(50, "pachas", "pachaas", "fifty", "पचास", "पन्नास", "pannas")
_add(60, "saath", "sixty", "साठ")
_add(70, "sattar", "seventy", "सत्तर")
_add(75, "pachattar", "पचहत्तर", "पंचाहत्तर")
_add(80, "assi", "eighty", "अस्सी", "ऐंशी")
_add(90, "nabbe", "ninety", "नब्बे", "नव्वद")

MULTIPLIERS: dict[str, float] = {}
for w in ("sau", "so", "hundred", "सौ", "शे", "she", "shambhar", "शंभर"):
    MULTIPLIERS[w] = 100
for w in ("hazaar", "hazar", "hajar", "thousand", "हजार", "हज़ार", "k"):
    MULTIPLIERS[w] = 1000
for w in ("lakh", "lac", "lakhs", "लाख"):
    MULTIPLIERS[w] = 100000
for w in ("crore", "karod", "करोड़", "करोड", "कोटी"):
    MULTIPLIERS[w] = 10000000
# Said on their own they already mean one of them: "शंभर रुपये" = 100, "hazaar ka" = 1000.
# ("so", "she", "k" are everyday words and stay multipliers only.)
STANDALONE_MULTIPLIERS = {"sau", "सौ", "hundred", "shambhar", "शंभर", "hazaar", "hazar", "hajar", "thousand",
                          "हजार", "हज़ार", "lakh", "lac", "लाख", "crore", "karod", "करोड़", "करोड", "कोटी"}

# Fraction words. "standalone" values are used when no number follows (e.g. "dedh kilo").
STANDALONE_FRACTIONS = {
    "dedh": 1.5, "derh": 1.5, "डेढ़": 1.5, "डेढ": 1.5, "दीड": 1.5, "deed": 1.5,
    "dhai": 2.5, "dhaai": 2.5, "ढाई": 2.5, "adich": 2.5, "अडीच": 2.5,
    "aadha": 0.5, "adha": 0.5, "aadhi": 0.5, "आधा": 0.5, "आधी": 0.5, "आधे": 0.5, "half": 0.5,
    "paav": 0.25, "pav": 0.25, "पाव": 0.25,
}
PREFIX_OFFSETS = {  # modify the number that follows
    "saade": 0.5, "sade": 0.5, "sadhe": 0.5, "साढ़े": 0.5, "साढे": 0.5, "साडे": 0.5,
    "sava": 0.25, "sawa": 0.25, "सवा": 0.25,
    "paune": -0.25, "pone": -0.25, "पौने": -0.25, "पावणे": -0.25,
}

# Small number words that are also everyday words ("de do" = give, "saat" = with,
# "das" = Marathi/Hindi names…) only count as numbers when a number-ish word follows.
AMBIGUOUS = {"do", "ek", "char", "sat", "saat", "nau", "das", "so", "she", "k", "tin", "nav",
             "pach", "che", "bis", "ik", "don", "bara", "tera", "sola"}

CURRENCY = {"rs", "rs.", "rupees", "rupaye", "rupaiye", "rupay", "rupee", "rupe", "रुपये", "रुपए",
            "रुपया", "रुपयांचे", "रुपयांची", "रुपया", "₹", "inr", "rupiya"}

UNIT_WORDS = {
    "kilo": "kg", "kg": "kg", "kgs": "kg", "किलो": "kg", "gram": "g", "gm": "g", "ग्राम": "g",
    "litre": "L", "liter": "L", "litres": "L", "ltr": "L", "l": "L", "लीटर": "L", "लिटर": "L",
    "bori": "bag", "boriya": "bag", "bag": "bag", "bags": "bag", "बोरी": "bag", "गोणी": "bag", "goni": "bag",
    "packet": "pkt", "packets": "pkt", "पैकेट": "pkt", "पाकीट": "pkt",
    "piece": "pc", "pieces": "pc", "pcs": "pc", "nag": "pc", "नग": "pc", "pc": "pc",
    "dozen": "dozen", "darjan": "dozen", "दर्जन": "dozen", "डझन": "dozen",
    "carton": "carton", "cartons": "carton", "कार्टन": "carton", "peti": "carton", "पेटी": "carton",
    "meter": "m", "metre": "m", "mitar": "m", "मीटर": "m",
    "quintal": "quintal", "क्विंटल": "quintal", "ton": "ton", "tonne": "ton", "टन": "ton",
    "trip": "trip", "truck": "truck", "brass": "brass", "ब्रास": "brass",
    "inch": "in", "inches": "in", "इंच": "in", "ghanta": "hr", "ghante": "hr", "घंटे": "hr", "hours": "hr",
    "din": "day", "days": "day", "दिन": "day", "दिवस": "day",
}

_NUM_RE = re.compile(r"^[₹]?(\d+(?:,\d+)*(?:\.\d+)?)(k)?(?:/-)?$")
_TOKEN_RE = re.compile(r"₹?\d+(?:,\d+)*(?:\.\d+)?k?(?:/-)?|[^\s,।.!?:;()\"'“”‘’\-–—/]+|[,।:]")


@dataclass
class Tok:
    text: str  # lowercase surface form (or the phrase for numbers)
    num: float | None = None
    raw: str = ""  # original-case surface (for names)
    money: bool = False  # number carried ₹ / "rupaye"

    @property
    def is_num(self) -> bool:
        return self.num is not None


def to_ascii_digits(text: str) -> str:
    return "".join(_DIGIT_MAP.get(ord(ch), ch) for ch in text)


def _plain_number(word: str) -> float | None:
    m = _NUM_RE.match(word)
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    if m.group(2):
        value *= 1000
    return value


def _numberish(word: str) -> bool:
    return (
        _plain_number(word) is not None
        or word in UNITS
        or word in MULTIPLIERS
        or word in STANDALONE_FRACTIONS
        or word in PREFIX_OFFSETS
    )


def tokenize(text: str) -> list[Tok]:
    """Split text into tokens, collapsing number phrases into single numeric tokens."""
    text = to_ascii_digits(text).replace("₹ ", "₹")
    raw_words = _TOKEN_RE.findall(text)
    words = [w.lower() for w in raw_words]
    out: list[Tok] = []
    i = 0
    money_next = False
    while i < len(words):
        w = words[i]
        if w in CURRENCY:
            # "₹ 250" / "250 rupaye" / "rupaye 250": mark the adjacent number as money.
            if out and out[-1].is_num:
                out[-1].money = True
            else:
                money_next = True
            i += 1
            continue
        start = i
        value, consumed = _parse_number_phrase(words, i)
        if consumed:
            tok = Tok(" ".join(words[start:start + consumed]), value, " ".join(raw_words[start:start + consumed]))
            tok.money = money_next or raw_words[start].startswith("₹")
            money_next = False
            out.append(tok)
            i += consumed
            continue
        out.append(Tok(w, None, raw_words[i]))
        i += 1
    return out


def _parse_number_phrase(words: list[str], i: int) -> tuple[float | None, int]:
    """Greedy parse of one number phrase starting at i. Returns (value, tokens consumed)."""
    total = 0.0
    current = 0.0
    offset = 0.0
    j = i
    seen_any = False
    pending_prefix = False
    last_was_mult = False  # only after "sau/hazaar…" may another number word continue the phrase
    while j < len(words):
        w = words[j]
        nxt = words[j + 1] if j + 1 < len(words) else ""
        plain = _plain_number(w)
        if not seen_any and w in PREFIX_OFFSETS and nxt and (
            _plain_number(nxt) is not None or nxt in UNITS or nxt in STANDALONE_FRACTIONS or nxt in MULTIPLIERS
        ):
            offset = PREFIX_OFFSETS[w]
            pending_prefix = True
            if nxt in MULTIPLIERS:  # "sava sau" = 1.25 × 100
                current, seen_any = 1.0, True
            j += 1
            continue
        if plain is not None:
            if seen_any and not last_was_mult:
                break  # "300 50" is two numbers
            current += plain
            seen_any, last_was_mult = True, False
            j += 1
            continue
        if w in UNITS:
            if seen_any:
                if not last_was_mult or w in AMBIGUOUS:
                    break  # "100 do" = "give 100", not 102
            elif w in AMBIGUOUS and not pending_prefix:
                # Only a number if something number-ish (or a unit/currency) follows.
                if not (nxt and (_numberish(nxt) or nxt in UNIT_WORDS or nxt in CURRENCY)):
                    break
            current += UNITS[w]
            seen_any, last_was_mult = True, False
            j += 1
            continue
        if w in STANDALONE_FRACTIONS and not seen_any and not pending_prefix:
            current = STANDALONE_FRACTIONS[w]
            seen_any = True
            j += 1
            continue
        if w in STANDALONE_MULTIPLIERS and not seen_any and not pending_prefix:
            current, seen_any = 1.0, True  # "shambhar" = "ek shambhar"; the multiplier applies below
        if w in MULTIPLIERS and seen_any and not last_was_mult:
            mult = MULTIPLIERS[w]
            base = current + offset
            offset = 0.0
            if mult >= 1000:
                total += base * mult
                current = 0.0
            else:
                current = base * mult
            last_was_mult = True
            j += 1
            continue
        break
    if not seen_any:
        return None, 0
    value = total + current + offset
    return value, j - i


def numbers_in(text: str) -> list[float]:
    return [t.num for t in tokenize(text) if t.num is not None]


def fmt_num(value: float) -> str:
    """Indian grouping, no currency: 123456.5 → '1,23,456.5'."""
    neg = value < 0
    value = abs(round(value, 2))
    whole = int(value)
    frac = round(value - whole, 2)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups + [tail])
    if frac:
        s += f"{frac:.2f}"[1:].rstrip("0")
    return ("-" if neg else "") + s


def fmt_money(value: float) -> str:
    sign = "−" if value < 0 else ""
    return f"{sign}₹{fmt_num(abs(value))}"


def fmt_qty(value: float) -> str:
    return fmt_num(value)


# "1 लोगों से ₹150 लेना है" → "1 व्यक्ति से …": a count of one takes the singular noun.
_SINGULAR = [(re.compile(r"(?<![\d.,])1 लोगों"), "1 व्यक्ति"), (re.compile(r"(?<![\d.,])1 लोग(?![ोा-ॿ])"), "1 व्यक्ति"),
             (re.compile(r"(?<![\d.,])1 लोकांकडून"), "1 व्यक्तीकडून"), (re.compile(r"(?<![\d.,])1 लोकांकडे"), "1 व्यक्तीकडे"),
             (re.compile(r"(?<![\d.,])1 लोकांना"), "1 व्यक्तीला"), (re.compile(r"(?<![\d.,])1 लोकांनी"), "1 व्यक्तीने"),
             (re.compile(r"(?<![\d.,])1 लोक(?![ा-ॿ])"), "1 व्यक्ती"), (re.compile(r"(?<![\d.,])1 people"), "1 person"),
             (re.compile(r"(?<![\d.,])1 person owe "), "1 person owes "), (re.compile(r"\bowe 1 people"), "owe 1 person"),
             (re.compile(r"(?<![\d.,])1 person have "), "1 person has ")]


def singular_one(text: str) -> str:
    if "1" not in text:
        return text
    for rx, rep in _SINGULAR:
        text = rx.sub(rep, text)
    return text
