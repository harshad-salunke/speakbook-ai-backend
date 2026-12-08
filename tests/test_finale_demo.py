"""Demo data (Phase 7): each persona's demo business gives real insights, Paisa figures and bills."""

import pytest

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("persona", ["kirana", "tailor", "contractor", "dairy"])
async def test_demo_business_has_insights_and_paisa(client, auth, persona):
    r = await client.post("/v1/demo/seed", json={"persona": persona}, headers=auth)
    assert r.status_code == 200, r.text
    ins = (await client.get("/v1/home/insights", headers=auth)).json()["insights"]
    assert 2 <= len(ins) <= 5 and all(i["type"] != "start" for i in ins), ins
    assert all(i["text"] and i["action"]["label"] for i in ins)
    # "all": right after midnight on the 1st, this month has no money yet.
    s = (await client.get("/v1/finance/summary", params={"period": "all"}, headers=auth)).json()
    assert s["money_in"] > 0
    rec = (await client.get("/v1/finance/receivables", headers=auth)).json()
    pay = (await client.get("/v1/finance/payables", headers=auth)).json()
    assert rec["count"] + pay["count"] > 0
    st = (await client.get("/v1/stock", headers=auth)).json()
    assert st["items"], persona
    home = (await client.get("/v1/home", headers=auth)).json()
    assert home["business"]["persona"] == persona
