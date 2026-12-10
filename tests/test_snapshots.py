"""U0 baseline (PLAN M7): freeze what each business type gets today, so the universal-platform
refactors (config resolver, prompt registry, tool selection) can prove they changed nothing.

Per type: `/v1/capabilities`, the structure of `/v1/home`, `/v1/operations/today`, and the voice
planner's input (system prompt, tool list, PROFILE block) with Gemini mocked. Ids, dates and
timestamps are left out: the snapshots hold structure, words and tool names.

A snapshot changes only on purpose. To accept a change, run
    SNAPSHOT_UPDATE=1 pytest tests/test_snapshots.py
and review the diff of tests/snapshots/ like code (rule 7: Kirana must stay identical).
"""

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio

SNAP = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("SNAPSHOT_UPDATE") == "1"
TYPES = ("kirana", "tailor", "contractor", "dairy", "salon", "custom")
PLANNER_MARK = "You are the brain of SpeakBook"
APP_GOLDEN_TYPES = ("kirana", "tailor", "contractor", "dairy")
APP_FIXTURES = Path(__file__).resolve().parents[2] / "app" / "test" / "fixtures" / "home"
# The app's Home-golden fixtures are written / compared only where the app sits next to the backend (the
# monorepo). The backend's own CI checks out the backend alone: there the backend snapshots still run.
APP_PRESENT = (Path(__file__).resolve().parents[2] / "app" / "pubspec.yaml").is_file()
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(T[0-9:.+]+)?")


def sanitize(value):
    """Stable copy of an API answer: ids become id-1, id-2... and dates a fixed day."""
    ids: dict[str, str] = {}
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = _UUID.sub(lambda m: ids.setdefault(m.group(0), f"id-{len(ids) + 1}"), text)
    return json.loads(_DATE.sub("2026-01-01", text))


def check(name: str, value, base: Path = SNAP) -> None:
    """Compare `value` with tests/snapshots/<name>; write it instead when SNAPSHOT_UPDATE=1."""
    f = base / name
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if UPDATE or not f.exists():
        if not UPDATE:
            pytest.fail(f"missing snapshot {name}: run with SNAPSHOT_UPDATE=1 and commit it")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
        return
    assert f.read_text(encoding="utf-8") == text, f"snapshot {name} changed (SNAPSHOT_UPDATE=1 to accept on purpose)"


def home_shape(h: dict) -> dict:
    """The stable part of /v1/home: no ids, dates or times."""
    biz = {k: v for k, v in h["business"].items() if k not in ("id", "created_at", "updated_at")}
    return {
        "business": biz,
        "cards": [{k: c[k] for k in ("key", "kind", "title", "icon", "figure", "caption", "tone", "fields",
                                     "settings", "big_figure", "count")} for c in h["cards"]],
        "ledger": h["ledger"],
        "briefing": {"text": h["briefing"]["text"], "lines": h["briefing"]["lines"]},
        "quick_questions": h["quick_questions"],
        "examples": h["examples"],
        "intelligence_keys": sorted((h.get("intelligence") or {}).keys()),
    }


def tool_names(system: str) -> list[str]:
    """Tool names as the planner sees them: the `- name {args}` lines of the TOOLS sections."""
    return re.findall(r"^- ([a-z_]+) [{(]", system, flags=re.M)


@pytest.mark.parametrize("persona", TYPES)
async def test_type_snapshot(client, auth, persona):
    await onboard(client, auth, business_type=persona, business_name=f"{persona.title()} Test")
    cap = (await client.get("/v1/capabilities", headers=auth)).json()
    home = (await client.get("/v1/home", headers=auth)).json()
    today = (await client.get("/v1/operations/today", headers=auth)).json()
    cfg = (await client.get("/v1/config", headers=auth)).json()
    check(f"{persona}.json", {"capabilities": cap, "home": home_shape(home), "operations_today": today})
    if persona in APP_GOLDEN_TYPES and APP_PRESENT:
        # The same API answers feed the app's Home goldens (app/test/home_golden_test.dart).
        check(f"{persona}.json", sanitize({"capabilities": cap, "home": home, "config": cfg}), base=APP_FIXTURES)


def localized(cap: dict, home: dict) -> dict:
    """Everything the owner reads that depends on the business language."""
    return {
        "business_tab": (cap.get("business_tab") or {}).get("title"),
        "words": cap.get("words"),
        "examples": cap.get("examples"),
        "cards": [[c["title"], c["caption"]] for c in home["cards"]],
        "briefing": home["briefing"]["text"],
        "period": home["briefing"].get("period"),
        "quick_questions": [q["label"] for q in home["quick_questions"]],
    }


