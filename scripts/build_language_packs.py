"""Build the business-term language packs (DECISIONS D44, PLAN UL) for the 20 languages we do not
write by hand: backend/config/lang/<code>.json = {"status", "strings": {english: translation}}.

    python scripts/build_language_packs.py            # every language without a full pack
    python scripts/build_language_packs.py ta bn      # only these

Needs GEMINI_API_KEY (backend/.env). Sends only the app's own business terms (titles, tab names,
KPI labels), never owner data. Existing translations are kept: only missing strings are added, so a
reviewed pack is never overwritten. New packs are marked "draft" until a native speaker reviews them
(then set "status": "reviewed" by hand).
"""

import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

HAND_WRITTEN = ("hi", "mr", "en")
SCRIPT = {"bn": "BENGALI", "as": "BENGALI", "te": "TELUGU", "ta": "TAMIL", "gu": "GUJARATI", "ur": "ARABIC",
          "ks": "ARABIC", "sd": "ARABIC", "kn": "KANNADA", "or": "ORIYA", "ml": "MALAYALAM", "pa": "GURMUKHI",
          "mai": "DEVANAGARI", "ne": "DEVANAGARI", "kok": "DEVANAGARI", "doi": "DEVANAGARI", "brx": "DEVANAGARI",
          "sa": "DEVANAGARI", "sat": "OL CHIKI", "mni": "MEETEI MAYEK"}


def in_script(text: str, code: str) -> bool:
    """Every letter in the language's own script (a mixed or half-English answer is not kept)."""
    import unicodedata

    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and all(SCRIPT[code] in unicodedata.name(ch, "") for ch in letters)


async def build(code: str) -> int:
    from app.services import ai, config

    f = config.LANG_DIR / f"{code}.json"
    data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"status": "draft", "strings": {}}
    have = data.get("strings") or {}
    todo = [s for s in config.source_strings() if not str(have.get(s, "")).strip()]
    for i in range(0, len(todo), 60):
        chunk = {str(n): s for n, s in enumerate(todo[i:i + 60])}
        out = await ai.translate_ui(chunk, code)
        for n, s in chunk.items():
            t = str(out.get(n, "")).strip()
            # placeholders ({name}, {amount}…) must survive: the code fills them
            same_slots = set(re.findall(r"\{[^}]*\}", s)) == set(re.findall(r"\{[^}]*\}", t))
            if t and same_slots and in_script(re.sub(r"\{[^}]*\}", "", t), code):
                have[s] = t
    data["strings"] = dict(sorted(have.items()))
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return len(todo)


async def main(codes: list[str]) -> None:
    from app.core.config import get_settings
    from app.services.lang import all_packs

    if not get_settings().ai_enabled:
        sys.exit("GEMINI_API_KEY is not set")
    for code in codes or [p["code"] for p in all_packs() if p["code"] not in HAND_WRITTEN]:
        added = await build(code)
        print(f"{code}: {added} new strings")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
