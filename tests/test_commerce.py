"""Stock with prices, voice invoices that deduct stock, and the Business Health Guardian.

The bug these cover: "inventory of biscuit with price 10 and quantity 50" saved only the
quantity, and a bill never took the sold goods out of the stock.
"""

from datetime import date, timedelta

from app.services import analytics, guardian, inventory
from tests.test_flows import onboard, say


async def _stock(client, auth):
    r = await client.get("/v1/inventory", headers=auth)
    assert r.status_code == 200, r.text
    return {i["key"]: i for i in r.json()["items"]}, r.json()["summary"]


async def test_spoken_stock_keeps_its_price(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "I am having the inventory of biscuit with price 10 and quantity 50", s)
    assert out["intent"] == "entries_saved", out
    out = await say(client, auth, "Parle-G 40 packet aaya, 5 rupaye each", s)
    assert out["intent"] == "entries_saved", out
    items, summary = await _stock(client, auth)
    assert items["biscuit"]["qty"] == 50 and items["biscuit"]["price"] == 10
    assert items["parle g"]["qty"] == 40 and items["parle g"]["price"] == 5
    assert summary["value"] == 50 * 10 + 40 * 5


def test_planner_price_aliases_become_rate():
    v = inventory.normalize_stock_values({"name": "biscuit", "quantity": 50, "price": 10})
    assert v == {"item": "biscuit", "qty": 50.0, "rate": 10.0}
    assert inventory.normalize_stock_values({"item": "tel", "qty": 2, "mrp": "180"})["rate"] == 180.0


async def test_walk_in_voice_bill_records_sale_and_deducts_stock(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "biscuit 50 packet price 10", s)
    out = await say(client, auth, "bill: 3 biscuit", s)
    assert out["intent"] == "bill", out
    assert out["document"]["gross"] == 30 and out["document"]["number"] == "INV-0001"
    assert out["document"]["total"] == 0  # paid at the counter
    items, _ = await _stock(client, auth)
    assert items["biscuit"]["qty"] == 47
    home = (await client.get("/v1/home", headers=auth)).json()
    sales = next(c for c in home["cards"] if c["key"] == "sales")
    assert "30" in sales["figure"]


async def test_credit_bill_deducts_stock_and_adds_udhaar(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "cheeni 20 kilo aayi 42 rupaye kilo", s)
    # No "udhaar ya paise mile?" (2026-12-12): a customer's bill is booked on their account at once.
    out = await say(client, auth, "Ramesh ka bill: cheeni 2 kilo", s)
    assert out["intent"] == "bill" and out["document"]["total"] == 84 and out["followup"] is None
    items, _ = await _stock(client, auth)
    assert items["cheeni"]["qty"] == 18
    # Undo removes the whole bill: the udhaar and the stock movement.
    await say(client, auth, "galat ho gaya", s)
    items, _ = await _stock(client, auth)
    assert items["cheeni"]["qty"] == 20


