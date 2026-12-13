"""Finale acceptance flows (build prompt section 16), with no AI key: the rules path end to end.
Gemini vision is replaced by the fixture JSON a real read would return."""

import json
from pathlib import Path

import pytest

from tests.test_flows import WHATSAPP, onboard, say

pytestmark = pytest.mark.asyncio
FIX = Path(__file__).parent / "fixtures"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def fixture(name: str) -> dict:
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def vision(monkeypatch):
    """Make the vision read return a chosen fixture (as Gemini would)."""
    state = {"name": "kirana_bill_1"}

    async def fake(system, prompt, image, mime="image/jpeg"):
        return fixture(state["name"])

    from app.services import gemini
    monkeypatch.setattr(gemini, "vision_json", fake)
    return state


async def stock(client, auth, site_id=""):
    r = await client.get("/v1/stock", params={"site_id": site_id} if site_id else None, headers=auth)
    assert r.status_code == 200, r.text
    return {i["key"]: i for i in r.json()["items"]}


async def balance(client, auth, name):
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    p = next(p for p in people if p["name"].lower().startswith(name.lower()))
    return p["balance"], p["id"]


# ── scope ─────────────────────────────────────────────────────────────────────────────────
async def test_every_business_type_is_selectable_focus_first(client, auth):
    types = (await client.get("/v1/business-types")).json()["types"]
    assert all(t["active"] for t in types)
    assert [t["key"] for t in types if t["focus"]] == ["kirana", "tailor", "contractor", "dairy"]
    assert types[0]["key"] == "kirana" and types[-1]["key"] == "custom"
    # Others still work, with capabilities from their own registers.
    await onboard(client, auth, business_type="medical")
    cap = (await client.get("/v1/capabilities", headers=auth)).json()
    assert cap["capabilities"]["stock"] and cap["business_tab"]["key"] == "stock" and not cap["focus"]
    await onboard(client, auth, business_type="salon")
    cap = (await client.get("/v1/capabilities", headers=auth)).json()
    assert not cap["capabilities"]["stock"] and cap["capabilities"]["customer_credit"]
    r = await client.post("/v1/onboard/parse", json={"field": "business", "text": "main salon chalati hoon"}, headers=auth)
    assert r.json()["business_type"] == "salon"


async def test_capabilities_drive_the_business_tab(client, auth):
    for persona, tab, flag in (("kirana", "stock", "sale_deducts_stock"), ("tailor", "orders", "orders_with_measurements"),
                               ("contractor", "sites", "sites"), ("dairy", "milk", "milk_collection")):
        await onboard(client, auth, business_type=persona)
        cap = (await client.get("/v1/capabilities", headers=auth)).json()
        assert cap["business_tab"]["key"] == tab and cap["capabilities"][flag] is True
    cap = (await client.get("/v1/capabilities", headers=auth)).json()
    assert cap["capabilities"]["sites"] is False  # dairy (latest) has no sites


