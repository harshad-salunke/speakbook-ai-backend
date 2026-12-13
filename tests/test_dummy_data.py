"""Demo data on the owner's current business (app/dummy): fill, the demo moments it is built for, clear."""

import pytest

from tests.test_flows import onboard
from tests.test_speaky import brain, chip, say, start  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("persona", ["kirana", "tailor", "contractor"])
async def test_fill_gives_insights_money_and_stock_then_clear(client, auth, persona):
    await onboard(client, auth, business_type=persona, business_name="Demo")
    assert (await client.get("/v1/dummy", headers=auth)).json() == {
        "supported": True, "persona": persona, "filled": False, "added_at": None}
    r = await client.post("/v1/dummy/fill", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["filled"] is True
    # Only once.
    assert (await client.post("/v1/dummy/fill", headers=auth)).status_code == 422

    ins = (await client.get("/v1/home/insights", headers=auth)).json()["insights"]
    types = {i["type"] for i in ins}
    assert len(ins) >= 3 and "start" not in types, ins
    want = {"kirana": {"collect", "out_stock", "supplier_due"},
            "tailor": {"deliveries_due", "late_orders", "collect"},
            "contractor": {"wages_due", "site_material_low", "collect"}}[persona]
    assert want <= types, types
    s = (await client.get("/v1/finance/summary", params={"period": "all"}, headers=auth)).json()
    assert s["money_in"] > 0
    st = (await client.get("/v1/stock", headers=auth)).json()["items"]
    assert st and all(i["qty"] >= 0 for i in st), [(i["name"], i["qty"]) for i in st if i["qty"] < 0]

    r = await client.post("/v1/dummy/clear", headers=auth)
    assert r.status_code == 200 and r.json()["filled"] is False and r.json()["removed_entries"] > 0
    assert (await client.get("/v1/stock", headers=auth)).json()["items"] == []
    assert (await client.get("/v1/finance/receivables", headers=auth)).json()["count"] == 0
    assert (await client.get("/v1/people", headers=auth)).json().get("people", []) == []
    # And it can be added again.
    assert (await client.post("/v1/dummy/fill", headers=auth)).status_code == 200


async def test_kirana_stock_levels_for_speaky_demo(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Demo")
    await client.post("/v1/dummy/fill", headers=auth)
    st = {i["name"].lower(): i for i in (await client.get("/v1/stock", headers=auth)).json()["items"]}
    assert "parle-g" not in st and "parle g" not in st
    assert st["maggi"]["qty"] == 3 and st["maggi"]["status"] == "low"
    assert st["namak"]["qty"] == 0 and st["namak"]["status"] == "out"
    assert st["cheeni"]["status"] == "low"
    assert st["aata"]["qty"] == 42 and st["aata"]["status"] == "ok"
    assert st["ghee"]["price"] == 0  # no selling price: Speaky asks the owner


async def test_kirana_speaky_asks_owner_for_missing_and_short_items(client, auth, brain):
    """The live demo flow, with Gemini's structured read recorded (as in test_speaky)."""
    await onboard(client, auth, business_type="kirana", business_name="Demo", languages=["hi"])
    await client.post("/v1/dummy/fill", headers=auth)
    sid = (await start(client, auth))["session"]["id"]
    # In stock and priced: straight on the bill at the shop's price (aata ₹45/kg).
    brain.append({"items": [{"phrase": "aata", "catalog_hint": "aata", "qty": 2, "unit": "kg"}],
                  "intents": ["request_items"]})
    out = await say(client, auth, sid, "do kilo aata dena", lang="hi")
    assert out["owner_question"] is None and out["basket"]["total"] == 90, out
    # Parle-G is not in the shop at all: Speaky asks the owner.
    brain.append({"items": [{"phrase": "Parle-G", "catalog_hint": "Parle-G", "qty": 1, "unit": "pkt"}],
                  "intents": ["request_items"]})
    out = await say(client, auth, sid, "ek Parle-G biscuit", lang="hi")
    assert out["owner_question"] and out["owner_question"]["type"] == "unknown", out
    await chip(client, auth, sid, "no")
    # Only 3 Maggi left, customer wants 5: Speaky asks, offering Yippee instead.
    brain.append({"items": [{"phrase": "Maggi", "catalog_hint": "Maggi", "qty": 5, "unit": "pkt"}],
                  "intents": ["request_items"]})
    out = await say(client, auth, sid, "paanch Maggi", lang="hi")
    q = out["owner_question"]
    assert q and q["type"] == "stock", out
    assert any(c["id"].startswith("sub:") and "Yippee" in c["label"] for c in q["chips"]), q
