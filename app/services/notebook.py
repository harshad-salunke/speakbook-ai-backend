"""Notebook commands: one sentence the owner speaks or types on a notebook page -> one planned action.

This module only *plans*. It saves nothing. The app shows the plan ("I will add a column Supplier
Name. Proceed?"), and only after the owner confirms does it call the existing row routes, or apply the
pending ConfigChange that the Configuration Agent saved for a structure change (rule 3).

Rules first, so it works with no AI key (rule 4): add / remove / rename a column, delete the last entry,
show entries of a day, add an entry. Anything else goes to Gemini, and its answer is checked
deterministically: the row must exist, columns must exist, and every number must appear in what the owner
said (rule 1).

Plans:
  {"action": "filter", "date": "YYYY-MM-DD" | None, "query": str}   (date None + query "" = show all)
  {"action": "add_row", "values": {...}}                            -> app extracts drafts / opens the form
  {"action": "update_row", "row_id": str, "changes": {...}}
  {"action": "delete_row", "row_id": str}
  {"action": "structure", "change": {...}}                          -> proposed as a pending ConfigChange
  {"action": "voice"}                                               -> register notebook: normal voice turn
  {"action": "unknown"}
Every plan also carries "say": one sentence in the owner's language describing it.
"""

import json
import logging
import re
from datetime import date, timedelta

from app.core.clock import now_ist
from app.models import Business, Sheet
from app.services import gemini, store
from app.services import sheets as sheet_svc
from app.services.personas import t, title_in

log = logging.getLogger("speakbook")

_COL = r"(?:column|field|कॉलम|कालम|स्तंभ)"
_ADD = r"(?:add|create|make|insert|jodo|jod\s+do|jodiye|daalo|banao|जोड़ो|जोड़\s+दो|जोड़िए|जोडा|जोड|बनाओ|डालो)"
_REMOVE = r"(?:remove|delete|drop|erase|hatao|hata\s+do|nikalo|mitao|हटाओ|हटा\s+दो|हटाइए|निकालो|मिटाओ|काढा|काढून\s+टाका)"
_ENTRY = r"(?:entry|entries|row|rows|record|records|line|एंट्री|एन्ट्री|लाइन|नोंद|ओळ)"
_LAST = r"(?:last|latest|previous|recent|aakhri|akhri|pichhli|आखिरी|आख़िरी|पिछली|पिछला|शेवटची|शेवटचा|मागची)"
_SHOW = r"(?:show|list|display|see|view|dikhao|dikhaiye|batao|दिखाओ|दिखाइए|बताओ|दाखवा|बघू)"
_NAMED = r"(?:called|named|for|of|naam\s+ka|नाम\s+का|नावाचा)"

# "add a new column called Customer Phone", "add column for supplier name"
_ADD_COL_A = re.compile(rf"^\s*(?:please\s+)?{_ADD}\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?{_COL}\s+(?:{_NAMED}\s+)?"
                        r"['\"]?(?P<col>.+?)['\"]?\s*[.!?]?\s*$", re.IGNORECASE)
# "add a supplier name column", "supplier name column jodo"
_ADD_COL_B = re.compile(rf"^\s*(?:please\s+)?{_ADD}\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?['\"]?(?P<col>.+?)['\"]?\s+{_COL}\s*[.!?]?\s*$",
                        re.IGNORECASE)
_ADD_COL_C = re.compile(rf"^\s*['\"]?(?P<col>.+?)['\"]?\s+(?:ka\s+|का\s+|चा\s+)?(?:naya\s+|नया\s+|नवीन\s+)?{_COL}\s+{_ADD}\s*[.!?]?\s*$",
                        re.IGNORECASE)
# "remove the payment status column", "delete column payment status", "payment status column hatao"
_DEL_COL_A = re.compile(rf"^\s*(?:please\s+)?{_REMOVE}\s+(?:the\s+)?['\"]?(?P<col>.+?)['\"]?\s+{_COL}\s*[.!?]?\s*$", re.IGNORECASE)
_DEL_COL_B = re.compile(rf"^\s*(?:please\s+)?{_REMOVE}\s+(?:the\s+)?{_COL}\s+(?:{_NAMED}\s+)?['\"]?(?P<col>.+?)['\"]?\s*[.!?]?\s*$",
                        re.IGNORECASE)
