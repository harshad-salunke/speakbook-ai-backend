"""Build Speaky's counter phrases for the languages without a built-in pack (UL, D44), shipped in
backend/config/speaky/<code>.json so no install translates at the first customer.

    python scripts/build_speaky_packs.py            # every language without a pack
    python scripts/build_speaky_packs.py ur pa      # only these

Needs GEMINI_API_KEY. Sends only Speaky's own phrase templates (no customer or owner data). Keeps a
phrase only when it keeps its {placeholders}, has no digits and is written in the language's own
script; the rest fall back to Hindi. Files are "draft" until a native speaker reviews them.
"""

import asyncio
import json
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SCRIPT = {"as": "BENGALI", "ur": "ARABIC", "ks": "ARABIC", "sd": "ARABIC", "ml": "MALAYALAM", "pa": "GURMUKHI",
          "mai": "DEVANAGARI", "ne": "DEVANAGARI", "kok": "DEVANAGARI", "doi": "DEVANAGARI", "brx": "DEVANAGARI",
          "sa": "DEVANAGARI", "sat": "OL CHIKI", "mni": "MEETEI MAYEK"}


def in_script(text: str, script: str) -> bool:
    import re

    letters = [ch for ch in re.sub(r"\{[^}]*\}|UPI", "", text) if ch.isalpha()]
    return bool(letters) and all(script in unicodedata.name(ch, "") for ch in letters)


async def build(code: str) -> tuple[int, int]:
    from app.services import gemini, speaky_lang

    src = speaky_lang.PACKS["hi"]
    system = ("Translate the values of this JSON object from Hindi into the language with ISO code "
              f"'{code}', in its own script, as a polite shop assistant would speak at a counter. Keep every "
              "{placeholder} exactly as it is. Keep 'UPI'. No digits. Return the same keys as JSON.")
    out = await gemini.json_call(system, json.dumps(src, ensure_ascii=False), max_tokens=8000)
    out = out if isinstance(out, dict) else {}
    good = {k: v.strip() for k, v in out.items() if k in src and speaky_lang._valid(src[k], v)
            and in_script(v, SCRIPT[code])}
    f = speaky_lang.SHIPPED_DIR / f"{code}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"status": "draft", "phrases": dict(sorted(good.items()))}, ensure_ascii=False,
                            indent=1) + "\n", encoding="utf-8")
    return len(good), len(src)


async def main(codes: list[str]) -> None:
    from app.core.config import get_settings

    if not get_settings().ai_enabled:
        sys.exit("GEMINI_API_KEY is not set")
    for code in codes or sorted(SCRIPT):
        try:
            kept, total = await build(code)
            print(f"{code}: {kept}/{total} phrases kept")
        except Exception as e:  # one language failing never stops the rest
            print(f"{code}: failed ({e.__class__.__name__})")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
