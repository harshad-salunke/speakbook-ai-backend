"""Language packs: the 22 scheduled Indian languages + English.

A pack configures the agent for one language: speech locale, TTS locale, script + font,
direction, yes/no words, and the state(s) where it is spoken (used to order the language
grid at onboarding). UI strings live in the app (app/lib/utils/strings.dart, hi/mr/en) and
are generated for other languages by POST /v1/language-packs/{code} (Gemini translation,
cached under STORAGE_DIR/lang).
"""

from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class LanguagePack:
    code: str
    name: str  # English name
    native: str  # name in its own script
    locale: str  # Android speech + TTS locale
    script: str
    font: str  # Google Fonts family for this script
    rtl: bool = False
    yes: tuple[str, ...] = ()
    no: tuple[str, ...] = ()
    states: tuple[str, ...] = ()
    reply_greeting: str = "Namaste"

    def to_json(self) -> dict:
        d = asdict(self)
        d["yes"], d["no"], d["states"] = list(self.yes), list(self.no), list(self.states)
        return d


_COMMON_YES = ("haan", "han", "haa", "ha", "haanji", "ho", "hoy", "yes", "yeah", "ok", "okay",
               "theek", "thik", "sahi", "barobar", "correct", "right", "done", "kar do", "bana do")
_COMMON_NO = ("nahi", "nahin", "na", "nako", "no", "nope", "cancel", "galat", "mat", "rehne do")