_DEL_COL_C = re.compile(rf"^\s*['\"]?(?P<col>.+?)['\"]?\s+(?:wala\s+|वाला\s+)?{_COL}\s+{_REMOVE}\s*[.!?]?\s*$", re.IGNORECASE)
# "rename the payment column to mode", "rename payment to mode", "change the payment column (name) to mode",
# "change column payment name to mode". A bare "change rice to 15" is a row edit, not a rename.
_RENAME_COL = re.compile(rf"^\s*(?:please\s+)?rename\s+(?:the\s+)?(?:{_COL}\s+)?['\"]?(?P<col>.+?)['\"]?\s+"
                         rf"(?:{_COL}\s+)?(?:to|as|into)\s+['\"]?(?P<new>.+?)['\"]?\s*[.!?]?\s*$", re.IGNORECASE)
_CHANGE_COL = re.compile(rf"^\s*(?:please\s+)?change\s+(?:the\s+)?(?:(?:{_COL}\s+['\"]?(?P<a>.+?)['\"]?)|(?:['\"]?(?P<b>.+?)['\"]?\s+{_COL}))"
                         r"(?:'s)?\s+(?:(?:name|title)\s+)?(?:to|as|into)\s+['\"]?(?P<new>.+?)['\"]?\s*[.!?]?\s*$", re.IGNORECASE)
# "delete the last entry", "aakhri entry hatao"
_DEL_LAST_A = re.compile(rf"{_REMOVE}.*{_LAST}.*{_ENTRY}", re.IGNORECASE)
_DEL_LAST_B = re.compile(rf"{_LAST}\s+{_ENTRY}\s+{_REMOVE}", re.IGNORECASE)
_SHOW_RE = re.compile(r"\b(?:show|list|display|see|view|dikhao|dikhaiye|batao)\b|दिखाओ|दिखाइए|दिखा\s+दो|बताओ|दाखवा|बघू",
                      re.IGNORECASE)
_ADD_ENTRY = re.compile(rf"^\s*(?:please\s+)?{_ADD}\b(?!.*{_COL})|{_ENTRY}\s+{_ADD}|(?:new|naya|nayi|नई|नया|नवीन)\s+{_ENTRY}",
                        re.IGNORECASE)
_ALL = re.compile(r"\b(?:all|every|sab|saari|sare)\b|सब|सारी|सारे|सर्व", re.IGNORECASE)
# "update Sakshi remaining amount as 30", "change the remaining amount of Sakshi to 30",
# "Sakshi ka remaining amount 30 kar do", "साक्षी की बाकी रकम 30 कर दो", "साक्षीची बाकी रक्कम 30 करा"
_UPDATE = re.compile(r"\b(?:update|updated|change|set|make|edit|correct|modify|badlo|badal|badlein|kar\s*do|kardo|"
                     r"karo|kar\s+dijiye|kariye|kara|karun\s+taka)\b"
                     r"|अपडेट|बदलो|बदल\s+दो|बदलें|बदला|कर\s+दो|कर\s+दें|कर\s+दीजिए|करो|कीजिए|करा|करून\s+टाका|सुधारो",
                     re.IGNORECASE)
# "add ..." / "... jodo" / "new entry" is a new row even when it names someone who is already there.
_ADDING = re.compile(rf"\b(?:add|insert|jodo|jod\s+do|jodiye|daalo)\b|जोड़ो|जोड़\s+दो|जोड़िए|डालो|जोडा"
                     rf"|(?:new|naya|nayi|नई|नया|नवीन)\s+{_ENTRY}", re.IGNORECASE)
# Clear edit words: an unplaced sentence with one of these is asked again, never saved as a new entry.
_EDITING = re.compile(r"\b(?:update|updated|change|set|edit|correct|modify|badlo|badal|badlein)\b"
                      r"|अपडेट|बदलो|बदल\s+दो|बदलें|बदला|सुधारो", re.IGNORECASE)
