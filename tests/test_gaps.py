"""Milestone M1 (docs/PLAN.md): the known gaps G1, G3-G9, the agent trace and the new
configuration change kinds. AI is off, like every other suite."""

import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from app.agents.base import AgentRequest, keyword_hit
from app.agents.orchestrator import choose
from app.db import sync_columns

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestWarning")


async def onboard(client, auth, **kw):
    body = {"owner_name": "Ramesh", "languages": ["hi"], "city": "Pune", "state": "Maharashtra", **kw}
    r = await client.post("/v1/onboard", json=body, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()["business"]


async def say(client, auth, text, session, **extra):
    r = await client.post("/v1/turn", json={"transcript": text, "session_id": session["id"],
                                            "context": {"surface": "app"}, **extra}, headers=auth)
    assert r.status_code == 200, r.text
    out = r.json()
    session["id"] = out["session_id"]
    return out


async def sheets_by_key(client, auth):
    r = await client.get("/v1/sheets", headers=auth)
    assert r.status_code == 200, r.text
    return {s["key"]: s for s in r.json()["sheets"]}


async def propose(client, auth, **body):
    r = await client.post("/v1/config/propose", json=body, headers=auth)
    return r


async def apply(client, auth, r):
    assert r.status_code == 200, r.text
    cid = r.json()["suggestions"][0]["id"]
    out = await client.post(f"/v1/config/changes/{cid}/apply", headers=auth)
    assert out.status_code == 200, out.text
    return out.json()["change"]


# ── G4 + G3: registers added by voice get a sheet; removal is confirmed and reversible ─────
@pytest.mark.asyncio
async def test_register_by_voice_gets_sheet_and_removal_is_reversible(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "naya register: Petrol", s)
    assert out["intent"] == "update_profile"
    assert "petrol" in await sheets_by_key(client, auth)  # G4: sheet right away

    r = await client.post("/v1/entries", json={"entries": [{"register_key": "petrol", "amount": 500}]}, headers=auth)
    assert r.status_code == 200, r.text

    out = await say(client, auth, "register hata: Petrol", s)
    assert out["followup"] and out["intent"] == "update_profile"  # asks first: it has an entry
    assert "petrol" in await sheets_by_key(client, auth)  # nothing removed yet
    out = await say(client, auth, "haan", s)
    assert "petrol" not in await sheets_by_key(client, auth)
    home = (await client.get("/v1/home", headers=auth)).json()
    assert all(c.get("key") != "petrol" for c in home["cards"])

    out = await say(client, auth, "naya register: Petrol", s)
    assert out["intent"] == "update_profile" and "1" in out["speak_text"]  # restored with its 1 entry
    sheet = (await sheets_by_key(client, auth))["petrol"]
    rows = (await client.get(f"/v1/sheets/{sheet['id']}", headers=auth)).json()["rows"]
    assert [r["values"]["amount"] for r in rows] == [500]

    out = await say(client, auth, "naya register: Petrol", s)
    assert out["intent"] == "update_profile"  # already there: no duplicate
    assert sum(1 for k in await sheets_by_key(client, auth) if k.startswith("petrol")) == 1


@pytest.mark.asyncio
async def test_register_removal_can_be_cancelled(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "naya register: Petrol", s)
    await client.post("/v1/entries", json={"entries": [{"register_key": "petrol", "amount": 100}]}, headers=auth)
    await say(client, auth, "register hata: Petrol", s)
    out = await say(client, auth, "nahi", s)
    assert out["intent"] == "cancelled"
    assert "petrol" in await sheets_by_key(client, auth)


# ── G5: dairy milk register belongs to the milk collection module ─────────────────────────
@pytest.mark.asyncio
async def test_dairy_milk_sheet_in_milk_module(client, auth):
    await onboard(client, auth, business_type="dairy")
    assert (await sheets_by_key(client, auth))["milk"]["module"] == "milk_collection"


# ── G6: deleting the business deletes its document files ──────────────────────────────────
@pytest.mark.asyncio
async def test_delete_business_removes_document_files(client, auth):
    await onboard(client, auth, business_type="kirana")
    await client.post("/v1/entries", json={"entries": [{"register_key": "udhaar", "person": "Suresh", "amount": 300,
                                                        "delta": 300}]}, headers=auth)
    r = await client.post("/v1/documents", json={"type": "statement", "person": "Suresh"}, headers=auth)
    assert r.status_code == 200, r.text
    folder = Path(os.environ["STORAGE_DIR"])
    before = {p.name for p in folder.glob("*.*")}
    assert before, "a document file should exist"
    r = await client.delete("/v1/business", headers=auth)
    assert r.json()["deleted"] is True and r.json()["files_removed"] >= 1
    assert len({p.name for p in folder.glob("*.*")}) < len(before)


# ── G7 + trace: whole-word routing, routing steps returned ────────────────────────────────
def test_keyword_routing_uses_whole_words():
    assert choose(AgentRequest(text="multitasking is hard today")) == "operations"
    assert choose(AgentRequest(text="show my tasks")) == "actions"
    assert keyword_hit("नया रजिस्टर बनाओ", "नया रजिस्टर")
    assert not keyword_hit("शीटों में", "शीट")  # a vowel sign continues the word
    assert keyword_hit("ये शीट दिखाओ", "शीट")


@pytest.mark.asyncio
async def test_agent_response_has_trace(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/agent", json={"intent": "config.overview"}, headers=auth)
    trace = r.json()["trace"]
    assert trace[0] == "route:configuration (intent config.overview)" and trace[-1].startswith("done:")


# ── new configuration change kinds ────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_remove_update_and_delete_need_approval(client, auth):
    await onboard(client, auth, business_type="kirana")
    await apply(client, auth, await propose(client, auth, text="new sheet Repairs with columns customer, item, charge"))
    sheet = (await sheets_by_key(client, auth))["repairs"]
    r = await client.post(f"/v1/sheets/{sheet['id']}/rows", json={"values": {"customer": "Asha", "item": "fan",
                                                                             "charge": "250"}}, headers=auth)
    assert r.status_code == 200, r.text

    # retype: money -> number keeps the value; nothing changes until approved
    r = await propose(client, auth, text="change column charge in repairs to number")
    assert r.json()["suggestions"][0]["kind"] == "update_column"
    assert {c["key"]: c["type"] for c in (await sheets_by_key(client, auth))["repairs"]["columns"]}["charge"] == "money"
    await apply(client, auth, r)
    assert {c["key"]: c["type"] for c in (await sheets_by_key(client, auth))["repairs"]["columns"]}["charge"] == "number"

    # a type the existing rows don't fit is refused at propose time
    r = await propose(client, auth, change={"kind": "update_column", "sheet": "repairs", "column": "charge",
                                            "changes": {"type": "date"}})
    assert r.status_code == 422 and "row" in r.json()["detail"]

    await apply(client, auth, await propose(client, auth, text="rename column item in repairs to product"))
    cols = {c["key"]: c["title"] for c in (await sheets_by_key(client, auth))["repairs"]["columns"]}
    assert cols["item"] == "product"

    await apply(client, auth, await propose(client, auth, text="remove column item from repairs"))
    cols = [c["key"] for c in (await sheets_by_key(client, auth))["repairs"]["columns"]]
    assert cols == ["customer", "charge"]
    # the naming column can't go
    r = await propose(client, auth, change={"kind": "remove_column", "sheet": "repairs", "column": "customer"})
    assert r.status_code == 422

    # register sheets are not changed this way
    r = await propose(client, auth, change={"kind": "remove_column", "sheet": "udhaar", "column": "amount"})
    assert r.status_code == 422

    r = await propose(client, auth, text="delete sheet repairs")
    assert "1" in r.json()["suggestions"][0]["reason"]  # tells how many rows go with it
    await apply(client, auth, r)
    assert "repairs" not in await sheets_by_key(client, auth)


# ── G1: sessions are stored and scoped to their business ──────────────────────────────────
@pytest.mark.asyncio
async def test_session_belongs_to_one_business(client, auth):
    await onboard(client, auth, business_type="kirana")
    other = {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
    await onboard(client, other, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "250 likh do", s)
    assert out["followup"]
    mine = s["id"]
    theirs = {"id": mine}
    out = await say(client, other, "udhaar", theirs)
    assert theirs["id"] != mine  # another business never continues this session
    out = await say(client, auth, "udhaar", s)
    assert out["intent"] == "ask_person" and s["id"] == mine


# ── G9: new columns are added at startup ──────────────────────────────────────────────────
def test_sync_columns_adds_missing_columns(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with eng.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE tasks (id VARCHAR(36) PRIMARY KEY, business_id VARCHAR(36), title VARCHAR(200))")
        added = sync_columns(conn)
    assert "tasks.status" in added and "tasks.payload_json" in added
    assert "status" in {c["name"] for c in inspect(eng).get_columns("tasks")}
    with eng.begin() as conn:
        assert sync_columns(conn) == []  # idempotent
