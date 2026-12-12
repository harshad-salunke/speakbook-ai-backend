"""Build the app's bundled UI language packs (DECISIONS D44): app/assets/lang/<code>.json =
{key: translation} for every English screen string, so switching to Tamil, Telugu, ... changes every
screen at once and offline, instead of showing English until the server has translated the pack.

    python scripts/build_ui_packs.py            # the 20 languages the app does not write by hand
    python scripts/build_ui_packs.py ta te      # only these

Needs GEMINI_API_KEY (backend/.env) and the Dart SDK (exports the strings with
app/tool/export_ui_strings.dart). Sends only the app's own screen text, never owner data. Existing
translations are kept (only missing keys are added) and keys the app no longer has are dropped, so
re-run it after adding strings. Saved after every chunk: an interrupted run continues where it stopped.
"""

import asyncio
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_language_packs import HAND_WRITTEN, SCRIPT  # noqa: E402

APP = ROOT / "app"
OUT = APP / "assets" / "lang"
SLOT = re.compile(r"\{[^}]*\}|\$\w+")


def english() -> dict[str, str]:
    src = APP / "build" / "ui_strings_en.json"
    subprocess.run(["dart", "run", "tool/export_ui_strings.dart", str(src)], cwd=APP, check=True,
                   shell=sys.platform == "win32")
    return json.loads(src.read_text(encoding="utf-8"))


def usable(src: str, t: str, code: str) -> bool:
    """Non-empty, same placeholders, and written in the language's script (brand words and
    acronyms such as SpeakBook, GST, UPI may stay in Latin letters; an all-English answer may not)."""
    if not t or set(SLOT.findall(src)) != set(SLOT.findall(t)):
        return False
    if t == src:
        return not any(ch.isalpha() and ch.islower() for ch in SLOT.sub("", src))  # "GST", "UPI", "%"
    return any(ch.isalpha() and SCRIPT[code] in unicodedata.name(ch, "") for ch in t)


async def build(code: str, en: dict[str, str]) -> tuple[int, int]:
    from app.services import ai

    f = OUT / f"{code}.json"
    have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    have = {k: v for k, v in have.items() if k in en}  # drop strings the app no longer has
    todo = [k for k in en if not str(have.get(k, "")).strip()]
    kept = 0
    for i in range(0, len(todo), 100):
        chunk = {k: en[k] for k in todo[i:i + 100]}
        try:
            out = await ai.translate_ui(chunk, code)
        except Exception as e:  # one bad chunk: keep going, the next run fills it
            print(f"  {code}: chunk {i // 100 + 1} failed ({type(e).__name__})")
            continue
        for k, src in chunk.items():
            t = str(out.get(k, "")).strip()
            if usable(src, t, code):
                have[k] = t
                kept += 1
        OUT.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(dict(sorted(have.items())), ensure_ascii=False, indent=1) + "\n",
                     encoding="utf-8")
    return kept, len(en) - len(have)


async def main(codes: list[str]) -> None:
    from app.core.config import get_settings
    from app.services.lang import all_packs

    if not get_settings().ai_enabled:
        sys.exit("GEMINI_API_KEY is not set")
    en = english()
    for code in codes or [p["code"] for p in all_packs() if p["code"] not in HAND_WRITTEN]:
        added, missing = await build(code, en)
        print(f"{code}: {added} added, {missing} still missing")
    # The app loads only the packs listed here (never asks for a file that is not bundled).
    built = sorted(p.stem for p in OUT.glob("*.json") if p.stem != "index")
    (OUT / "index.json").write_text(json.dumps(built) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