# Words around the row, the column and the value that are never the value itself.
_FILLER = {
    "update", "updated", "change", "set", "make", "edit", "correct", "modify", "please", "the", "a", "an", "of",
    "for", "in", "to", "as", "is", "now", "be", "value", "entry", "row", "record", "from", "with", "its", "his",
    "her", "their", "new", "ka", "ki", "ke", "ko", "se", "ab", "kar", "do", "karo", "kardo", "dijiye", "kariye",
    "kara", "karun", "taka", "badlo", "badal", "badlein", "hai", "hain", "wala", "wali", "chi", "cha", "che",
    "rs", "rs.", "rupees", "rupee", "rupaye", "rupay", "=", ":", "-", "₹",
    "का", "की", "के", "को", "से", "अब", "कर", "दो", "दें", "दीजिए", "करो", "कीजिए", "है", "अपडेट", "बदलो", "बदल",
    "बदलें", "बदला", "करा", "करून", "टाका", "सुधारो", "चा", "ची", "चे", "ला", "वाला", "वाली", "रुपये", "रुपए", "रुपया",
}
_YES = {"yes", "haan", "han", "ha", "true", "done", "paid", "हाँ", "हां", "हो", "होय"}
_NO = {"no", "nahi", "nahin", "false", "unpaid", "नहीं", "नाही"}

