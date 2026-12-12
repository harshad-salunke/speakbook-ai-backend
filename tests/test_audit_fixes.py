"""Regression tests for the bugs found in the finale audit (final/03_TESTING_AND_QA/bug_report.md).
Rules path (no AI key), like the rest of the suite."""

import json

import pytest

from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio


async def people(client, auth) -> dict:
    rows = (await client.get("/v1/people", headers=auth)).json()["people"]
    return {p["name"]: p for p in rows}


async def stock(client, auth) -> dict:
    r = await client.get("/v1/stock", headers=auth)
    return {i["key"]: i for i in r.json()["items"]}


async def kirana_with_stock(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    for body in ({"item": "Biscuit", "qty": 50, "unit": "pc", "price": 10},
                 {"item": "Tel", "qty": 20, "unit": "litre", "price": 150}):
        r = await client.post("/v1/inventory", json=body, headers=auth)
        assert r.status_code == 200, r.text


# BUG-02 ────────────────────────────────────────────────────────────────────────────────────
async def test_item_added_while_bill_waits_for_payment_edits_the_bill(client, auth):
    await kirana_with_stock(client, auth)
    s = {"id": ""}
    out = await say(client, auth, "Ramesh ka bill banao 3 biscuit", s)
    assert "30" in json.dumps(out, ensure_ascii=False)
    before = await stock(client, auth)
    out = await say(client, auth, "2 tel bhi jodo", s)
    dump = json.dumps(out, ensure_ascii=False)
    assert "330" in dump, dump
    after = await stock(client, auth)
    # Never a stock purchase: tel is only deducted once the bill is settled.
    assert after["tel"]["qty"] <= before["tel"]["qty"]
    out = await say(client, auth, "udhaar", s)
    p = await people(client, auth)
    assert p["Ramesh"]["balance"] == 330
    assert (await stock(client, auth))["tel"]["qty"] == 18


# BUG-01 / BUG-03 ───────────────────────────────────────────────────────────────────────────
async def test_tailor_spoken_price_and_kal_due_date(client, auth):
    await onboard(client, auth, business_type="tailor")
    s = {"id": ""}
    from datetime import timedelta

    from app.core.clock import now_ist
    out = await say(client, auth, "Priya ka blouse order 800 rupaye friday delivery", s)
    order = next(e for e in out["entries"] if e["register_key"] == "orders")
    assert order["values"]["price"] == 800 and order["amount"] == 800, out  # not the ₹500 rate card
    out = await say(client, auth, "Meena ka kurta 1200 rupaye mein kal dena hai", s)
    order = next(e for e in out["entries"] if e["register_key"] == "orders")
    assert order["values"]["price"] == 1200, out
    assert order["values"]["due"] == (now_ist().date() + timedelta(days=1)).isoformat(), out
    out = await say(client, auth, "kal kitni delivery hai", s)
    assert "Meena" in json.dumps(out, ensure_ascii=False), out


# BUG-15 / BUG-16 ───────────────────────────────────────────────────────────────────────────
async def test_full_names_match_existing_people(client, auth):
    r = await client.post("/v1/demo/seed", json={}, headers=auth)
    assert r.status_code == 200, r.text
    before = await people(client, auth)
    s = {"id": ""}
    out = await say(client, auth, "Ramesh Patil ko 300 udhaar diya", s)
    after = await people(client, auth)
    assert "Patil" not in after, out
    assert after["Ramesh Patil"]["balance"] == before["Ramesh Patil"]["balance"] + 300
    out = await say(client, auth, "Kamla Bai ka kitna baaki", s)
    assert "Kamla Bai" in out["speak_text"] and "₹" in out["speak_text"], out


# BUG-17 ────────────────────────────────────────────────────────────────────────────────────
async def test_bi_summary_has_no_absurd_growth_percent(client, auth):
    await client.post("/v1/demo/seed", json={}, headers=auth)
    r = await client.post("/v1/agent", json={"text": "business kaisa chal raha hai"}, headers=auth)
    assert r.status_code == 200
    text = r.json().get("speak_text") or ""
    import re
    for pct in re.findall(r"([\d,.]+)%", text):
        assert float(pct.replace(",", "")) < 500, text


# BUG-04 / BUG-14 ───────────────────────────────────────────────────────────────────────────
async def test_document_draft_without_ai(client, auth):
    await kirana_with_stock(client, auth)
    r = await client.post("/v1/documents/draft", json={"text": "Ramesh ke liye 2 biscuit ka bill"}, headers=auth)
    assert r.status_code == 200, r.text
    assert "Ramesh" in r.text and "biscuit" in r.text.lower()
    r = await client.post("/v1/invoices/draft", json={"text": "kuch bhi nahi"}, headers=auth)
    assert r.status_code < 500
    assert "kuch" not in r.text.lower(), r.text


# BUG-05 ────────────────────────────────────────────────────────────────────────────────────
async def test_low_stt_confidence_reads_back_before_saving(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "Ramesh 250 udhaar", s, confidence=0.3)
    assert out["intent"] != "entries_saved", out
    assert not (await people(client, auth)).get("Ramesh", {}).get("balance")
    out = await say(client, auth, "haan", s)
    assert out["intent"] == "entries_saved", out
    assert (await people(client, auth))["Ramesh"]["balance"] == 250
    # Normal confidence still saves straight away.
    out = await say(client, auth, "Suresh 100 udhaar", s, confidence=0.92)
    assert out["intent"] == "entries_saved"


# BUG-06 ────────────────────────────────────────────────────────────────────────────────────
async def test_rate_limit_does_not_apply_when_ai_is_off(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    for _ in range(35):
        r = await client.post("/v1/turn", json={"transcript": "aaj ki bikri", "session_id": s["id"],
                                                "context": {"surface": "app"}}, headers=auth)
        assert r.status_code == 200, r.text


# BUG-07 / BUG-08 / BUG-09 ──────────────────────────────────────────────────────────────────
async def test_number_edge_cases(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "Ramesh -500 udhaar", s)
    assert out["intent"] != "entries_saved", out
    out = await say(client, auth, "Ramesh 99999999999 udhaar", s)
    assert "e+" not in out["speak_text"], out
    await say(client, auth, "Ramesh 150 udhaar", s)
    out = await say(client, auth, "aaj kiska pending hai?", s)
    assert "1 लोगों" not in out["speak_text"], out


# BUG-10 ────────────────────────────────────────────────────────────────────────────────────
async def test_config_agent_hint_in_owner_language(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/agent", json={"text": "ek naya sheet banao delivery boy ke naam aur area"}, headers=auth)
    assert r.status_code == 200
    text = r.json().get("speak_text") or ""
    assert "Say it like" not in text, text


# BUG-11 / BUG-18 ───────────────────────────────────────────────────────────────────────────
async def test_best_seller_and_running_out_questions(client, auth):
    await client.post("/v1/demo/seed", json={}, headers=auth)
    s = {"id": ""}
    out = await say(client, auth, "sabse zyada kaun sa item bikta hai", s)
    assert "खत्म" not in out["speak_text"] and out["intent"] != "not_understood", out
    out = await say(client, auth, "kya khatam ho raha hai", s)
    assert out["intent"] != "not_understood", out
