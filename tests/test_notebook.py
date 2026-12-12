"""Notebook commands (POST /v1/sheets/{id}/command): one sentence -> one plan, confirmed by the owner.

AI is off in tests, so these cover the rules path that must work without a key (rule 4). Nothing is
saved by the command itself: rows change only through the row routes, and structure changes only when
the pending ConfigChange is applied.
"""

import uuid
from datetime import date

import pytest

from app.services import notebook
from tests.test_platform import onboard, sheets_by_key

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestWarning")


async def _products(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    s = await sheets_by_key(client, auth)
    return s["products"]


async def _cmd(client, auth, sheet_id, text, status=200):
    r = await client.post(f"/v1/sheets/{sheet_id}/command", json={"text": text}, headers=auth)
    assert r.status_code == status, r.text
    return r.json()


@pytest.mark.asyncio
async def test_add_column_is_only_proposed_until_confirmed(client, auth):
    p = await _products(client, auth)
    plan = await _cmd(client, auth, p["id"], "Add a new column called Supplier Name")
    assert plan["action"] == "structure" and "Supplier Name" in plan["say"]
    [sug] = plan["suggestions"]
    assert sug["kind"] == "add_column" and sug["status"] == "pending"
    s = await sheets_by_key(client, auth)
    assert "supplier_name" not in [c["key"] for c in s["products"]["columns"]]  # nothing changed yet
    r = await client.post(f"/v1/config/changes/{sug['id']}/apply", headers=auth)
    assert r.status_code == 200, r.text
    s = await sheets_by_key(client, auth)
    assert "supplier_name" in [c["key"] for c in s["products"]["columns"]]
    # The same column twice is refused in words, not proposed again.
    again = await _cmd(client, auth, p["id"], "add a column supplier name")
    assert again["action"] == "unknown" and "already" in again["say"]


@pytest.mark.asyncio
async def test_remove_and_rename_column_keep_existing_rows(client, auth):
    p = await _products(client, auth)
    r = await client.post(f"/v1/sheets/{p['id']}/rows", json={"values": {"name": "Aata", "unit": "KG", "selling_price": 40}},
                          headers=auth)
    assert r.status_code == 200, r.text
    plan = await _cmd(client, auth, p["id"], "remove the unit column")
    assert plan["action"] == "structure" and plan["suggestions"][0]["kind"] == "remove_column"
    await client.post(f"/v1/config/changes/{plan['suggestions'][0]['id']}/apply", headers=auth)
    plan = await _cmd(client, auth, p["id"], "rename selling price to MRP")
    assert plan["suggestions"][0]["kind"] == "update_column", plan
    await client.post(f"/v1/config/changes/{plan['suggestions'][0]['id']}/apply", headers=auth)
    r = await client.get(f"/v1/sheets/{p['id']}", headers=auth)
    body = r.json()
    cols = {c["key"]: c["title"] for c in body["sheet"]["columns"]}
    assert "unit" not in cols and cols["selling_price"] == "MRP"
    [row] = body["rows"]
    assert row["values"]["name"] == "Aata" and row["values"]["selling_price"] == 40  # records intact


@pytest.mark.asyncio
async def test_unknown_column_is_said_not_guessed(client, auth):
    p = await _products(client, auth)
    plan = await _cmd(client, auth, p["id"], "remove the payment status column")
    assert plan["action"] == "unknown" and "payment status" in plan["say"]


@pytest.mark.asyncio
async def test_delete_last_entry_plans_and_names_the_row(client, auth):
    p = await _products(client, auth)
    for name in ("Aata", "Chawal"):
        await client.post(f"/v1/sheets/{p['id']}/rows", json={"values": {"name": name}}, headers=auth)
    plan = await _cmd(client, auth, p["id"], "Delete the last entry")
    assert plan["action"] == "delete_row" and "Chawal" in plan["summary"]
    r = await client.get(f"/v1/sheets/{p['id']}", headers=auth)
    assert len(r.json()["rows"]) == 2  # the command deletes nothing; the app does after "yes"
    hi = await _cmd(client, auth, p["id"], "आखिरी एंट्री हटाओ")
    assert hi["action"] == "delete_row" and hi["row_id"] == plan["row_id"]


@pytest.mark.asyncio
async def test_show_entries_of_a_day(client, auth):
    p = await _products(client, auth)
    await client.post(f"/v1/sheets/{p['id']}/rows", json={"values": {"name": "Aata"}}, headers=auth)
    plan = await _cmd(client, auth, p["id"], "Show me all entries from today")
    assert plan["action"] == "filter" and plan["date"] == notebook.now_ist().date().isoformat()
    assert plan["say"].startswith("1 ")
    plan = await _cmd(client, auth, p["id"], "show all entries")
    assert plan["action"] == "filter" and plan["date"] is None


@pytest.mark.asyncio
async def test_add_entry_gives_drafts_or_an_empty_form(client, auth):
    p = await _products(client, auth)
    plan = await _cmd(client, auth, p["id"], "Add a new entry for today")
    assert plan["action"] == "add_row" and plan["drafts"] == []
    plan = await _cmd(client, auth, p["id"], "name: Aata, selling price: 40")
    assert plan["action"] == "add_row"
    [d] = plan["drafts"]
    assert d["values"]["name"] == "Aata" and d["valid"]


@pytest.mark.asyncio
async def test_register_notebook_uses_the_voice_flow_and_is_scoped(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    s = await sheets_by_key(client, auth)
    plan = await _cmd(client, auth, s["udhaar"]["id"], "Ramesh ko 200 udhaar")
    assert plan["action"] == "voice"
    # Another business can't run commands on this notebook.
    other = {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
    await onboard(client, other, business_type="kirana", business_name="Other")
    await _cmd(client, other, s["products"]["id"], "delete the last entry", status=404)


def test_spoken_dates():
    today = date(2026, 12, 12)
    assert notebook.spoken_date("show yesterday's entries", today) == date(2026, 12, 11)
    assert notebook.spoken_date("काल च्या नोंदी", today) == date(2026, 12, 11)
    assert notebook.spoken_date("आज की एंट्री", today) == today
    assert notebook.spoken_date("entries of 10 Dec", today) == date(2026, 12, 10)
    assert notebook.spoken_date("entries of 20 dec", today) == date(2025, 12, 20)
    assert notebook.spoken_date("show everything", today) is None


# ── upload a photo / PDF: which notebook it belongs in ───────────────────────────────────
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


async def _suggest(client, auth, status=200, mime="image/png", data=PNG):
    r = await client.post("/v1/sheets/suggest", files={"file": ("old.png", data, mime)}, headers=auth)
    assert r.status_code == status, r.text
    return r.json()


@pytest.mark.asyncio
async def test_upload_suggests_a_real_notebook_and_lists_the_rest(client, auth, monkeypatch):
    from app.services import gemini

    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    seen = {}

    async def fake(system, prompt, image, mime="image/jpeg"):
        seen["mime"] = mime
        return {"sheet": "suppliers", "reason": "A supplier list", "ranked": ["purchases", "made_up"]}

    monkeypatch.setattr(gemini, "vision_json", fake)
    out = await _suggest(client, auth)
    assert out["sheet"]["key"] == "suppliers" and out["reason"] == "A supplier list"
    keys = [c["key"] for c in out["candidates"]]
    assert keys[:2] == ["suppliers", "purchases"] and "made_up" not in keys
    s = await sheets_by_key(client, auth)
    assert "udhaar" in keys and s["udhaar"]["source"] == "register"  # old register pages: the app imports them
    assert "customers" in keys  # people notebook takes rows too
    pdf = await _suggest(client, auth, mime="application/pdf", data=b"%PDF-1.4 test")
    assert seen["mime"] == "application/pdf" and pdf["sheet"]["key"] == "suppliers"


@pytest.mark.asyncio
async def test_upload_pick_outside_the_business_is_ignored(client, auth, monkeypatch):
    from app.services import gemini

    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")

    async def fake(system, prompt, image, mime="image/jpeg"):
        return {"sheet": "appointments", "reason": "x"}  # a salon notebook this shop does not have

    monkeypatch.setattr(gemini, "vision_json", fake)
    out = await _suggest(client, auth)
    assert out["sheet"] is None and out["reason"] == "" and out["candidates"]  # the owner picks


@pytest.mark.asyncio
async def test_upload_without_ai_or_with_a_wrong_file(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    await _suggest(client, auth, status=503)
    await _suggest(client, auth, status=415, mime="text/plain", data=b"hello")


@pytest.mark.asyncio
async def test_new_notebook_in_hindi_without_ai_gets_distinct_columns(client, auth):
    await onboard(client, auth, business_type="tailor", business_name="Sita Tailors", languages=["hi"])
    r = await client.post("/v1/config/propose", json={"text": "नई नोटबुक रिपेयर जिसमें ग्राहक, सामान, तारीख, चार्ज"},
                          headers=auth)
    assert r.status_code == 200, r.text
    [sug] = r.json()["suggestions"]
    r = await client.post(f"/v1/config/changes/{sug['id']}/apply", headers=auth)
    assert r.status_code == 200, r.text
    s = await sheets_by_key(client, auth)
    [new] = [x for x in s.values() if x["title"] == "रिपेयर"]
    assert [c["title"] for c in new["columns"]] == ["ग्राहक", "सामान", "तारीख", "चार्ज"]
    assert len({c["key"] for c in new["columns"]}) == 4  # Hindi names no longer all become 'field'


@pytest.mark.asyncio
async def test_config_gives_this_trades_notebook_examples_in_the_owners_language(client, auth):
    await onboard(client, auth, business_type="tailor", business_name="Sita Tailors", languages=["mr"])
    ex = (await client.get("/v1/config", headers=auth)).json()["notebook_examples"]
    assert ex and all("वही" in e for e in ex) and any("अल्टरेशन" in e for e in ex)
    other = {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
    await onboard(client, other, business_type="dairy", business_name="Gokul Dairy")
    ex = (await client.get("/v1/config", headers=other)).json()["notebook_examples"]
    assert any("Cattle feed" in e for e in ex)  # dairy's own examples (English business)