_TODAY = ("today", "today's", "todays", "aaj", "aj", "आज", "आजची", "आजच्या")
_YESTERDAY = ("yesterday", "yesterday's", "yesterdays", "kal", "कल", "काल", "कालची", "कालच्या")
_DAY_BEFORE = ("parso", "परसों", "परवा")
_MONTHS = {m: i for i, ms in enumerate((("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
                                       ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
                                       ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
                                       ("dec", "december")), start=1) for m in ms}
_DELETE_SAY = t("I will delete this entry: {s}", "मैं यह एंट्री हटा दूँगा: {s}", "मी ही नोंद काढेन: {s}")
_DAY_MONTH = re.compile(r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<m>[a-z]{3,9})\b", re.IGNORECASE)
_ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def _words(text: str) -> list[str]:
    # Split on spaces and punctuation, not \w: Devanagari vowel signs are not \w in Python's re.
    return [w for w in re.split(r"[\s,.!?;:|()\"]+", (text or "").lower()) if w]


def spoken_date(text: str, today: date | None = None) -> date | None:
    """today / yesterday / parso / '12 Dec' / 2026-12-12 in the owner's words -> a date, else None."""
    today = today or now_ist().date()
    w = set(_words(text))
    if w & set(_TODAY):
        return today
    if w & set(_YESTERDAY):
        return today - timedelta(days=1)
    if w & set(_DAY_BEFORE):
        return today - timedelta(days=2)
    m = _ISO.search(text or "")
    if m:
        try:
            return date.fromisoformat(m.group(0))
        except ValueError:
            return None
    m = _DAY_MONTH.search(text or "")
    if m and m.group("m").lower() in _MONTHS:
        try:
            d = date(today.year, _MONTHS[m.group("m").lower()], int(m.group("d")))
        except ValueError:
            return None
        return d if d <= today else d.replace(year=today.year - 1)
    return None


def _norm(s: str) -> str:
    return re.sub(r"[\s_]+", " ", str(s or "").strip().lower())


def find_column(sheet: Sheet, name: str) -> dict | None:
    """A column by its key or any of its titles (every language), exact first, then fuzzy."""
    want = _norm(name)
    if not want:
        return None
    for c in sheet.columns_json or []:
        names = {_norm(c["key"])} | {_norm(v) for v in (c.get("title") or {}).values()}
        if want in names:
            return c
    best, score = None, 0.0
    for c in sheet.columns_json or []:
        for n in {_norm(c["key"])} | {_norm(v) for v in (c.get("title") or {}).values()}:
            s = store.name_score(want, n)
            if s > score:
                best, score = c, s
    return best if score >= 0.8 else None


def _clean_col_name(raw: str) -> str:
    name = re.sub(r"^(?:a|an|the|new)\s+", "", raw.strip(), flags=re.IGNORECASE)
    name = re.sub(r"\s+(?:to|in)\s+(?:this|the)\s+(?:notebook|sheet|register)$", "", name, flags=re.IGNORECASE)
    return name.strip(" '\".,")[:60]


def new_column(name: str, lang: str) -> dict:
    from app.agents.configuration import guess_type, slug  # one column vocabulary for the whole app

    return {"key": slug(name), "title": {lang: name, "en": name}, "type": guess_type(name)}


def _row_date(row: dict) -> str:
    return str(row.get("created_at") or "")[:10]


def _summary(sheet: Sheet, row: dict, lang: str) -> str:
    """'12 Dec 2026 | Product: Rice, Quantity: 10' for confirmations: what the owner will lose or change."""
    parts = []
    for c in sheet.columns_json or []:
        v = (row.get("display") or {}).get(c["key"]) or (row.get("values") or {}).get(c["key"])
        if v not in (None, ""):
            parts.append(f"{title_in(c['title'], lang)}: {v}")
    d = _row_date(row)
    return (f"{d} | " if d else "") + ", ".join(parts[:6])


def _plan(action: str, lang: str, say: dict, **kw) -> dict:
    return {"action": action, "say": title_in(say, lang), **kw}


def _structure(change: dict, lang: str, say: dict, **fmt) -> dict:
    return _plan("structure", lang, {k: v.format(**fmt) for k, v in say.items()}, change=change)


# ── update an existing row by voice ───────────────────────────────────────────────────────
def _tokens(text: str) -> list[str]:
    """Words for matching: lowercase, "Sakshi's" -> "sakshi", Marathi "साक्षीची" keeps its own form."""
    out = []
    for w in _words(text):
        w = re.sub(r"['’]s$", "", w).strip("'’")
        if w:
            out.append(w)
    return out


def _find_span(tokens: list[str], phrase: list[str], taken: set[int], fuzzy: float = 1.0) -> tuple[int, int] | None:
    """Where `phrase` sits in `tokens` (not over already-used words): exact first, then per-word fuzzy."""
    n = len(phrase)
    if not n or n > len(tokens):
        return None
    for i in range(len(tokens) - n + 1):
        if taken & set(range(i, i + n)):
            continue
        if tokens[i:i + n] == phrase:
            return i, i + n
    if fuzzy < 1.0:
        for i in range(len(tokens) - n + 1):
            if taken & set(range(i, i + n)):
                continue
            # Marathi/Hindi case endings ride on the word ("साक्षीची", "sakshiki"): prefix counts too.
            if all(store.name_score(a, b) >= fuzzy or (len(b) >= 4 and a.startswith(b))
                   for a, b in zip(tokens[i:i + n], phrase)):
                return i, i + n
    return None


def _column_in(sheet: Sheet, tokens: list[str]) -> tuple[dict, tuple[int, int]] | None:
    """The editable column the sentence names (any language), the longest name winning."""
    best = None
    for fuzzy in (1.0, 0.85):
        for c in sheet.columns_json or []:
            if c.get("readonly"):
                continue
            names = {c["key"].replace("_", " ")} | {str(v) for v in (c.get("title") or {}).values()}
            for name in names:
                phrase = _tokens(name)
                span = _find_span(tokens, phrase, set(), fuzzy)
                if span and (best is None or span[1] - span[0] > best[1][1] - best[1][0]):
                    best = (c, span)
        if best:
            return best
    return None


def _row_in(sheet: Sheet, rows: list[dict], tokens: list[str], skip_col: str,
            taken: set[int]) -> tuple[dict, tuple[int, int]] | None:
    """The existing row whose name-like value (text / phone / option) the sentence says. Longest match wins;
    on a tie (two "Sakshi" rows) the newest one, which the confirmation names with its date."""
    cols = [c for c in sheet.columns_json or [] if c["key"] != skip_col and c["type"] in ("text", "phone", "enum")]
    best, best_len, best_at = None, 0, ""
    for fuzzy in (1.0, 0.85):
        for r in rows:
            if r.get("editable") is False:
                continue
            for c in cols:
                v = (r.get("values") or {}).get(c["key"])
                phrase = _tokens(str(v)) if v not in (None, "") else []
                if not phrase or all(re.fullmatch(r"[\d.,]+", w) for w in phrase):
                    continue  # a bare number is the new value, not who the row is
                span = _find_span(tokens, phrase, taken, fuzzy)
                if not span:
                    continue
                size, at = span[1] - span[0], str(r.get("created_at") or "")
                if size > best_len or (size == best_len and at > best_at):
                    best, best_len, best_at = (r, span), size, at
        if best:
            return best
    return None


def _value_for(col: dict, text: str, rest: list[str]):
    """The new value, read from what is left of the sentence after the row and the column."""
    words = [w for w in rest if w not in _FILLER]
    ctype = col["type"]
    if ctype in ("number", "money"):
        nums = re.findall(r"\d[\d,]*(?:\.\d+)?", " ".join(words))
        if not nums:
            return None
        n = float(nums[-1].replace(",", ""))
        return int(n) if n.is_integer() else n
    if ctype == "date":
        d = spoken_date(" ".join(rest))
        return d.isoformat() if d else None
    if ctype == "bool":
        if set(words) & _YES:
            return True
        if set(words) & _NO:
            return False
        return None
    if ctype == "enum":
        said = " ".join(words)
        for o in col.get("options") or []:
            if _norm(o) and (_norm(o) in said or store.name_score(_norm(o), said) >= 0.85):
                return o
        return None
    if not words:
        return None
    # Text / phone: keep the owner's own spelling and case, from the original sentence.
    m = re.search(r"(?:\bto\b|\bas\b|=|:)\s*(?P<v>[^=:]+?)\s*[.!?]?\s*$", text, re.IGNORECASE)
    if m and _tokens(m.group("v")) and all(w in words for w in _tokens(m.group("v"))):
        return m.group("v").strip(" '\"")[:200]
    return " ".join(words)[:200]


def _update_rule(sheet: Sheet, rows: list[dict], text: str, lang: str) -> dict | None:
    """'update Sakshi remaining amount as 30' -> change that cell of Sakshi's existing row, not a new entry.
    Needs an edit word, a column the notebook has, a row the notebook has and a value; else None."""
    if sheet.source == "register" or not _UPDATE.search(text) or _ADDING.search(text):
        return None
    tokens = _tokens(text)
    found = _column_in(sheet, tokens)
    if not found:
        return None
    col, cspan = found
    taken = set(range(*cspan))
    hit = _row_in(sheet, rows, tokens, col["key"], taken)
    if not hit:
        return None
    row, rspan = hit
    taken |= set(range(*rspan))
    value = _value_for(col, text, [w for i, w in enumerate(tokens) if i not in taken])
    if value is None:
        return None
    changes = {col["key"]: value}
    if not _numbers_ok(changes, text):  # rule 1: only a number the owner said
        return None
    what = f"{title_in(col['title'], lang)} → {value}"
    s = _summary(sheet, row, lang)
    return _plan("update_row", lang, {k: v.format(w=what, s=s) for k, v in _UPDATE_SAY.items()},
                 row_id=row["id"], changes=changes, summary=s)


_UPDATE_SAY = t("I will change {w} in this entry: {s}", "मैं इस एंट्री में {w} कर दूँगा: {s}",
                "मी या नोंदीत {w} करेन: {s}")


# ── rules ─────────────────────────────────────────────────────────────────────────────────
def _rules(sheet: Sheet, rows: list[dict], text: str, lang: str) -> dict | None:
    table = sheet.source == "table"
    m = _RENAME_COL.match(text) or _CHANGE_COL.match(text)
    if m and table:
        gd = m.groupdict()
        col = find_column(sheet, _clean_col_name(gd.get("col") or gd.get("a") or gd.get("b") or ""))
        new = _clean_col_name(m.group("new"))
        if col and new:
            old = title_in(col["title"], lang)
            return _structure({"kind": "update_column", "sheet": sheet.key, "column": col["key"],
                               "changes": {"title": {**col["title"], lang: new, "en": new}}}, lang,
                              t("I will rename the column {old} to {new}.", "मैं कॉलम {old} का नाम {new} कर दूँगा।",
                                "मी स्तंभ {old} चे नाव {new} करेन."), old=old, new=new)
    for rx in (_DEL_COL_A, _DEL_COL_B, _DEL_COL_C):
        m = rx.match(text)
        if m and table:
            col = find_column(sheet, _clean_col_name(m.group("col")))
            if col is None:
                return _plan("unknown", lang, t("This notebook has no column called '{c}'.".format(c=m.group("col").strip()),
                                                "इस नोटबुक में '{c}' नाम का कॉलम नहीं है।".format(c=m.group("col").strip()),
                                                "या वहीत '{c}' नावाचा स्तंभ नाही.".format(c=m.group("col").strip())))
            name = title_in(col["title"], lang)
            return _structure({"kind": "remove_column", "sheet": sheet.key, "column": col["key"]}, lang,
                              t("I will remove the column {c}. Saved values stay hidden and come back if you add it again.",
                                "मैं कॉलम {c} हटा दूँगा। पुरानी वैल्यू छिपी रहेंगी, फिर जोड़ने पर वापस आएँगी।",
                                "मी स्तंभ {c} काढेन. जुन्या नोंदी लपतील, पुन्हा जोडल्यास परत येतील."), c=name)
    for rx in (_ADD_COL_A, _ADD_COL_B, _ADD_COL_C):
        m = rx.match(text)
        if m and table:
            name = _clean_col_name(m.group("col"))
            if not name:
                break
            if find_column(sheet, name):
                return _plan("unknown", lang, t(f"This notebook already has a column '{name}'.",
                                                f"इस नोटबुक में '{name}' कॉलम पहले से है।",
                                                f"या वहीत '{name}' स्तंभ आधीच आहे."))
            return _structure({"kind": "add_column", "sheet": sheet.key, "column": new_column(name, lang),
                               "reason": f"Add '{name}'"}, lang,
                              t("I will add a new column called {c} to this notebook.",
                                "मैं इस नोटबुक में {c} नाम का नया कॉलम जोड़ दूँगा।",
                                "मी या वहीत {c} नावाचा नवीन स्तंभ जोडेन."), c=name)
    if _DEL_LAST_A.search(text) or _DEL_LAST_B.search(text):
        if not table:
            return _plan("unknown", lang, t("Entries here are removed from their own list, not from this notebook.",
                                            "यहाँ की एंट्री उनकी अपनी लिस्ट से हटती हैं, इस नोटबुक से नहीं।",
                                            "इथल्या नोंदी त्यांच्या स्वतःच्या यादीतून काढल्या जातात, या वहीतून नाही."))
        if not rows:
            return _plan("unknown", lang, t("There are no entries to delete.", "हटाने के लिए कोई एंट्री नहीं है।",
                                            "काढण्यासाठी कोणतीही नोंद नाही."))
        last = max(rows, key=lambda r: str(r.get("created_at") or ""))
        s = _summary(sheet, last, lang)
        return _plan("delete_row", lang, {k: v.format(s=s) for k, v in _DELETE_SAY.items()},
                     row_id=last["id"], summary=s)
    plan = _update_rule(sheet, rows, text, lang)
    if plan is not None:
        return plan
    if _SHOW_RE.search(text):
        d = spoken_date(text)
        if d is not None:
            n = sum(1 for r in rows if _row_date(r) == d.isoformat())
            return _plan("filter", lang, t(f"{n} entries on {d:%d %b %Y}.", f"{d:%d %b %Y} की {n} एंट्री।",
                                           f"{d:%d %b %Y} च्या {n} नोंदी."), date=d.isoformat(), query="")
        if _ALL.search(text):
            return _plan("filter", lang, t("Showing every entry.", "सारी एंट्री दिखा रहे हैं।", "सर्व नोंदी दाखवत आहे."),
                         date=None, query="")
    return None


# ── AI fallback ───────────────────────────────────────────────────────────────────────────
_SYSTEM = (
    "You turn one sentence from a small-business owner into ONE action on their notebook (a table). "
    "Reply with JSON only, one of:\n"
    '{"action":"add_row"}  (they want to write a new entry)\n'
    '{"action":"update_row","row":<index from rows>,"changes":{"<column key>":<value>}}\n'
    '{"action":"delete_row","row":<index from rows>}\n'
    '{"action":"filter","date":"YYYY-MM-DD" or null,"query":"<word to search, or empty>"}\n'
    '{"action":"add_column","title":"<column name in the owner\'s words>"}\n'
    '{"action":"remove_column","column":"<column key>"}\n'
    '{"action":"rename_column","column":"<column key>","title":"<new name>"}\n'
    '{"action":"unknown"}\n'
    "When the sentence names someone or something already in rows (a name, an item) and asks to change, "
    "update or set one of its values, that is update_row on that row, never add_row. "
    "Rules: pick the row by its date and values; never invent a row index. Copy values exactly as the owner "
    "said them; never compute, total or guess a number. Use only the column keys given. Relative days "
    "(today, yesterday, aaj, kal) are relative to `today`."
)


async def _ai(sheet: Sheet, rows: list[dict], text: str, lang: str) -> dict | None:
    recent = sorted(rows, key=lambda r: str(r.get("created_at") or ""), reverse=True)[:60]
    prompt = json.dumps({
        "sentence": text, "today": now_ist().date().isoformat(), "notebook": title_in(sheet.title, "en"),
        "can_change_structure": sheet.source == "table",
        "columns": [{"key": c["key"], "title": title_in(c["title"], "en"), "type": c["type"]}
                    for c in sheet.columns_json or []],
        "rows": [{"index": i, "date": _row_date(r), "values": r.get("values") or {}} for i, r in enumerate(recent)],
    }, ensure_ascii=False, default=str)
    try:
        out = await gemini.json_call(_SYSTEM, prompt, max_tokens=512)
    except gemini.GeminiError:  # includes AiKeyNotSet: the rules answer stands
        return None
    if not isinstance(out, dict):
        return None
    out["_rows"] = recent
    return out


def _numbers_ok(changes: dict, text: str) -> bool:
    from app.agents.data_management import _num_key, _numbers

    said = _numbers(text)
    for v in changes.values():
        if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"[\d,.₹\s]+", v.strip() or "x")):
            if _num_key(v) not in said:
                return False
    return True