PACKS: dict[str, LanguagePack] = {p.code: p for p in [
    LanguagePack("hi", "Hindi", "हिन्दी", "hi-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("हाँ", "हां", "हा", "जी", "ठीक", "सही", "बिल्कुल"), no=("नहीं", "ना", "मत", "गलत", "रद्द"),
                 states=("Uttar Pradesh", "Bihar", "Madhya Pradesh", "Rajasthan", "Delhi", "Haryana",
                         "Himachal Pradesh", "Uttarakhand", "Chhattisgarh", "Jharkhand", "Maharashtra",
                         "Chandigarh")),
    LanguagePack("en", "English", "English", "en-IN", "Latin", "Plus Jakarta Sans",
                 yes=("yes", "yeah", "yep", "ok", "okay", "sure", "correct", "right"), no=("no", "nope", "cancel", "wrong"),
                 reply_greeting="Hello"),
    LanguagePack("mr", "Marathi", "मराठी", "mr-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("हो", "होय", "हा", "बरोबर", "ठीक", "चालेल"), no=("नाही", "नको", "चूक", "रद्द"),
                 states=("Maharashtra", "Goa"), reply_greeting="Namaskar"),
    LanguagePack("bn", "Bengali", "বাংলা", "bn-IN", "Bengali", "Noto Sans Bengali",
                 yes=("হ্যাঁ", "হ্যা", "ঠিক"), no=("না", "ভুল"), states=("West Bengal", "Tripura", "Assam"),
                 reply_greeting="Nomoskar"),
    LanguagePack("ta", "Tamil", "தமிழ்", "ta-IN", "Tamil", "Noto Sans Tamil",
                 yes=("ஆமா", "ஆமாம்", "சரி", "aama", "sari"), no=("இல்லை", "வேண்டாம்", "illai"),
                 states=("Tamil Nadu", "Puducherry"), reply_greeting="Vanakkam"),
    LanguagePack("te", "Telugu", "తెలుగు", "te-IN", "Telugu", "Noto Sans Telugu",
                 yes=("అవును", "సరే", "avunu", "sare"), no=("కాదు", "వద్దు", "kaadu"),
                 states=("Andhra Pradesh", "Telangana"), reply_greeting="Namaskaram"),
    LanguagePack("gu", "Gujarati", "ગુજરાતી", "gu-IN", "Gujarati", "Noto Sans Gujarati",
                 yes=("હા", "બરાબર", "ઠીક"), no=("ના", "નહીં"), states=("Gujarat", "Dadra and Nagar Haveli and Daman and Diu"),
                 reply_greeting="Namaste"),
    LanguagePack("kn", "Kannada", "ಕನ್ನಡ", "kn-IN", "Kannada", "Noto Sans Kannada",
                 yes=("ಹೌದು", "ಸರಿ", "houdu"), no=("ಇಲ್ಲ", "ಬೇಡ", "illa"), states=("Karnataka",),
                 reply_greeting="Namaskara"),
    LanguagePack("ml", "Malayalam", "മലയാളം", "ml-IN", "Malayalam", "Noto Sans Malayalam",
                 yes=("അതെ", "ശരി", "athe", "shari"), no=("ഇല്ല", "വേണ്ട", "illa"),
                 states=("Kerala", "Lakshadweep"), reply_greeting="Namaskaram"),
    LanguagePack("pa", "Punjabi", "ਪੰਜਾਬੀ", "pa-IN", "Gurmukhi", "Noto Sans Gurmukhi",
                 yes=("ਹਾਂ", "ਠੀਕ", "haanji"), no=("ਨਹੀਂ", "ਨਾ"), states=("Punjab", "Chandigarh", "Delhi"),
                 reply_greeting="Sat Sri Akal"),
    LanguagePack("or", "Odia", "ଓଡ଼ିଆ", "or-IN", "Odia", "Noto Sans Oriya",
                 yes=("ହଁ", "ଠିକ"), no=("ନା", "ନାହିଁ"), states=("Odisha",), reply_greeting="Namaskar"),
    LanguagePack("as", "Assamese", "অসমীয়া", "as-IN", "Bengali", "Noto Sans Bengali",
                 yes=("হয়", "ঠিক"), no=("নহয়", "নাই"), states=("Assam",), reply_greeting="Nomoskar"),
    LanguagePack("ur", "Urdu", "اردو", "ur-IN", "Perso-Arabic", "Noto Nastaliq Urdu", rtl=True,
                 yes=("ہاں", "جی", "ٹھیک"), no=("نہیں", "نا"),
                 states=("Telangana", "Uttar Pradesh", "Jammu and Kashmir", "Bihar", "Delhi"),
                 reply_greeting="Adaab"),
    LanguagePack("ks", "Kashmiri", "کٲشُر", "ks-IN", "Perso-Arabic", "Noto Nastaliq Urdu", rtl=True,
                 yes=("آ", "ہاں"), no=("نہ",), states=("Jammu and Kashmir", "Ladakh"), reply_greeting="Salaam"),
    LanguagePack("sd", "Sindhi", "سنڌي", "sd-IN", "Perso-Arabic", "Noto Nastaliq Urdu", rtl=True,
                 yes=("ها", "جي"), no=("نه",), states=("Gujarat", "Rajasthan", "Maharashtra"),
                 reply_greeting="Salaam"),
    LanguagePack("kok", "Konkani", "कोंकणी", "kok-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("हय", "हो", "बरें"), no=("ना", "नाका"), states=("Goa", "Karnataka", "Maharashtra")),
    LanguagePack("mai", "Maithili", "मैथिली", "mai-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("हँ", "हाँ", "ठीक"), no=("नहि", "नै"), states=("Bihar", "Jharkhand")),
    LanguagePack("ne", "Nepali", "नेपाली", "ne-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("हो", "हुन्छ", "ठिक"), no=("होइन", "हुँदैन"), states=("Sikkim", "West Bengal")),
    LanguagePack("doi", "Dogri", "डोगरी", "doi-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("हां", "ठीक"), no=("नेईं", "ना"), states=("Jammu and Kashmir",)),
    LanguagePack("brx", "Bodo", "बड़ो", "brx-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("नंगौ", "हां"), no=("नङा", "ना"), states=("Assam",)),
    LanguagePack("sa", "Sanskrit", "संस्कृतम्", "sa-IN", "Devanagari", "Noto Sans Devanagari",
                 yes=("आम्", "सम्यक्"), no=("न", "नहि")),
    LanguagePack("mni", "Manipuri", "ꯃꯤꯇꯩꯂꯣꯟ", "mni-IN", "Meetei Mayek", "Noto Sans Meetei Mayek",
                 yes=("ꯍꯣꯏ", "hoi"), no=("ꯅꯠꯇꯦ", "natte"), states=("Manipur",), reply_greeting="Khurumjari"),
    LanguagePack("sat", "Santali", "ᱥᱟᱱᱛᱟᱲᱤ", "sat-IN", "Ol Chiki", "Noto Sans Ol Chiki",
                 yes=("ᱦᱮᱸ", "hen"), no=("ᱵᱟᱝ", "bang"), states=("Jharkhand", "West Bengal", "Odisha")),
]}

ORDER = ["hi", "en", "mr", "bn", "te", "ta", "gu", "ur", "kn", "or", "ml", "pa", "as", "mai",
         "sat", "ks", "ne", "sd", "kok", "doi", "mni", "brx", "sa"]

YES_WORDS = {w.lower() for p in PACKS.values() for w in p.yes} | set(_COMMON_YES)
NO_WORDS = {w.lower() for p in PACKS.values() for w in p.no} | set(_COMMON_NO)

# Spoken language names → codes (for "Marathi aur Hindi" at onboarding).
LANGUAGE_NAME_WORDS: dict[str, str] = {}
for _p in PACKS.values():
    LANGUAGE_NAME_WORDS[_p.name.lower()] = _p.code
    LANGUAGE_NAME_WORDS[_p.native.lower()] = _p.code
LANGUAGE_NAME_WORDS.update({
    "hindi": "hi", "हिंदी": "hi", "हिन्दी": "hi", "angrezi": "en", "english": "en", "अंग्रेजी": "en",
    "इंग्रजी": "en", "marathi": "mr", "मराठी": "mr", "bangla": "bn", "bengali": "bn", "tamil": "ta",
    "telugu": "te", "gujarati": "gu", "गुजराती": "gu", "kannada": "kn", "malayalam": "ml",
    "punjabi": "pa", "पंजाबी": "pa", "odia": "or", "oriya": "or", "assamese": "as", "urdu": "ur",
    "उर्दू": "ur", "kashmiri": "ks", "sindhi": "sd", "konkani": "kok", "कोंकणी": "kok",
    "maithili": "mai", "मैथिली": "mai", "nepali": "ne", "नेपाली": "ne", "dogri": "doi",
    "bodo": "brx", "sanskrit": "sa", "संस्कृत": "sa", "manipuri": "mni", "meitei": "mni",
    "santali": "sat", "भोजपुरी": "hi", "bhojpuri": "hi",
})


@dataclass
class LangSet:
    """The owner's languages: first = primary (UI + spoken replies), rest = accepted input."""

    codes: list[str] = field(default_factory=lambda: ["hi"])

    @property
    def primary(self) -> str:
        return self.codes[0] if self.codes else "hi"


def pack(code: str) -> LanguagePack:
    return PACKS.get(code) or PACKS["en"]


def all_packs() -> list[dict]:
    return [PACKS[c].to_json() for c in ORDER]


def suggest_for_state(state: str) -> list[str]:
    s = (state or "").strip().lower()
    first = [c for c in ORDER if any(st.lower() == s for st in PACKS[c].states)]
    return first + [c for c in ORDER if c not in first]


def detect_languages(text: str) -> list[str]:
    """'Marathi aur Hindi' → ['mr', 'hi'] (in spoken order)."""
    low = text.lower()
    found: list[tuple[int, str]] = []
    for word, code in LANGUAGE_NAME_WORDS.items():
        idx = low.find(word)
        if idx >= 0 and code not in [c for _, c in found]:
            found.append((idx, code))
    return [c for _, c in sorted(found)]


def is_yes(text: str) -> bool:
    t = text.strip().lower().strip(" .!?।,")
    if not t:
        return False
    if t in YES_WORDS:
        return True
    words = t.split()
    return len(words) <= 4 and words[0] in YES_WORDS and not any(w in NO_WORDS for w in words)


def is_no(text: str) -> bool:
    t = text.strip().lower().strip(" .!?।,")
    if not t:
        return False
    if t in NO_WORDS:
        return True
    words = t.split()
    return len(words) <= 4 and words[0] in NO_WORDS


# Scripts that each mean one language (Devanagari is shared by many: never guessed from the script).
_SCRIPT_LANG = {"TAMIL": "ta", "TELUGU": "te", "KANNADA": "kn", "MALAYALAM": "ml", "GUJARATI": "gu",
                "GURMUKHI": "pa", "ORIYA": "or", "BENGALI": "bn", "ARABIC": "ur"}
SCRIPT_SIBLINGS = {"bn": {"bn", "as", "mni"}, "ur": {"ur", "ks", "sd"}}


def script_language(text: str) -> str | None:
    """The language a text's script clearly means (≥ 60 % of its letters), else None (D44)."""
    import unicodedata

    letters = [ch for ch in text or "" if ch.isalpha()]
    if not letters:
        return None
    counts: dict[str, int] = {}
    for ch in letters:
        name = unicodedata.name(ch, "")
        for script, code in _SCRIPT_LANG.items():
            if name.startswith(script):
                counts[code] = counts.get(code, 0) + 1
                break
    if not counts:
        return None
    code, n = max(counts.items(), key=lambda kv: kv[1])
    return code if n / len(letters) >= 0.6 else None
