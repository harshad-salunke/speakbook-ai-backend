"""End-to-end voice turns for the PRD's worked examples, with no AI key (rules engine only)."""

import pytest

pytestmark = pytest.mark.asyncio

WHATSAPP = {"surface": "bubble", "app": "com.whatsapp", "box_focused": True, "chat_title": "Ramesh Patil"}


async def onboard(client, auth, **kw):
    body = {"owner_name": "Ramesh", "languages": ["hi", "mr"], "city": "Pune", "state": "Maharashtra", **kw}
    r = await client.post("/v1/onboard", json=body, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()["business"]


async def say(client, auth, text, session, context=None, **extra):
    r = await client.post("/v1/turn", json={"transcript": text, "session_id": session["id"],
                                            "context": context or {"surface": "app"}, **extra}, headers=auth)
    assert r.status_code == 200, r.text
    out = r.json()
    session["id"] = out["session_id"]
    return out


async def test_health(client):
    r = await client.get("/v1/health")
    assert r.json()["ai"] == "AI key not set"


async def test_onboarding_by_voice_builds_kirana(client, auth):
    r = await client.post("/v1/onboard/parse", json={"field": "business",
                                                      "text": "Main kirana dukaan chalata hoon, Sai General Store"},
                          headers=auth)
    assert r.json() == {"business_type": "kirana", "business_name": "Sai General Store"}
    r = await client.post("/v1/onboard/parse", json={"field": "name", "text": "Mera naam Ramesh hai"}, headers=auth)
    assert r.json()["name"] == "Ramesh"
    r = await client.post("/v1/onboard/parse", json={"field": "languages", "text": "Marathi aur Hindi"}, headers=auth)
    assert r.json()["languages"] == ["mr", "hi"]
    biz = await onboard(client, auth, text="Main kirana dukaan chalata hoon, Sai General Store")
    assert biz["persona"] == "kirana" and biz["name"] == "Sai General Store"
    home = (await client.get("/v1/home", headers=auth)).json()
    assert [c["key"] for c in home["cards"]] == ["udhaar", "stock", "sales", "expenses"]
    skills = (await client.get("/v1/skills", headers=auth)).json()
    # Speaky (system, slot 1) + the persona's 5 pins.
    assert len(skills["pinned"]) == 6 and skills["pinned"][0]["key"] == "speaky"


async def test_kirana_log_confirm_and_ask(client, auth):
    await onboard(client, auth, business_type="kirana", business_name="Sai General Store")
    s = {"id": ""}
    # Clear entries are saved straight away (Undo on the card), and said back.
    out = await say(client, auth, "Ramesh 250 udhaar", s)
    assert out["intent"] == "entries_saved" and out["chime"]
    assert out["card"]["lines"][0]["value"] == "+₹250"
    assert out["speak_text"].startswith("सेव")

    out = await say(client, auth, "Ramesh ne 100 diye aur aaj ki bikri 4500", s)
    values = [l["value"] for l in out["card"]["lines"]]
    assert values == ["−₹100", "₹4,500"]

    out = await say(client, auth, "Ramesh ka kitna baaki?", s)
    # The voice says the answer; the sum stays on the card for the eye, not the ear.
    assert out["speak_text"] == "Ramesh का ₹150 बाकी है."
    assert "250 − 100" in str(out["card"])

    # PRD worked example: inside Ramesh's WhatsApp chat, the answer is typed for the customer.
    out = await say(client, auth, "Iska kitna baaki hai", s, context=WHATSAPP)
    assert out["output_mode"] == "type"
    assert out["type_text"] == "Namaste Ramesh ji, aapka ₹150 baaki hai 🙏"
    assert out["speak_text"] == "लिख दिया"

    out = await say(client, auth, "aaj kiska pending hai?", s)
    assert "₹150" in out["speak_text"]


async def test_followups_register_then_person(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "250 likh do", s)
    assert out["speak_text"] == "उधार, बिक्री या खर्चा?"
    out = await say(client, auth, "udhaar", s)
    assert out["intent"] == "ask_person"
    out = await say(client, auth, "Suresh", s)
    assert out["intent"] == "entries_saved"
    out = await say(client, auth, "galat ho gaya", s)
    assert out["intent"] == "undo"


async def test_voice_bill_asks_prices_once(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "Ramesh ka bill: aata 5 kilo, tel 1 litre", s)
    assert out["intent"] == "ask_price"
    out = await say(client, auth, "40", s)
    assert out["intent"] == "ask_price"
    out = await say(client, auth, "205 rupaye", s)
    # Booked on Ramesh's account at once: no "udhaar ya paise mile?" (2026-12-12).
    assert out["speak_text"] == "Ramesh का बिल तैयार: ₹405। ₹405 उधार में लिखा।"
    assert out["intent"] == "bill" and out["document"]["total"] == 405
    assert any(a["id"] == "share" for a in out["actions"])  # no number saved → Share
    r = await client.get(out["document"]["url"].replace("http://localhost:8000", ""))
    assert r.status_code == 200
    # Prices are remembered: the next bill asks nothing.
    out = await say(client, auth, "Suresh ka bill: aata 2 kilo", s)
    assert out["intent"] == "bill" and out["document"]["total"] == 80


async def test_bill_price_answer_in_words_and_with_quantity(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "Ramesh ka bill: aata 5 kilo, tel 1 litre", s)
    assert out["intent"] == "ask_price"
    out = await say(client, auth, "शंभर", s)  # "100" said as a word answers the question
    assert out["intent"] == "ask_price"
    out = await say(client, auth, "1 litre tel 200 rupaye", s)  # the rupee amount, not the 1
    assert out["intent"] == "bill" and out["document"]["total"] == 700


async def test_replanned_bill_keeps_prices_said_earlier(client, auth, monkeypatch):
    """The planner re-plans a bill on a follow-up turn ("tel 100 ka, bill banao") with the
    prices from earlier turns and stock labels in the names: nothing is asked again."""
    from app.services import brain, orchestrator

    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    plans = iter([
        brain.Plan("make_bill", {"person": "Harshad", "items": [
            {"name": "chawal (1 pc)", "qty": 2, "unit": "kg", "price": 50},
            {"name": "tel (2 pc)", "qty": 1, "unit": "pc", "price": 80}], "paid": 0}),
        brain.Plan("make_bill", {"person": "Harshad", "items": [
            {"name": "chawal", "qty": 2, "unit": "kg", "price": 50},
            {"name": "tel", "qty": 1, "unit": "pc", "price": 100}], "paid": 0}),
    ])

    async def fake_plan(c, said, skills):
        return next(plans)

    monkeypatch.setattr(orchestrator.brain, "plan", fake_plan)
    out = await say(client, auth, "Harshad la 2 kilo chawal 50 rupaye kilo ani 1 litre tel 80", s)
    first = out["document"]
    assert out["intent"] == "bill" and first["gross"] == 180
    doc = (await client.get(f"/v1/documents/{first['id']}/info", headers=auth)).json()["document"]
    assert not any("(" in l["name"] for l in doc["lines"])  # stock label stripped
    # A correction: the same bill is updated (chawal keeps its 50 from turn 1), never booked twice.
    out = await say(client, auth, "tel 100 rupaye cha ahe", s)
    assert out["document"]["id"] == first["id"] and out["document"]["gross"] == 200, out["speak_text"]


async def test_contractor_labour_bill(client, auth):
    await onboard(client, auth, business_type="contractor", business_name="Patil Constructions")
    s = {"id": ""}
    out = await say(client, auth, "Aaj 12 mazdoor aaye, cement 40 bori", s)
    assert out["intent"] == "entries_saved"
    for text in ("Ramesh aaya", "Ramesh aaya", "Ramesh aadha din"):
        await say(client, auth, text, s)
    out = await say(client, auth, "Is month ka bill banao", s)
    assert out["intent"] == "ask_person" and "सबका" in out["followup"]["options"]
    out = await say(client, auth, "Ramesh", s)
    assert out["speak_text"] == "घंटे का रेट या दिन का?"
    out = await say(client, auth, "Din ka 700", s)
    assert out["speak_text"] == "2 × ₹700 + 1 आधे दिन × ₹350 = ₹1,750. PDF बनाऊँ?"
    out = await say(client, auth, "haan", s)
    assert out["intent"] == "labour_bill" and out["document"]["total"] == 1750
    out = await say(client, auth, "Is hafte kitne mazdoor aaye?", s)
    assert "14.5" in out["speak_text"]


async def test_tailor_measurements_and_range(client, auth):
    await onboard(client, auth, business_type="tailor", languages=["mr", "hi"])
    s = {"id": ""}
    out = await say(client, auth, "Meena, chhati 34, kamar 28, baah saade 14", s)
    assert "14.5" in out["card"]["lines"][0]["value"]
    assert out["intent"] == "entries_saved"
    out = await say(client, auth, "Meena chhati 340", s)
    assert out["intent"] == "invalid_value"
    out = await say(client, auth, "Meena ka bill: 2 blouse 500, advance 300", s)
    assert out["document"]["total"] == 700


async def test_dairy_asks_which_farmer(client, auth):
    await onboard(client, auth, business_type="dairy")
    s = {"id": ""}
    await say(client, auth, "Shankar subah 6 litre, fat 4.2", s)
    out = await say(client, auth, "6 litre doodh", s)
    assert out["intent"] == "ask_person" and out["speak_text"].startswith("किस किसान का?")
    out = await say(client, auth, "Shankar", s)
    assert out["intent"] == "entries_saved"
    out = await say(client, auth, "Shankar ka December ka statement", s)
    assert out["intent"] == "statement"


async def test_household_absence(client, auth):
    await onboard(client, auth, business_type="household")
    s = {"id": ""}
    out = await say(client, auth, "Bai aaj nahi aayi", s)
    assert out["intent"] == "entries_saved"
    out = await say(client, auth, "Bai kitne din nahi aayi?", s)
    assert out["speak_text"] == "इस महीने 1 दिन."
    out = await say(client, auth, "doodh 900 litre", s)
    assert out["intent"] == "invalid_value"


async def test_pin_limit_and_ai_off(client, auth):
    await onboard(client, auth, business_type="kirana")
    skills = (await client.get("/v1/skills", headers=auth)).json()
    ids = list(dict.fromkeys(x["id"] for x in skills["pinned"] + skills["library"] if not x["system"]))[:6]
    r = await client.put("/v1/skills/pins", json={"skill_ids": ids}, headers=auth)
    assert r.status_code == 409 and r.json()["detail"] == "5 skills tak pin ho sakti hain"
    s = {"id": ""}
    out = await say(client, auth, "Isko samjhao", s, context={**WHATSAPP, "selected_text": "Can you supply tiles?"})
    assert out["speak_text"] == "AI key not set"
    # Payment reminder skill types into the open chat with the computed balance.
    await say(client, auth, "Ramesh 1500 udhaar", s)
    remind = next(x for x in skills["pinned"] if x["key"] == "pay_reminder")
    r = await client.post(f"/v1/skills/{remind['id']}/run", json={"context": WHATSAPP}, headers=auth)
    assert r.json()["type_text"].startswith("Namaste Ramesh ji, aapka ₹1,500 baaki hai")


async def test_export_and_delete(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.get("/v1/export.xlsx", headers=auth)
    assert r.status_code == 200 and r.content[:2] == b"PK"
    r = await client.delete("/v1/business", headers=auth)
    assert r.json()["deleted"] is True
    assert (await client.get("/v1/business", headers=auth)).status_code == 404