# ── Kirana ────────────────────────────────────────────────────────────────────────────────
async def test_kirana_purchase_bill_photo_updates_stock_and_dena(client, auth, vision):
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/scan", files={"file": ("bill.png", PNG, "image/png")}, headers=auth)
    assert r.status_code == 200, r.text
    rev = r.json()["review"]
    assert len(rev["lines"]) == 8 and rev["uncertain_count"] >= 2  # low confidence line + misprinted amount
    assert any("amount" in l["uncertain"] for l in rev["lines"])
    tel = next(l for l in rev["lines"] if l["item"].startswith("Fortune"))
    assert tel["match"] == "tel" and tel["unit"] == "L"  # catalog alias "fortune tel"
    body = {"scan_id": r.json()["scan_id"], "supplier": rev["supplier"]["name"], "bill_no": rev["bill_no"],
            "bill_date": rev["bill_date"], "bill_total": rev["bill_total"],
            "lines": [{"item": l["match"] or l["item"], "qty": l["qty"], "unit": l["unit"], "rate": l["rate"]}
                      for l in rev["lines"]]}
    r = await client.post("/v1/purchases", json=body, headers=auth)
    assert r.status_code == 200, r.text
    total = r.json()["total"]
    assert total == rev["total"] and "स्टॉक अपडेट" in r.json()["speak_text"]
    items = await stock(client, auth)
    assert items["tel"]["qty"] == 12 and items["tel"]["buy_price"] == 145 and items["cheeni"]["qty"] == 25
    bal, _ = await balance(client, auth, "Sharma")
    assert bal == -total  # dena: we owe Sharma Traders
    pay = (await client.get("/v1/finance/payables", headers=auth)).json()
    assert pay["total"] == total and pay["people"][0]["role"] == "supplier"
    # The same bill again is refused.
    r = await client.post("/v1/scan", files={"file": ("bill.png", PNG, "image/png")}, headers=auth)
    assert r.json()["review"]["duplicate"] is not None
    r = await client.post("/v1/purchases", json=body, headers=auth)
    assert r.status_code == 422 and "pehle se" in r.json()["detail"]
    # Undo the purchase: stock and dena go back.
    pid = (await client.get("/v1/purchases", headers=auth)).json()["purchases"][0]["id"]
    assert (await client.post(f"/v1/purchases/{pid}/undo", headers=auth)).json()["undone"] == 9  # 8 stock lines + the dena
    items = await stock(client, auth)
    assert items["tel"]["qty"] == 0
    assert (await client.get("/v1/finance/payables", headers=auth)).json()["total"] == 0


