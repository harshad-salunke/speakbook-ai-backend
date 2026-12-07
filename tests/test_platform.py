"""Configurable platform: business-adaptive sheets, validation, isolation, approval-gated
configuration, Business Intelligence, tasks and agent routing. AI is off in tests."""

import uuid
from datetime import date, timedelta

import pytest

from app.agents.base import AgentRequest
from app.agents.orchestrator import choose
from app.services import analytics

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestWarning")


async def onboard(client, auth, **kw):
    body = {"owner_name": "Ramesh", "languages": ["en"], "city": "Pune", "state": "Maharashtra", **kw}
    r = await client.post("/v1/onboard", json=body, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()["business"]


async def sheets_by_key(client, auth):
    r = await client.get("/v1/sheets", headers=auth)
    assert r.status_code == 200, r.text
    return {s["key"]: s for s in r.json()["sheets"]}


@pytest.mark.asyncio
async def test_grocery_and_salon_get_different_sheets(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    s = await sheets_by_key(client, auth)
    for key in ("udhaar", "stock", "sales", "expenses", "customers", "products", "suppliers", "purchases", "expiry"):
        assert key in s, key
    assert s["stock"]["source"] == "register" and s["products"]["source"] == "table"
    assert "appointments" not in s

    salon = {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
    await onboard(client, salon, business_type="salon", business_name="Style Point")
    s2 = await sheets_by_key(client, salon)
    for key in ("customers", "services", "appointments", "employees", "sales"):
        assert key in s2, key
    assert "products" not in s2 and "expiry" not in s2
    # configure is idempotent
    assert len(await sheets_by_key(client, salon)) == len(s2)


@pytest.mark.asyncio
async def test_rows_are_validated_and_links_resolved(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = await sheets_by_key(client, auth)
    pid, sid, puid = s["products"]["id"], s["suppliers"]["id"], s["purchases"]["id"]

    r = await client.post(f"/v1/sheets/{pid}/rows", json={"values": {"name": "Aata", "unit": "KG", "selling_price": "₹40"}},
                          headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["values"] == {"name": "Aata", "unit": "kg", "selling_price": 40.0}
    bad = [{"name": "Tel", "selling_price": "abc"}, {"name": "Tel", "unit": "bucket"}, {"selling_price": 5},
           {"name": "Tel", "colour": "red"}, {"name": "Tel", "selling_price": -4}]
    for v in bad:
        r = await client.post(f"/v1/sheets/{pid}/rows", json={"values": v}, headers=auth)
        assert r.status_code == 422, v

    await client.post(f"/v1/sheets/{sid}/rows", json={"values": {"name": "Gupta Traders", "phone": "98220 12345"}},
                      headers=auth)
    r = await client.post(f"/v1/sheets/{puid}/rows", json={"values": {
        "date": "05/12/2026", "supplier": "gupta traders", "product": "aata", "qty": 20, "amount": 700}}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["row"]["values"]["date"] == "2026-12-05"
    rows = (await client.get(f"/v1/sheets/{puid}", headers=auth)).json()["rows"]
    assert rows[0]["display"] == {"supplier": "Gupta Traders", "product": "Aata"}
    # links never create records that do not exist
    r = await client.post(f"/v1/sheets/{puid}/rows", json={"values": {
        "date": "2026-12-05", "supplier": "Unknown Wholesale", "amount": 100}}, headers=auth)
    assert r.status_code == 422 and "Unknown Wholesale" in r.json()["detail"]
    # register-backed sheets are read-only here (voice/ledger keep their confirmation flow)
    r = await client.post(f"/v1/sheets/{s['sales']['id']}/rows", json={"values": {"amount": 5}}, headers=auth)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_businesses_are_isolated(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = await sheets_by_key(client, auth)
    other = {"Authorization": f"Bearer dev:{uuid.uuid4()}"}
    await onboard(client, other, business_type="kirana")
    r = await client.get(f"/v1/sheets/{s['products']['id']}", headers=other)
    assert r.status_code == 404
    r = await client.post(f"/v1/sheets/{s['products']['id']}/rows", json={"values": {"name": "X"}}, headers=other)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_ai_sheets_need_approval_and_validation(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/config/propose", json={"text": "new sheet Repairs with columns customer, item, repair date, charge"},
                          headers=auth)
    assert r.status_code == 200, r.text
    ch = r.json()["suggestions"][0]
    assert ch["status"] == "pending" and ch["kind"] == "add_sheet"
    assert "repairs" not in await sheets_by_key(client, auth)  # nothing applied yet
    types = {c["key"]: c["type"] for c in ch["payload"]["columns"]}
    assert types == {"customer": "text", "item": "text", "repair_date": "date", "charge": "money"}

    r = await client.post(f"/v1/config/changes/{ch['id']}/apply", headers=auth)
    assert r.status_code == 200 and r.json()["change"]["status"] == "applied"
    assert "repairs" in await sheets_by_key(client, auth)
    r = await client.post(f"/v1/config/changes/{ch['id']}/apply", headers=auth)
    assert r.status_code == 422  # can't apply twice

    r = await client.post("/v1/config/propose", json={"text": "add column warranty to repairs"}, headers=auth)
    cid = r.json()["suggestions"][0]["id"]
    await client.post(f"/v1/config/changes/{cid}/reject", headers=auth)
    cols = [c["key"] for c in (await sheets_by_key(client, auth))["repairs"]["columns"]]
    assert "warranty" not in cols
    # without AI, an unstructured request explains how to say it instead of guessing
    r = await client.post("/v1/config/propose", json={"text": "I want to remember birthdays"}, headers=auth)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_insights_from_voice_data(client, auth):
    await onboard(client, auth, business_type="kirana", languages=["hi"])
    s = {"id": ""}
    for text in ("aaj ki bikri 4500", "Ramesh 250 udhaar", "bijli 500 kharcha"):
        r = await client.post("/v1/turn", json={"transcript": text, "session_id": s["id"], "context": {"surface": "app"}},
                              headers=auth)
        s["id"] = r.json()["session_id"]
    r = await client.get("/v1/insights?period=week", headers=auth)
    assert r.status_code == 200, r.text
    d = r.json()
    k = {x["key"]: x for x in d["kpis"]}
    assert k["money_in"]["value"] == 4500 and k["money_out"]["value"] == 500 and k["net"]["value"] == 4000
    assert k["receivable"]["value"] == 250
    assert len(d["trend"]["labels"]) == 7 and d["trend"]["series"][0]["values"][-1] == 4500
    assert d["has_data"] and d["summary"]
    home = (await client.get("/v1/home", headers=auth)).json()
    assert home["intelligence"]["kpis"][0]["value"] == 4500
    assert [c["key"] for c in home["cards"]] == ["udhaar", "stock", "sales", "expenses"]  # cards kept


def _flows(days_ago_amounts, kind="in", today=date(2026, 12, 7), **kw):
    return [analytics.Flow(today - timedelta(days=d), kind, a, kw.get("reg", "sales"), kw.get("pid"))
            for d, a in days_ago_amounts]


def test_analytics_detects_drop_dues_and_low_stock():
    today = date(2026, 12, 7)
    flows = _flows([(d, 1000) for d in range(30, 60)]) + _flows([(d, 300) for d in range(0, 30)])
    flows += _flows([(45, 900)], kind="credit", pid="p1")
    data = analytics.Data(today=today, flows=flows, balances={"p1": 900.0}, people={"p1": "Ramesh"}, last_paid={},
                          first_credit={"p1": today - timedelta(days=45)},
                          stock={"aata": {"qty": 2, "unit": "kg", "low": 5, "used_30d": 30}}, entry_count=61)
    out = analytics.analyze(data, "month", "en", [])
    keys = {i["key"]: i for i in out["insights"]}
    assert keys["income_drop"]["severity"] == "critical" and keys["income_drop"]["evidence"]["change_pct"] == -70.0
    assert keys["overdue_dues"]["recommendation"]["action"] == "payment_reminders"
    assert keys["low_stock"]["evidence"]["items"][0]["days_left"] == 2.0
    assert out["insights"][0]["severity"] == "critical"
    assert out["health"]["score"] < 45


def test_forecast_is_linear_and_never_negative():
    proj, slope = analytics.linear_forecast([10, 20, 30, 40], 2)
    assert proj == [50.0, 60.0] and slope == 10
    proj, _ = analytics.linear_forecast([40, 30, 20, 10], 3)
    assert proj == [0.0, 0.0, 0.0]


@pytest.mark.asyncio
async def test_tasks_prepare_but_never_send(client, auth):
    await onboard(client, auth, business_type="kirana", languages=["hi"])
    await client.post("/v1/turn", json={"transcript": "Ramesh 250 udhaar", "context": {"surface": "app"}}, headers=auth)
    pid = (await client.get("/v1/people", headers=auth)).json()["people"][0]["id"]
    r = await client.post("/v1/tasks", json={"title": "Remind dues", "action": "payment_reminders",
                                             "payload": {"person_ids": [pid]}, "insight_key": "overdue_dues"}, headers=auth)
    task = r.json()["task"]
    assert task["status"] == "proposed" and task["sensitive"] and task["result"] == {}
    again = await client.post("/v1/tasks", json={"title": "Remind dues", "insight_key": "overdue_dues"}, headers=auth)
    assert again.json()["task"]["id"] == task["id"]  # no duplicate task per insight
    r = await client.post(f"/v1/tasks/{task['id']}/approve", headers=auth)
    res = r.json()["task"]["result"]
    assert res["sent"] == 0 and res["drafts"][0]["balance"] == 250 and "₹250" in res["drafts"][0]["text"]
    assert (await client.post(f"/v1/tasks/{task['id']}/approve", headers=auth)).status_code == 422


@pytest.mark.asyncio
async def test_extract_drafts_without_ai_and_routing(client, auth):
    await onboard(client, auth, business_type="kirana")
    pid = (await sheets_by_key(client, auth))["products"]["id"]
    r = await client.post(f"/v1/sheets/{pid}/extract", data={"text": "name: Aata, selling price: 40\nname: Tel, unit: litre"},
                          headers=auth)
    assert r.status_code == 200, r.text
    drafts = r.json()["drafts"]
    assert [d["valid"] for d in drafts] == [True, True] and drafts[0]["clean"]["selling_price"] == 40
    assert (await client.get(f"/v1/sheets/{pid}", headers=auth)).json()["rows"] == []  # drafts are not saved
    r = await client.post(f"/v1/sheets/{pid}/rows/batch", json={"rows": [d["values"] for d in drafts]}, headers=auth)
    assert len(r.json()["saved"]) == 2
    r = await client.post(f"/v1/sheets/{pid}/extract", data={"text": "name: aata"}, headers=auth)
    assert r.json()["drafts"][0]["duplicate_of"]

    assert choose(AgentRequest(text="business kaisa chal raha hai")) == "intelligence"
    assert choose(AgentRequest(text="new sheet Repairs with columns a, b")) == "configuration"
    assert choose(AgentRequest(text="Ramesh 250 udhaar")) == "operations"
    r = await client.post("/v1/agent", json={"text": "Ramesh 250 udhaar"}, headers=auth)
    assert r.json()["routed_to"] == "operations" and r.json()["data"]["turn"]["intent"] == "entries_saved"
    agents = (await client.get("/v1/agents")).json()["agents"]
    assert {a["name"] for a in agents} == {"configuration", "data", "operations", "intelligence", "actions"}