@pytest.mark.parametrize("persona", TYPES)
async def test_type_in_every_language_snapshot(client, auth, persona):
    """D44: every business type in all 23 languages. Records what each language shows today; a
    field listed under `same_as` is still the Hindi or English text (a fallback still to fill, PLAN UL)."""
    from app.services.lang import all_packs

    codes = [p["code"] for p in all_packs()]
    assert len(codes) == 23
    seen: dict[str, dict] = {}
    for code in codes:
        await onboard(client, auth, business_type=persona, business_name=f"{persona.title()} Test", languages=[code])
        cap = (await client.get("/v1/capabilities", headers=auth)).json()
        home = (await client.get("/v1/home", headers=auth)).json()
        assert cap["capabilities"] and home["business"], code  # every type opens in every language
        seen[code] = localized(cap, home)
    out = {}
    for code, view in seen.items():
        same = sorted(k for k, v in view.items() if v and code not in ("hi", "en")
                      and (v == seen["hi"][k] or v == seen["en"][k]))
        out[code] = {**view, "same_as_hi_or_en": same}
    check(f"languages/{persona}.json", out)


@pytest.fixture
def planner(monkeypatch):
    """Turn the planner on with Gemini mocked: record what it is sent, answer with a plain reply."""
    from app.core.config import get_settings
    from app.services import gemini

    sent: list[tuple[str, str]] = []

    async def json_call(system, prompt, max_tokens=2048, model=None):
        sent.append((system, prompt))
        if system.startswith(PLANNER_MARK):
            return {"kind": "conversation", "understood": "greeting", "reply_language": "hi",
                    "tool": "answer", "args": {"text": "नमस्ते"}}
        return {}

    async def text(system, prompt, json_mode=False, max_tokens=1024, **kw):
        return "नमस्ते"

    monkeypatch.setattr(gemini, "json_call", json_call)
    monkeypatch.setattr(gemini, "text", text)
    monkeypatch.setattr(get_settings(), "gemini_api_key", "test-key-not-real")
    return sent


@pytest.mark.parametrize("persona", TYPES)
async def test_planner_input_snapshot(client, auth, planner, persona):
    from app.core.config import get_settings

    key = get_settings().gemini_api_key
    get_settings().gemini_api_key = ""  # onboard without AI (custom would ask Gemini for a profile)
    await onboard(client, auth, business_type=persona, business_name=f"{persona.title()} Test")
    get_settings().gemini_api_key = key
    await say(client, auth, "namaste", {"id": ""})
    plans = [(s, p) for s, p in planner if s.startswith(PLANNER_MARK)]
    assert plans, "the planner was not called"
    system, prompt = plans[0]
    profile = json.loads(re.search(r"^PROFILE: (.*)$", prompt, flags=re.M).group(1))
    if persona == "kirana":  # U3: the Kirana prompt is byte-identical to the U0 baseline (rule 7)
        check("planner_system.txt", system)
    check(f"{persona}_planner.json", {"system_sha256": hashlib.sha256(system.encode()).hexdigest(),
                                      "tools": tool_names(system), "profile": profile,
                                      "prompt_sections": re.findall(r"^([A-Z][A-Z ]+[A-Z])(?: \([^)]*\))?:", prompt,
                                                                    flags=re.M)})


async def test_persona_comparisons_only_in_allowed_places():
    """Rule 6: no new `persona == ...` code paths. These are the only places left, each with a reason;
    removing one is welcome (shrink the list), adding one fails this test."""
    allowed = {
        # Onboarding: "custom" asks Gemini to build the notebook from the owner's words.
        "app/services/onboarding.py": 1,
    }
    root = Path(__file__).resolve().parents[1]
    found: dict[str, int] = {}
    pat = re.compile(r"""persona\s*(==|!=)\s*["']|persona\s+(not\s+)?in\s*\(\s*["']""")
    for f in (root / "app").rglob("*.py"):
        n = sum(1 for line in f.read_text(encoding="utf-8").splitlines()
                if pat.search(line) and not line.lstrip().startswith("#"))
        if n:
            found[f.relative_to(root).as_posix()] = n
    assert found == allowed


async def test_briefing_uses_capabilities_not_persona(client, auth):
    """U0: the briefing's 'material left' line follows the `sites` capability (contractor today),
    not a persona name; a kirana with the same stock does not get it."""
    for persona, phrase, expect in (("contractor", "cement 40 bori aaya", True), ("kirana", "chawal 40 kilo aaya", False)):
        await onboard(client, auth, business_type=persona, languages=["en"])
        await say(client, auth, phrase, {"id": ""})
        lines = (await client.get("/v1/briefing", headers=auth)).json()["lines"]
        assert any(" left" in l for l in lines) is expect, (persona, lines)
