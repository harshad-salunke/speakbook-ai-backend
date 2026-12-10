"""Live-model eval (PLAN F5 / U3): run the voice eval set through the REAL planner (Gemini) and report
accuracy per business type and language. Opt-in: needs GEMINI_API_KEY (backend/.env).

    python scripts/live_eval.py              # tests/evals/rules_path.jsonl, every case
    python scripts/live_eval.py kirana       # one type

Safe by design: a throwaway SQLite database (APP_ENV=test), never Supabase or real owner data; only the
eval sentences and the business profile go to Gemini. Prints no user data beyond the eval sentences.
"""

import asyncio
import json
import os
import sys
import tempfile
import uuid
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="speakbook-live-eval-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(_tmp, 'eval.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(Path(_tmp, "storage"))
os.environ["APP_ENV"] = "test"
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_SERVICE_KEY"] = ""
os.environ["SUPABASE_JWKS_URL"] = ""


REPLY_SCRIPT = {"hi": "DEVANAGARI", "mr": "DEVANAGARI", "bn": "BENGALI", "as": "BENGALI", "ta": "TAMIL",
                "te": "TELUGU", "kn": "KANNADA", "ml": "MALAYALAM", "gu": "GUJARATI", "pa": "GURMUKHI",
                "or": "ORIYA", "ur": "ARABIC"}


def replied_in_language(case: dict, out: dict) -> bool:
    """D44: a question asked in a non-Latin language is answered in that script (numbers aside)."""
    import unicodedata

    script = REPLY_SCRIPT.get(case["lang"])
    if not script or case["intent"] not in ("totals", "balance", "answer", "stock", "site_summary"):
        return True
    letters = [ch for ch in out.get("speak_text") or "" if ch.isalpha()]
    return bool(letters) and sum(script in unicodedata.name(ch, "") for ch in letters) / len(letters) >= 0.6


def ok(case: dict, out: dict) -> bool:
    if not replied_in_language(case, out):
        return False
    if case.get("speak_has") and case["speak_has"] not in (out.get("speak_text") or ""):
        return False
    card = out.get("card") or {}
    lines = " | ".join(f"{l.get('label', '')} {l.get('value', '')}" for l in card.get("lines") or [])
    if out.get("intent") in case.get("ai_intents", []):  # a different, also-correct answer with AI
        return "ai_line" not in case or case["ai_line"] in lines
    return (out.get("intent") == case["intent"]
            and ("line" not in case or case["line"] in lines)
            and ("line_not" not in case or case["line_not"] not in lines))


async def main(only: str = "") -> None:
    from httpx import ASGITransport, AsyncClient

    from app.core.config import get_settings
    from app.main import app, lifespan

    if not get_settings().ai_enabled:
        sys.exit("GEMINI_API_KEY is not set")
    cases = [json.loads(l) for name in ("rules_path.jsonl", "ai_path.jsonl")  # ai_path: AI-only cases
             for l in (ROOT / "tests" / "evals" / name).read_text(encoding="utf-8").splitlines() if l.strip()]
    cases = [c for c in cases if not only or c["type"] == only]
    score: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    fails = []
    async with lifespan(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", timeout=120) as client:
            for case in cases:
                auth = {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
                body = {"owner_name": "Ramesh", "languages": ["hi", "mr"], "city": "Pune", "state": "Maharashtra",
                        "business_type": case["type"]}
                await client.post("/v1/onboard", json=body, headers=auth)
                sid = ""
                for line in case.get("setup", []):  # earlier sentences of the same conversation
                    r0 = await client.post("/v1/turn", json={"transcript": line, "session_id": sid,
                                                             "context": {"surface": "app"}}, headers=auth)
                    sid = r0.json().get("session_id", sid) if r0.status_code == 200 else sid
                r = await client.post("/v1/turn", json={"transcript": case["said"], "session_id": sid,
                                                        "context": {"surface": "app"}}, headers=auth)
                out = r.json() if r.status_code == 200 else {"intent": f"HTTP {r.status_code}"}
                good = ok(case, out)
                for key in (case["type"], f"lang:{case['lang']}", "all"):
                    score[key][0] += good
                    score[key][1] += 1
                if not good:
                    fails.append((case["type"], case["said"], case["intent"], out.get("intent"),
                                  [l.get("value") for l in (out.get("card") or {}).get("lines") or []][:2]))
    print("\nLIVE EVAL (real planner)")
    for key, (g, n) in sorted(score.items()):
        print(f"  {key:12s} {g}/{n}  {round(100 * g / n)} %")
    print("\nMISSES (type, said, expected intent, got, card values):")
    for f in fails:
        print("  ", json.dumps(f, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else ""))
