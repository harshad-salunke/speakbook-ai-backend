"""UI enhancement fixes (session 2026-12-12): bills keep their payment method and number in the
notebooks, scanned purchases fill the stock notebook's Rate column, Home insights leave government
schemes out, and "Ask quickly" shows only what the business's notebooks can answer."""

from types import SimpleNamespace

import pytest

from tests.test_finale_flows import PNG, vision  # noqa: F401  (fixture)
from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio


async def _sheet_rows(client, auth, key):
    sheets = (await client.get("/v1/sheets", headers=auth)).json()["sheets"]
    sid = next(s["id"] for s in sheets if s["key"] == key)
    return (await client.get(f"/v1/sheets/{sid}", headers=auth)).json()["rows"]


async def test_upi_bill_counts_as_upi_and_rows_carry_the_bill_number(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "aata 50 kilo aaya 40 rupaye kilo", s)
    r = await client.post("/v1/invoices", json={"customer": "", "payment": "upi",
                                                "items": [{"name": "aata", "qty": 2, "unit": "kg", "price": 50}]},
                          headers=auth)
    assert r.status_code == 200, r.text
    number = r.json()["invoice"]["number"]
    assert number
    summary = (await client.get("/v1/finance/summary", params={"period": "today"}, headers=auth)).json()
    assert summary["upi"] == 100 and summary["cash"] == 0
    sales = await _sheet_rows(client, auth, "sales")
    row = next(x for x in sales if x["values"].get("bill_no") == number)
    assert row["values"]["payment"] == "upi" and row["values"]["amount"] == 100
    assert number in row["values"]["note"]
    stock_rows = await _sheet_rows(client, auth, "stock")
    # One row per item (2026-12-13): aata is 50 − 2, and its row carries the newest movement's bill no.
    aata = [x for x in stock_rows if x["values"]["item"] == "aata"]
    assert len(aata) == 1 and aata[0]["values"]["qty"] == 48 and aata[0]["values"].get("bill_no") == number


async def test_cash_bill_stays_cash(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/invoices", json={"payment": "cash", "items": [{"name": "sabun", "qty": 1, "price": 30}]},
                          headers=auth)
    assert r.status_code == 200, r.text
    summary = (await client.get("/v1/finance/summary", params={"period": "today"}, headers=auth)).json()
    assert summary["cash"] == 30 and summary["upi"] == 0


async def test_scanned_bill_fills_the_stock_notebook(client, auth, vision):  # noqa: F811
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/scan", files={"file": ("bill.png", PNG, "image/png")}, headers=auth)
    rev = r.json()["review"]
    body = {"scan_id": r.json()["scan_id"], "supplier": rev["supplier"]["name"], "bill_no": rev["bill_no"],
            "bill_date": rev["bill_date"], "bill_total": rev["bill_total"],
            "lines": [{"item": l["match"] or l["item"], "qty": l["qty"], "unit": l["unit"], "rate": l["rate"]}
                      for l in rev["lines"]]}
    assert (await client.post("/v1/purchases", json=body, headers=auth)).status_code == 200
    rows = await _sheet_rows(client, auth, "stock")
    tel = next(x for x in rows if x["values"].get("item") == "tel")
    assert tel["values"]["rate"] == 145 and tel["values"]["qty"] == 12
    assert tel["values"]["supplier"].startswith("Sharma") and tel["values"]["bill_no"] == rev["bill_no"]
    # Buying never changes the selling price.
    items = {i["key"]: i for i in (await client.get("/v1/stock", headers=auth)).json()["items"]}
    assert items["tel"]["buy_price"] == 145 and not items["tel"].get("price")


async def test_home_insights_leave_schemes_out(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 250 udhaar", s)
    out = (await client.post("/v1/insights/rebuild", headers=auth)).json()["insights"]
    assert all(i["type"] != "scheme" for i in out)
    from app.services import insights_engine
    assert "scheme" in insights_engine.HOME_EXCLUDED


class _Ctx:
    """Just what home.quick_questions reads from a turn context."""

    def __init__(self, persona, regs, stored=None):
        self.biz = SimpleNamespace(persona=persona, profile_json={"quick_questions": stored or []})
        self.regs = [SimpleNamespace(key=k, kind=kind, spec=spec or {}) for k, kind, spec in regs]
        self.lang = "en"

    def kinds(self, *kinds):
        return [r for r in self.regs if r.kind in kinds]

    def reg(self, key):
        return next((r for r in self.regs if r.key == key), None)


async def test_quick_questions_follow_category_and_notebooks():
    from app.services.home import quick_questions

    kirana = [("udhaar", "ledger", None), ("stock", "quantity", None), ("sales", "money", None),
              ("expenses", "money", None)]
    labels = [q["label"] for q in quick_questions(_Ctx("kirana", kirana))]
    assert labels == ["Today's account", "Who owes?", "Today's sales", "Low stock"]  # Kirana unchanged
    # Without a stock register "Low stock" is not offered; without a khata, "Who owes?" is not.
    no_stock = [r for r in kirana if r[0] != "stock"]
    assert "Low stock" not in [q["label"] for q in quick_questions(_Ctx("kirana", no_stock))]
    no_khata = [r for r in kirana if r[0] != "udhaar"]
    assert "Who owes?" not in [q["label"] for q in quick_questions(_Ctx("kirana", no_khata))]
    # Each category gets its own questions.
    dairy = [("milk", "collection", None), ("farmer_payments", "ledger", None)]
    assert [q["query"] for q in quick_questions(_Ctx("dairy", dairy))] == [
        "aaj kitna doodh aaya", "kisko dena hai", "is mahine kitna doodh"]
    # A custom business keeps the questions stored at onboarding.
    stored = [{"label": {"en": "Today's account"}, "query": "aaj ka hisaab"},
              {"label": {"en": "Who owes?"}, "query": "kiska baaki hai"}]
    assert [q["label"] for q in quick_questions(_Ctx("custom", [("income", "money", None)], stored))] == [
        "Today's account"]
