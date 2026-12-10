"""U3 (PLAN M7): per-type voice eval set on the rules path (AI off), tests/evals/rules_path.jsonl.

Each case: utterance → expected intent and a card line it must (or must not) show.
- status "pass": must keep passing (regression net, Kirana first).
- status "known_gap": recorded honestly; if one starts passing, this test fails so the file is
  updated (flip it to "pass"). Gaps are planned work (U4, UL), never hidden.
"""

import json
from pathlib import Path

import pytest

from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio
CASES = [json.loads(line) for line in (Path(__file__).parent / "evals" / "rules_path.jsonl")
         .read_text(encoding="utf-8").splitlines() if line.strip()]


def ok(case: dict, out: dict) -> bool:
    card = out.get("card") or {}
    lines = " | ".join(f"{l.get('label', '')} {l.get('value', '')}" for l in card.get("lines") or [])
    return (out.get("intent") == case["intent"]
            and ("line" not in case or case["line"] in lines)
            and ("line_not" not in case or case["line_not"] not in lines))


@pytest.mark.parametrize("case", CASES, ids=[f"{c['type']}:{c['said'][:30]}" for c in CASES])
async def test_rules_path_eval(client, auth, case):
    await onboard(client, auth, business_type=case["type"])
    s = {"id": ""}
    for line in case.get("setup", []):  # what the owner said before (e.g. the entry being corrected)
        await say(client, auth, line, s)
    out = await say(client, auth, case["said"], s)
    passed = ok(case, out)
    if case["status"] == "pass":
        assert passed, (case, out.get("intent"), out.get("card"))
    else:
        assert not passed, f"known gap now works, mark it 'pass' in rules_path.jsonl: {case['said']}"


async def test_eval_set_shape():
    assert {c["type"] for c in CASES} >= {"kirana", "tailor", "contractor", "dairy"}
    assert all(c["status"] in ("pass", "known_gap") and (c["status"] == "pass" or c.get("note")) for c in CASES)


async def test_older_notebook_learns_new_register_words(client, auth):
    """A contractor onboarded before the 'workers' words were added still understands them:
    built-in words are merged at read time, the stored spec is not rewritten."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Register

    biz = await onboard(client, auth, business_type="contractor")
    async with session_scope() as db:
        reg = (await db.execute(select(Register).where(Register.business_id == biz["id"],
                                                       Register.key == "labour"))).scalar_one()
        old = dict(reg.fields_json)
        old["words"] = [w for w in old["words"] if w not in ("workers", "kaamgar")]
        old["present_words"] = [w for w in old["present_words"] if w != "kaam kiya"]
        reg.fields_json = old
        await db.commit()
    out = await say(client, auth, "Aaj project par 8 workers ne kaam kiya", {"id": ""})
    lines = " ".join(f"{l.get('label', '')} {l.get('value', '')}" for l in (out.get("card") or {}).get("lines") or [])
    assert out["intent"] == "entries_saved" and "हाज़िरी 8" in lines, out


@pytest.mark.parametrize("persona,first,fix,line", [
    ("kirana", "Ramesh 300 udhaar", "galat, 300 nahi 350", "उधार +₹350"),
    ("kirana", "Ramesh 300 udhaar", "300 की जगह 350", "उधार +₹350"),
    ("kirana", "Ramesh 300 on credit", "not 300, 250", "+₹250"),
    ("contractor", "आज 12 मजदूर आए", "12 nahi 14", "हाज़िरी 14"),
    ("dairy", "Ramesh 12 litre fat 4.2", "12 nahi 10", "10 L"),
    ("kirana", "10 बोरी आटा आया", "10 nahi 8", "+8 bag"),
])
async def test_correct_last_entry_by_voice(client, auth, persona, first, fix, line):
    """U4 edit_entry (no-AI path): one number of the last entry is changed; both numbers were said."""
    await onboard(client, auth, business_type=persona)
    s = {"id": ""}
    await say(client, auth, first, s)
    out = await say(client, auth, fix, s)
    lines = " ".join(f"{l.get('label', '')} {l.get('value', '')}" for l in (out.get("card") or {}).get("lines") or [])
    assert out["intent"] == "correct" and line in lines, out


async def test_correction_refused_when_the_number_is_not_in_the_last_entry(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 300 udhaar", s)
    out = await say(client, auth, "700 nahi 750", s)
    assert out["intent"] == "correct" and out["ok"] is False
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    assert people[0]["balance"] == 300