def _check_ai(sheet: Sheet, out: dict, text: str, lang: str) -> dict | None:
    """The model's plan, accepted only if it points at real rows and columns and invents no number."""
    recent = out.get("_rows") or []
    action = out.get("action")
    cols = {c["key"]: c for c in sheet.columns_json or []}
    table = sheet.source == "table"

    def row_at() -> dict | None:
        i = out.get("row")
        return recent[i] if isinstance(i, int) and 0 <= i < len(recent) else None

    if action == "add_row":
        return _plan("add_row", lang, t("Let's write a new entry.", "नई एंट्री लिखते हैं।", "नवीन नोंद लिहूया."))
    if action == "filter":
        d = out.get("date")
        try:
            d = date.fromisoformat(d).isoformat() if d else None
        except (TypeError, ValueError):
            d = None
        return _plan("filter", lang, t("Here are the matching entries.", "ये रहीं मिलती एंट्री।", "या जुळणाऱ्या नोंदी."),
                     date=d, query=str(out.get("query") or "")[:60])
    if action == "delete_row" and (row := row_at()) and table:
        s = _summary(sheet, row, lang)
        return _plan("delete_row", lang, {k: v.format(s=s) for k, v in _DELETE_SAY.items()},
                     row_id=row["id"], summary=s)
    if action == "update_row" and (row := row_at()) and sheet.source != "register":
        changes = {k: v for k, v in (out.get("changes") or {}).items()
                   if k in cols and not cols[k].get("readonly") and v not in (None, "")}
        if not changes or not _numbers_ok(changes, text):
            return None
        what = ", ".join(f"{title_in(cols[k]['title'], lang)} → {v}" for k, v in changes.items())
        s = _summary(sheet, row, lang)
        return _plan("update_row", lang, {k: v.format(w=what, s=s) for k, v in _UPDATE_SAY.items()},
                     row_id=row["id"], changes=changes, summary=s)
    if not table:
        return None
    if action == "add_column" and (name := _clean_col_name(str(out.get("title") or ""))):
        if find_column(sheet, name):
            return None
        return _structure({"kind": "add_column", "sheet": sheet.key, "column": new_column(name, lang),
                           "reason": f"Add '{name}'"}, lang,
                          t("I will add a new column called {c} to this notebook.",
                            "मैं इस नोटबुक में {c} नाम का नया कॉलम जोड़ दूँगा।",
                            "मी या वहीत {c} नावाचा नवीन स्तंभ जोडेन."), c=name)
    if action == "remove_column" and (col := cols.get(str(out.get("column") or ""))):
        return _structure({"kind": "remove_column", "sheet": sheet.key, "column": col["key"]}, lang,
                          t("I will remove the column {c}. Saved values stay hidden and come back if you add it again.",
                            "मैं कॉलम {c} हटा दूँगा। पुरानी वैल्यू छिपी रहेंगी, फिर जोड़ने पर वापस आएँगी।",
                            "मी स्तंभ {c} काढेन. जुन्या नोंदी लपतील, पुन्हा जोडल्यास परत येतील."),
                          c=title_in(col["title"], lang))
    if action == "rename_column" and (col := cols.get(str(out.get("column") or ""))) and \
            (new := _clean_col_name(str(out.get("title") or ""))):
        old = title_in(col["title"], lang)
        return _structure({"kind": "update_column", "sheet": sheet.key, "column": col["key"],
                           "changes": {"title": {**col["title"], lang: new, "en": new}}}, lang,
                          t("I will rename the column {old} to {new}.", "मैं कॉलम {old} का नाम {new} कर दूँगा।",
                            "मी स्तंभ {old} चे नाव {new} करेन."), old=old, new=new)
    return None