async def test_scan_without_ai_asks_to_fill_by_hand(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.post("/v1/scan", files={"file": ("bill.png", PNG, "image/png")}, headers=auth)
    assert r.status_code == 200 and r.json()["extraction"]["needs_ai"] is True
    r = await client.post("/v1/scan", files={"file": ("a.txt", b"hello", "text/plain")}, headers=auth)
    assert r.status_code == 422


async def test_kirana_voice_bill_preview_edit_share_reduces_stock(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "aata 50 kilo aaya 40 rupaye kilo", s)
    await say(client, auth, "tel 20 litre aaya 180 rupaye", s)
    out = await say(client, auth, "Ramesh ka bill: aata 5 kilo, tel 1 litre", s)
    assert "380" in out["speak_text"]  # booked on Ramesh's account at once, nothing asked
    doc = out["document"]
    assert out["intent"] == "bill" and doc["total"] == 380
    ids = [a["id"] for a in out["actions"]]
    assert ids[:2] == ["preview", "print"] and ("share" in ids or "whatsapp" in ids)
    out = await say(client, auth, "tel 2 litre karo", s)
    assert out["intent"] == "document" and out["document"]["gross"] == 5 * 40 + 2 * 180 and out["document"]["version"] == 2
    assert "560" in out["speak_text"]
    items = await stock(client, auth)
    assert items["aata"]["qty"] == 45 and items["tel"]["qty"] == 18  # 5 kg aata and 2 L tel left the stock
    bal, _ = await balance(client, auth, "Ramesh")
    assert bal == 560
    # Share finalises; doing it twice books nothing twice.
    for _ in range(2):
        r = await client.post(f"/v1/documents/{doc['id']}/finalize", json={"how": "share"}, headers=auth)
        assert r.status_code == 200 and r.json()["document"]["status"] == "final"
    assert (await stock(client, auth))["tel"]["qty"] == 18
    r = await client.get(f"/v1/documents/{doc['id']}.pdf", headers=auth)
    assert r.status_code == 200 and len(r.content) > 200


async def test_kirana_bill_agent_checks_existing_data_first(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 250 udhaar", s)
    await say(client, auth, "Ramesh 155 udhaar", s)
    out = await say(client, auth, "Ramesh ka bill banao", s)
    assert out["intent"] == "confirm_activity" and "405" in out["speak_text"]
    assert len(out["followup"]["options"]) == 2  # add more · make the bill (chips on the bubble)
    out = await say(client, auth, "nahi", s)  # "anything else?" → no: the bill from the books
    assert out["intent"] == "document" and out["document"]["gross"] == 405
    bal, _ = await balance(client, auth, "Ramesh")
    assert bal == 405  # made from entries already in the books: nothing booked twice
    r = await client.post(f"/v1/documents/{out['document']['id']}/finalize", json={"how": "share"}, headers=auth)
    assert r.status_code == 200
    assert (await balance(client, auth, "Ramesh"))[0] == 405  # sharing it does not book them again
    out = await say(client, auth, "Ramesh ka bill banao", {"id": ""})
    assert out["intent"] == "ask_items"  # those entries are on a bill now: not offered again
    out = await say(client, auth, "Suresh ka bill banao", s)
    assert out["intent"] == "ask_items" and "Suresh" in out["speak_text"]


async def test_bubble_balance_typed_into_whatsapp(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 500 udhaar", s)
    out = await say(client, auth, "Iska kitna baaki?", s, context={**WHATSAPP, "visible_text": "Ramesh Patil: bhaiya kitna hua?"})
    assert out["output_mode"] == "type" and "500" in out["type_text"]


async def test_upi_payment_suggestion_confirm_and_undo(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh Patil 800 udhaar", s)
    r = await client.post("/v1/payments/inbox", json={"source_app": "com.phonepe.app",
                                                      "text": "₹500 received from Ramesh Patil"}, headers=auth)
    p = r.json()["payment"]
    assert p["status"] == "suggested" and p["matched_name"].startswith("Ramesh")
    notes = (await client.get("/v1/notifications", headers=auth)).json()["notifications"]
    assert notes[0]["kind"] == "payment" and "500" in notes[0]["body"]
    r = await client.post(f"/v1/payments/inbox/{p['id']}/apply", json={}, headers=auth)
    assert r.json()["applied"] and r.json()["balance"] == 300
    out = await say(client, auth, "Ramesh ka payment aaya kya?", s)
    assert out["intent"] == "payment_check" and "500" in out["speak_text"]
    await say(client, auth, "galat ho gaya", s)
    bal, _ = await balance(client, auth, "Ramesh")
    assert bal == 800
    s2 = (await client.get("/v1/finance/summary", params={"period": "today"}, headers=auth)).json()
    assert s2["upi"] == 0


async def test_stock_voice_correction_low_line_and_negative_warning(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "aata 20 kilo aaya 40 rupaye kilo", s)
    out = await say(client, auth, "aata ka stock 25 kilo kar do", s)
    assert "25" in out["speak_text"]
    items = await stock(client, auth)
    assert items["aata"]["qty"] == 25
    out = await say(client, auth, "aata 10 kilo se kam ho toh batana", s)
    assert out["intent"] == "min_stock"
    items = await stock(client, auth)
    assert items["aata"]["low_at"] == 10 and items["aata"]["min_qty_source"] == "owner"
    hist = (await client.get(f"/v1/stock/{items['aata']['id']}/movements", headers=auth)).json()
    assert [m["type"] for m in hist["movements"]][:2] == ["adjust", "in"] and hist["movements"][0]["qty"] == 5
    out = await say(client, auth, "bill: 30 kilo aata", s)
    assert any(l.get("action") == "scan" for l in out["card"].get("lines", [])) or \
        any(a.get("route") == "/scan" for a in out.get("actions", []))
    assert (await stock(client, auth))["aata"]["qty"] == -5  # allowed, with the warning


async def test_galla_and_monthly_report(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "aaj ki bikri 8950", s)
    out = await say(client, auth, "galle mein 8450 hai", s)
    assert out["intent"] == "galla" and "500" in out["speak_text"]
    r = await client.post("/v1/finance/report", json={}, headers=auth)
    f = r.json()["document"]["figures"]
    assert f["sales"] == 8950 and f["profit"] == 8950
    assert (await client.get(r.json()["document"]["pdf_path"], headers=auth)).status_code == 200


# ── Tailor ────────────────────────────────────────────────────────────────────────────────
async def test_tailor_order_then_bill_from_rate_card(client, auth):
    await onboard(client, auth, business_type="tailor")
    s = {"id": ""}
    out = await say(client, auth, "Meena ka blouse, chhati 34, kamar 28, Friday tak, advance 300", s)
    assert out["intent"] == "entries_saved", out
    ins = (await client.get("/v1/home/insights", headers=auth)).json()["insights"]
    assert any(i["type"] == "deliveries_due" for i in ins) or any(i["type"] == "late_orders" for i in ins)
    out = await say(client, auth, "Meena ka bill banao", s)
    assert out["intent"] == "document", out
    d = out["document"]
    assert d["gross"] == 500 and d["advance"] == 300 and d["due"] == 200
    assert any("Delivery" in n or "डिलीवरी" in n for n in d["notes"])
    r = await client.post(f"/v1/documents/{d['id']}/finalize", json={"how": "print"}, headers=auth)
    assert r.json()["document"]["status"] == "final"
    bal, _ = await balance(client, auth, "Meena")
    assert bal == 200
    out = await say(client, auth, "Meena ke blouse mein 1 meter kapda laga", s)
    assert out["intent"] == "entries_saved"
    assert (await stock(client, auth))["kapda"]["qty"] == -1


# ── Contractor ────────────────────────────────────────────────────────────────────────────
async def test_contractor_site_purchase_attendance_and_labour_bill(client, auth, vision):
    await onboard(client, auth, business_type="contractor")
    s = {"id": ""}
    r = await client.post("/v1/sites", json={"name": "Kothrud", "client": "Patil"}, headers=auth)
    site_id = r.json()["id"]
    vision["name"] = "contractor_bill_1"
    r = await client.post("/v1/scan", files={"file": ("bill.png", PNG, "image/png")}, headers=auth)
    rev = r.json()["review"]
    assert rev["ask_site"] and rev["sites"][0]["name"] == "Kothrud"
    body = {"scan_id": r.json()["scan_id"], "supplier": rev["supplier"]["name"], "bill_no": rev["bill_no"],
            "bill_date": rev["bill_date"], "lines": [{"item": l["match"] or l["item"], "qty": l["qty"], "unit": l["unit"],
                                                      "rate": l["rate"]} for l in rev["lines"]]}
    r = await client.post("/v1/purchases", json=body, headers=auth)
    assert r.status_code == 422 and "site" in r.json()["detail"].lower()
    r = await client.post("/v1/purchases", json={**body, "site_id": site_id}, headers=auth)
    assert r.status_code == 200 and r.json()["site"] == "Kothrud"
    assert (await stock(client, auth, site_id))["cement"]["qty"] == 40
    await client.put("/v1/registers/" + next(c["id"] for c in (await client.get("/v1/home", headers=auth)).json()["cards"]
                                            if c["key"] == "labour"), json={"settings": {"wage": 600}}, headers=auth)
    out = await say(client, auth, "Aaj Kothrud pe 12 mazdoor aaye, cement 10 bori laga", s)
    assert out["intent"] == "entries_saved", out
    assert (await stock(client, auth, site_id))["cement"]["qty"] == 30
    page = (await client.get(f"/v1/sites/{site_id}", headers=auth)).json()
    assert page["labour_days"] == 12
    out = await say(client, auth, "Is hafte ka labour bill", s)
    assert out["intent"] == "document" and out["document"]["kind"] == "labour_bill"
    assert out["document"]["due"] == 12 * 600


async def test_contractor_quotation_to_bill(client, auth):
    await onboard(client, auth, business_type="contractor")
    s = {"id": ""}
    out = await say(client, auth, "Patil ji ka quotation banao", s)
    assert out["intent"] == "ask_items"
    out = await say(client, auth, "plaster 100 sqft 45 rupaye", s)
    if out["intent"] == "ask_price":
        out = await say(client, auth, "45", s)
    assert out["intent"] == "document" and out["document"]["status"] == "quotation", out
    q = out["document"]
    out = await say(client, auth, "is quotation ka bill bana do", s)
    assert out["intent"] == "document" and out["document"]["kind"] == "client_bill"
    assert out["document"]["gross"] == q["gross"] and out["document"]["parent_id"] == q["id"]


# ── Dairy ─────────────────────────────────────────────────────────────────────────────────
async def test_dairy_rate_chart_and_statement(client, auth):
    await onboard(client, auth, business_type="dairy")
    s = {"id": ""}
    out = await say(client, auth, "Shankar subah 6 litre, fat 4.2", s)
    assert out["intent"] == "entries_saved"
    assert "240" in out["card"]["lines"][0]["value"]  # 6 L × ₹40 (fat 4.0–4.49 row of the chart)
    out = await say(client, auth, "Shankar ka December ka statement", s)
    assert out["intent"] == "statement"


# ── Common ────────────────────────────────────────────────────────────────────────────────
async def test_home_insights_numbers(client, auth):
    await onboard(client, auth, business_type="kirana")
    ins = (await client.get("/v1/home/insights", headers=auth)).json()["insights"]
    assert ins and all(i["type"] == "start" for i in ins)  # a new user: example phrases only
    s = {"id": ""}
    await say(client, auth, "Kamla 3000 udhaar", s)
    await say(client, auth, "Ramesh 1200 udhaar", s)
    ins = (await client.get("/v1/home/insights", headers=auth)).json()["insights"]
    collect = next(i for i in ins if i["type"] == "collect")
    assert collect["facts"]["total"] == 4200 and collect["facts"]["count"] == 2
    assert "4,200" in collect["text"] and collect["action"]["type"] == "remind"
    assert 1 <= len(ins) <= 5


async def test_schemes_verified_explained_and_daily_job(client, auth):
    await onboard(client, auth, business_type="tailor")
    data = (await client.get("/v1/schemes", headers=auth)).json()
    ids = [x["id"] for x in data["schemes"]]
    assert "pm-vishwakarma" in ids and "pmmy" not in ids  # unverified records are never shown
    assert all(x["source_url"].startswith("https://") and x["last_verified_at"] for x in data["schemes"])
    r = (await client.post("/v1/schemes/pm-vishwakarma/explain", headers=auth)).json()
    assert r["grounded"] and "15,000" in r["text"] and r["source_url"] == "https://pmvishwakarma.gov.in/"
    e = (await client.post("/v1/schemes/eligibility", json={"age": 35, "artisan": True}, headers=auth)).json()
    pmv = next(x for x in e["results"] if x["scheme"]["id"] == "pm-vishwakarma")
    assert pmv["verdict"] == "likely" and e["final_word"]
    s = {"id": ""}
    out = await say(client, auth, "Mere liye kaunsi yojana hai?", s)
    assert out["intent"] == "schemes"
    out = await say(client, auth, "Mudra loan kya hai?", s)
    assert out["intent"] == "scheme" and "mudra.org.in" in out["card"]["title"]  # unverified: official link only
    r = await client.post("/v1/jobs/schemes-daily", json={"test_items": [
        {"title": "New support for tailor artisans under PM Vishwakarma", "link": "https://pib.gov.in/x", "text": "artisan"}]})
    assert r.json()["added"] == 1 and r.json()["notified"] >= 1
    notes = (await client.get("/v1/notifications", headers=auth)).json()["notifications"]
    assert any(n["kind"] == "scheme" for n in notes)


async def test_scheduled_reminder_becomes_whatsapp_ready_notification(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 700 udhaar", s)
    out = await say(client, auth, "Har Monday Ramesh ko yaad dilao", s)
    assert out["intent"] == "reminder"
    rem = (await client.get("/v1/reminders", headers=auth)).json()["reminders"]
    assert rem[0]["schedule"] == "weekly:0@10:00"
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import update

    from app.db import session_scope
    from app.models import Reminder
    async with session_scope() as db:
        await db.execute(update(Reminder).values(next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
        await db.commit()
    notes = (await client.get("/v1/notifications", headers=auth)).json()["notifications"]
    rn = next(n for n in notes if n["kind"] == "reminder")
    assert "700" in rn["data"]["message"]


async def test_document_list_and_cancel_reverses_booking(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "cheeni 10 kilo aayi 42 rupaye kilo", s)
    r = await client.post("/v1/documents/draft", json={"person": "Ramesh", "items": [{"name": "cheeni", "qty": 2}],
                                                         "payment": "credit"}, headers=auth)
    d = r.json()["document"]
    assert d["status"] == "draft" and d["gross"] == 84 and not d["booked"]
    assert (await stock(client, auth))["cheeni"]["qty"] == 10  # a draft books nothing
    await client.post(f"/v1/documents/{d['id']}/finalize", json={"how": "print"}, headers=auth)
    assert (await stock(client, auth))["cheeni"]["qty"] == 8
    r = await client.patch(f"/v1/documents/{d['id']}", json={"text": "cheeni 3 kilo karo"}, headers=auth)
    assert r.json()["document"]["gross"] == 126 and r.json()["document"]["version"] == 2
    assert (await stock(client, auth))["cheeni"]["qty"] == 7
    await client.post(f"/v1/documents/{d['id']}/cancel", headers=auth)
    assert (await stock(client, auth))["cheeni"]["qty"] == 10
    bal, _ = await balance(client, auth, "Ramesh")
    assert bal == 0
    docs = (await client.get("/v1/documents", headers=auth)).json()["documents"]
    assert docs[0]["status"] == "cancelled"


async def test_today_range_after_ist_midnight(client, auth):
    """Just after IST midnight (18:30–24:00 UTC): an entry made then is "today" in India.
    Regression: day bounds and saved timestamps were in different zones."""
    from datetime import datetime, timedelta

    from app.db import session_scope
    from app.models import Business, Entry, Register
    from app.services import calc, store
    from sqlalchemy import select

    await onboard(client, auth, business_type="kirana")
    async with session_scope() as db:
        biz = (await db.execute(select(Business).order_by(Business.created_at.desc()))).scalars().first()
        reg = (await db.execute(select(Register).where(Register.business_id == biz.id,
                                                       Register.key == "sales"))).scalar_one()
        ist_day = datetime(2026, 12, 9, tzinfo=calc.IST)
        at = ist_day + timedelta(minutes=30)  # 00:30 IST = 19:00 UTC the day before
        db.add(Entry(business_id=biz.id, register_id=reg.id, amount=8950, values_json={}, occurred_at=at))
        await db.commit()
        rows = await store.entries(db, biz.id, start=ist_day, end=ist_day + timedelta(days=1))
        assert [e.amount for e in rows] == [8950]


# ── stock notebook: one row per item (2026-12-13) ─────────────────────────────────────────
async def test_stock_notebook_shows_one_row_per_item_and_keeps_full_names(client, auth):
    s = await onboard(client, auth, business_type="kirana")
    out = await say(client, auth, "add a Parle-G biscuit quantity of 100", s)
    assert out["entries"][0]["values"]["item"] == "Parle G biscuit"  # not the bare "biscuit"
    await say(client, auth, "Parle-G biscuit 2 bech diya", s)
    await say(client, auth, "Parle-G biscuit 10 packet aaya", s)
    await say(client, auth, "Parle G 5 packet aaya", s)  # the short name finds the same item
    out = await say(client, auth, "crude oil 1 litre aaya", s)
    assert out["entries"][0]["values"]["item"] == "crude oil"  # not "oil" (= tel)
    await say(client, auth, "crude oil ka rate 100 rupaye", s)
    items = await stock(client, auth)
    assert items["parle g biscuit"]["qty"] == 113 and items["crude oil"]["qty"] == 1
    assert "tel" not in items and "biscuit" not in items
    sheets = (await client.get("/v1/sheets", headers=auth)).json()["sheets"]
    sid = next(x["id"] for x in sheets if x["key"] == "stock")
    rows = (await client.get(f"/v1/sheets/{sid}", headers=auth)).json()["rows"]
    by_item = {r["values"]["item"]: r["values"] for r in rows}
    assert len(rows) == 2 and set(by_item) == {"Parle G biscuit", "crude oil"}
    assert by_item["Parle G biscuit"]["qty"] == 113 and by_item["crude oil"]["rate"] == 100
    assert all(not r["editable"] for r in rows)


async def test_imported_price_only_list_shows_in_stock_notebook(client, auth):
    """An uploaded handwritten list ("Badam ₹500", no quantity) saved into Materials: the card
    counted the items but the notebook opened empty (no movement, no rate -> ledger skipped them)."""
    from app.db import session_scope
    from app.models import Business, Import
    from sqlalchemy import select

    s = await onboard(client, auth, business_type="tailor")
    async with session_scope() as db:
        biz = (await db.execute(select(Business).order_by(Business.created_at.desc()))).scalars().first()
        imp = Import(business_id=biz.id, rows_json=[], status="review")
        db.add(imp)
        await db.commit()
        imp_id = imp.id
    rows = [{"name": "Badam", "amount": 500, "register_key": "materials", "values": {"item": "Badam", "unit": "gm"}},
            {"name": "Sugar", "amount": 30, "register_key": "materials", "values": {"item": "Sugar", "unit": "kg", "qty": 0}}]
    r = await client.post(f"/v1/import/{imp_id}/confirm", json={"rows": rows}, headers=auth)
    assert r.status_code == 200 and r.json()["imported"] == 2
    sheets = (await client.get("/v1/sheets", headers=auth)).json()["sheets"]
    sheet = next(x for x in sheets if x["key"] == "materials")
    assert sheet["count"] == 2
    got = (await client.get(f"/v1/sheets/{sheet['id']}", headers=auth)).json()["rows"]
    by_item = {x["values"]["item"]: x["values"] for x in got}
    assert set(by_item) == {"Badam", "Sugar"}
    assert by_item["Badam"]["qty"] == 0 and by_item["Badam"]["rate"] == 500 and by_item["Sugar"]["unit"] == "kg"
    # A later quantity for the same item turns it into its normal ledger row, never two rows.
    await say(client, auth, "badam 200 gm aaya", s)
    got = (await client.get(f"/v1/sheets/{sheet['id']}", headers=auth)).json()["rows"]
    assert [x["values"]["item"] for x in got].count("Badam") == 1


def test_partial_item_match_finds_the_one_item_a_short_name_means():
    from app.services import ledger
    items = [("pg", ["parle g biscuit"]), ("gd", ["good day biscuit"]), ("tel", ["tel", "oil"]),
             ("crude", ["crude oil"])]
    assert ledger.partial_match(items, "Parle G") == "pg"
    assert ledger.partial_match(items, "parleg") == "pg"
    assert ledger.partial_match(items, "good day") == "gd"
    assert ledger.partial_match(items, "biscuit") is None  # two biscuits: never a guess
    assert ledger.partial_match(items, "crude") == "crude"
    assert ledger.partial_match(items, "sunflower oil") is None  # never "oil" -> tel
    assert ledger.partial_match(items, "g") is None
