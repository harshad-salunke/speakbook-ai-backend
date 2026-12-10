# Business-term language packs (DECISIONS D44)

One file per language that is not written by hand (all except hi, mr, en):
`<code>.json` = `{"status": "draft" | "reviewed", "strings": {"<English text>": "<translation>"}}`.

- Built by `python scripts/build_language_packs.py` (needs the Gemini key); it only adds missing strings.
- `services/config.py` reads them through one fallback chain: language → pack → base language → English.
- A native speaker reviews a pack, fixes it by hand and sets `"status": "reviewed"`.
- `GET /v1/config` lists the terms that still fall back in `untranslated`.