async def test_invoice_screen_draft_and_create(client, auth):
    await onboard(client, auth, business_type="kirana")
    for body in ({"item": "biscuit", "qty": 50, "unit": "pkt", "price": 10},
                 {"item": "sugar", "qty": 10, "unit": "kg", "price": 45}):
        r = await client.post("/v1/inventory", json=body, headers=auth)
        assert r.status_code == 200, r.text
    r = await client.post("/v1/invoices/draft", json={"text": "Suresh ko 2 biscuit, 1 kilo sugar"}, headers=auth)
    d = r.json()
    assert r.status_code == 200 and d["customer"] == "Suresh", d
    lines = {l["name"]: l for l in d["items"]}
    assert lines["biscuit"]["price"] == 10 and lines["biscuit"]["price_source"] == "stock"
    assert d["total"] == 2 * 10 + 1 * 45 and not d["missing_prices"]
    r = await client.post("/v1/invoices", json={"customer": "Suresh", "payment": "credit",
                                                "items": [{"name": l["name"], "qty": l["qty"], "unit": l["unit"]}
                                                          for l in d["items"]]}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["invoice"]["total"] == 65
    items, _ = await _stock(client, auth)
    # "sugar" is a catalog alias of "cheeni" (profiles/kirana.json): one item, one stock line.
    assert items["biscuit"]["qty"] == 48 and items["cheeni"]["qty"] == 9
    inv = (await client.get("/v1/invoices", headers=auth)).json()
    assert inv["invoices"][0]["customer"] == "Suresh" and inv["invoices"][0]["status"] == "credit"
    assert inv["today"]["count"] == 1 and inv["today"]["total"] == 65
    # A price nobody said and the stock does not have is refused, never guessed.
    r = await client.post("/v1/invoices", json={"items": [{"name": "kesar", "qty": 1}]}, headers=auth)
    assert r.status_code == 422 and "kesar" in r.json()["detail"]
    # Credit needs a customer.
    r = await client.post("/v1/invoices", json={"payment": "credit", "items": [{"name": "biscuit", "qty": 1}]},
                          headers=auth)
    assert r.status_code == 422


async def test_guardian_endpoint(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    r = (await client.get("/v1/guardian", headers=auth)).json()
    assert r["score"] is None and r["has_data"] is False
    await say(client, auth, "biscuit 4 packet", s)  # in stock, low, no price
    await say(client, auth, "aaj ki bikri 4500", s)
    await say(client, auth, "Ramesh 800 udhaar", s)
    r = (await client.get("/v1/guardian", headers=auth)).json()
    assert isinstance(r["score"], int) and 0 <= r["score"] <= 100
    keys = {p["key"] for p in r["pillars"]}
    assert {"cash", "collections", "stock", "habit"} <= keys
    recs = {x["key"]: x for x in r["recommendations"]}
    assert "set_prices" in recs and recs["set_prices"]["action"] == "open_inventory"


def _data(**kw):
    today = date(2026, 12, 8)
    base = dict(today=today, flows=[], balances={}, people={}, last_paid={}, first_credit={}, stock={},
                entry_count=30, entry_days={today - timedelta(days=i) for i in range(14)})
    base.update(kw)
    return analytics.Data(**base)


def test_guardian_reorders_fast_sellers_and_collects_old_dues():
    today = date(2026, 12, 8)
    flows = [analytics.Flow(today - timedelta(days=i), "in", 1000, "sales") for i in range(30)]
    data = _data(flows=flows, balances={"p1": 6000.0}, people={"p1": "Ramesh"},
                 first_credit={"p1": today - timedelta(days=45)})
    stock = [{"key": "aata", "name": "aata", "qty": 3, "unit": "kg", "price": 40, "value": 120, "low_at": 5,
              "status": "low", "sold_7d": 14, "sold_30d": 60, "last_sold": today.isoformat(), "days_cover": 1.5},
             {"key": "kesar", "name": "kesar", "qty": 10, "unit": "g", "price": 300, "value": 3000, "low_at": 5,
              "status": "ok", "sold_7d": 0, "sold_30d": 0, "last_sold": None, "days_cover": None}]
    bi = analytics.analyze(data, "month", "en", [], {})
    out = guardian.assess(data, bi, stock, "en")
    recs = {r["key"]: r for r in out["recommendations"]}
    # 14 days of 2 kg/day = 28, minus 3 in stock = 25
    assert recs["reorder"]["items"][0] == {"label": "aata", "value": "25 kg", "note": "3 kg left"}
    assert recs["reorder"]["action"] == "draft_purchase_order"
    assert recs["collect"]["action"] == "payment_reminders" and recs["collect"]["payload"]["person_ids"] == ["p1"]
    assert recs["slow_stock"]["impact"]["value"] == 3000
    assert out["recommendations"][0]["priority"] == "high"
    pill = {p["key"]: p for p in out["pillars"]}
    assert pill["habit"]["score"] == 100 and pill["cash"]["score"] == 100