# ── entry point ───────────────────────────────────────────────────────────────────────────
async def interpret(db, biz: Business, sheet: Sheet, text: str, lang: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise sheet_svc.SheetError("Say what you want to do in this notebook")
    if sheet.source == "register":
        # Register notebooks keep the voice confirmation flow (entries, balances, undo).
        return _plan("voice", lang, t("Saying it to SpeakBook.", "SpeakBook को बता रहे हैं।", "SpeakBook ला सांगत आहे."))
    rows = await sheet_svc.rows_json(db, biz, sheet)
    plan = _rules(sheet, rows, text, lang)
    if plan is not None:
        return plan
    out = await _ai(sheet, rows, text, lang)
    if out is not None:
        plan = _check_ai(sheet, out, text, lang)
        if plan is not None:
            return plan
    # "update Sakshi ..." that we could not place is asked again, never saved as a new entry.
    if _EDITING.search(text) and not _ADDING.search(text):
        return _plan("unknown", lang, t(
            "I couldn't tell which entry or column to change. Say it like: 'update Sakshi remaining amount to 30'.",
            "समझ नहीं आया कौन सी एंट्री या कॉलम बदलना है। ऐसे बोलें: 'साक्षी का remaining amount 30 कर दो'।",
            "कोणती नोंद किंवा स्तंभ बदलायचा ते समजले नाही. असे बोला: 'साक्षीची remaining amount 30 करा'."))
    # Words that read like an entry ("add rice 10 kg 650 cash", "name: Aata, price: 40") become drafts.
    if _ADD_ENTRY.search(text) or ":" in text or re.search(r"\d", text):
        return _plan("add_row", lang, t("Let's write a new entry.", "नई एंट्री लिखते हैं।", "नवीन नोंद लिहूया."))
    return _plan("unknown", lang, t(
        "I didn't catch that. Try: 'add a column Supplier', 'delete the last entry', 'show yesterday's entries'.",
        "समझ नहीं आया। ऐसे बोलें: 'सप्लायर कॉलम जोड़ो', 'आखिरी एंट्री हटाओ', 'कल की एंट्री दिखाओ'।",
        "समजले नाही. असे बोला: 'सप्लायर स्तंभ जोडा', 'शेवटची नोंद काढा', 'कालच्या नोंदी दाखवा'."))
