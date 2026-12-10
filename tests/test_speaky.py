"""Speaky acceptance tests (docs/SpeakBook_Speaky_Prompt.md section 8) with recorded text input.

Example 1 runs on the no-AI rules path end to end. Examples 2, 3 and 5 replace the Gemini call
with the structured output a real read would return (as the scan tests do for vision)."""

import re

import pytest

from tests.test_flows import onboard

pytestmark = pytest.mark.asyncio

# name, stock, unit, sell price, aliases, category
SHOP = [
    ("cheeni", 32, "kg", 45, ["sugar", "sakhar", "sakkare", "साखर"], "grocery"),
    ("tel", 8, "L", 150, ["oil", "fortune tel", "fortune enne", "enne"], "grocery"),
    ("jeera", 5, "kg", 240, ["jira", "cumin", "jeerige"], "grocery"),
    ("Ponni chawal", 0, "kg", 70, ["ponni", "ponni tandul", "ponni akki", "ponni rice"], "grocery"),
    ("Sona Masoori", 14, "kg", 62, ["sona masoori rice", "masoori"], "grocery"),
    ("maggi", 0, "pkt", 14, ["maggi noodles"], "snacks"),
]


async def seed(biz_id: str, shop=SHOP):
    from app.db import session_scope
    from app.models import Business
    from app.services import ledger, turnctx

    async with session_scope() as db:
        biz = await db.get(Business, biz_id)
        c = await turnctx.load(db, biz, "test", None, turnctx.scratch_session(), source="app")
        for name, qty, unit, price, aliases, cat in shop:
            it = await ledger.resolve_item(c, name, unit)
            it.aliases = list(dict.fromkeys([*(it.aliases or []), *aliases]))
            it.sell_price = float(price)
            it.category = cat
            it.unit = unit
            await db.flush()
            await ledger.adjust(c, name, set_to=float(qty), unit=unit, reason="opening stock")
        await db.commit()


async def stock_of(client, auth) -> dict:
    r = await client.get("/v1/stock", headers=auth)
    return {i["name"]: i["qty"] for i in r.json()["items"]}


async def start(client, auth, **kw) -> dict:
    r = await client.post("/v1/speaky/session", json={"mode": "bubble", **kw}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


async def say(client, auth, sid, text, speaker="customer", lang="mr") -> dict:
    r = await client.post("/v1/speaky/turn", json={"session_id": sid, "speaker": speaker, "text": text,
                                                   "detected_language": lang}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


async def chip(client, auth, sid, chip_id) -> dict:
    r = await client.post("/v1/speaky/owner-answer", json={"session_id": sid, "chip": chip_id}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def nums(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")}


def assert_numbers_from_data(out: dict):
    """Acceptance 5: every figure spoken / shown equals a catalog or calc value."""
    if not out.get("ai"):
        return
    b = out["basket"]
    allowed = {b["total"], b["gross"], b["discount"]}
    for l in b["lines"]:
        allowed |= {l["amount"], l["rate"], l["qty"], l["qty"] * 1000}
    allowed |= {45, 150, 240, 70, 62, 14, 152, 0.5, 500, 250, 1, 2}
    assert nums(out["ai"]["customer_text"]) <= allowed, out["ai"]["customer_text"]


# ── Example 1: Kirana, owner Kannada, customer Marathi (rules path, no AI key) ────────────
async def test_example_1_full_sale_with_owner_questions(client, auth):
    biz = await onboard(client, auth, business_type="kirana", languages=["kn"], state="Karnataka",
                        upi_id="shop@upi")
    await seed(biz["id"])
    s = await start(client, auth)
    sid = s["session"]["id"]
    assert s["ears"]["ready"] is False and s["ears"]["error"] == "ai_off"  # AI key off in tests
    assert s["session"]["owner_lang"] == "kn" and "kn" in s["languages"] and len(s["languages"]) <= 5
    assert any(p["key"] == "hold" and p["lang"] == "kn" for p in s["phrases"])
    assert "sakhar" in s["dictionary_context"]

    # 1. sugar + half litre oil: answered alone, real prices
    out = await say(client, auth, sid, "Ek kilo sakhar ani ardha litre tel dya.")
    assert out["customer_lang"] == "mr" and out["state"] == "CUSTOMER_LISTENING" and out["next_mic"] == "customer"
    assert out["basket"]["total"] == 120 and out["basket"]["count"] == 2
    assert "45" in out["ai"]["customer_text"] and "75" in out["ai"]["customer_text"]
    assert out["owner_question"] is None
    assert any(sp.get("phrase_key") == "anything_else" and sp["lang"] == "mr" for sp in out["speak"])
    assert any("✓" in t["text"] for t in out["thinking"])
    assert_numbers_from_data(out)

    # 2. local unit: pav kilo = 250 g
    out = await say(client, auth, sid, "Pav kilo jeera pan.")
    assert out["basket"]["total"] == 180 and "60" in out["ai"]["customer_text"]
    jeera = next(l for l in out["basket"]["lines"] if l["name"] == "jeera")
    assert jeera["qty"] == 0.25

    # 3. Ponni: stock 0 → must ask the owner, with a ready substitute
    out = await say(client, auth, sid, "Ponni tandul aahe ka? 2 kilo.")
    q = out["owner_question"]
    assert out["state"] == "ASKING_OWNER" and out["next_mic"] == "owner" and q["type"] == "stock"
    assert any(sp.get("phrase_key") == "hold" and sp["to"] == "customer" for sp in out["speak"])
    assert any(sp["to"] == "owner" and sp["lang"] == "kn" for sp in out["speak"])
    sub = next(cp for cp in q["chips"] if cp["id"].startswith("sub:"))
    assert "Sona Masoori" in sub["label"] and "62" in sub["label"]
    assert out["basket"]["total"] == 180  # nothing added without the owner

    # 4-5. owner taps the substitute → offered to the customer in Marathi
    out = await chip(client, auth, sid, sub["id"])
    assert "Sona Masoori" in out["ai"]["customer_text"] and "62" in out["ai"]["customer_text"]
    assert out["next_mic"] == "customer"

    # 6. customer accepts
    out = await say(client, auth, sid, "Ho, de.")
    assert out["basket"]["total"] == 304
    sona = next(l for l in out["basket"]["lines"] if l["name"] == "Sona Masoori")
    assert sona["amount"] == 124 and sona["status"] == "substituted" and sona["sub_for"] == "Ponni chawal"

    # 7. UPI answered alone; udhaar needs the owner
    out = await say(client, auth, sid, "UPI chalel ka? Ani baaki pudhchya athavdyat deu ka?")
    assert out["owner_question"]["type"] == "credit" and out["state"] == "ASKING_OWNER"
    assert "UPI" in out["ai"]["customer_text"]
    assert [c["id"] for c in out["owner_question"]["chips"]] == ["yes", "no", "half"]

    # 8. owner answers by voice in Kannada: half today, half next week
    out = await say(client, auth, sid, "Ardha ivattu, ardha mundina vara.", speaker="owner", lang="kn")
    assert "152" in out["ai"]["customer_text"]
    assert out["next_mic"] == "customer"

    # 9-10. done → handover to the owner, in Kannada
    out = await say(client, auth, sid, "Ho, bas itkach.")
    assert out["state"] == "HANDOVER" and out["next_mic"] == "owner"
    h = out["handover"]
    assert h["total"] == 304 and h["payment"] == "split" and h["split"]["now"] == 152 and h["split"]["later"] == 152
    assert len(h["lines"]) == 4 and any(l["note"] for l in h["lines"])
    assert any(sp["to"] == "owner" and sp["lang"] == "kn" and "304" in sp["text"] for sp in out["speak"])

    # 11. owner approves → exactly one bill, stock out, udhaar 152, language saved
    before = await stock_of(client, auth)
    r = await client.post(f"/v1/speaky/{sid}/approve", json={}, headers=auth)
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["payment"] == "split" and done["document"]["due"] == 152 and done["document"]["gross"] == 304
    after = await stock_of(client, auth)
    assert after["cheeni"] == before["cheeni"] - 1 and after["Sona Masoori"] == before["Sona Masoori"] - 2
    assert after["tel"] == before["tel"] - 0.5 and after["jeera"] == before["jeera"] - 0.25
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    p = next(p for p in people if p["name"].startswith("Grahak"))
    assert p["balance"] == 152
    person = (await client.get(f"/v1/people/{p['id']}", headers=auth)).json()
    assert (person.get("person") or person).get("preferred_language") == "mr"
    again = await client.post(f"/v1/speaky/{sid}/approve", json={}, headers=auth)
    assert again.json().get("already") is True  # never two bills
    r = await client.get(f"/v1/speaky/{sid}/bill/customer", headers=auth)
    assert r.status_code == 200
    r = await client.post("/v1/speaky/turn", json={"session_id": sid, "speaker": "customer", "text": "aur"},
                          headers=auth)
    assert r.status_code == 422


# ── Example 2: stock record 0 but the owner has it ────────────────────────────────────────
@pytest.fixture
def brain(monkeypatch):
    """Turn the AI path on and make Gemini return a scripted structured output per turn."""
    from app.core.config import get_settings
    from app.services import gemini

    s = get_settings()
    monkeypatch.setattr(s, "gemini_api_key", "test-key")
    script: list[dict] = []

    async def fake(system, prompt, max_tokens=2048, model=None):
        if "NEVER output a price" not in system:
            return {}  # not the brain (e.g. a phrase-pack translation)
        return script.pop(0) if script else {}

    monkeypatch.setattr(gemini, "json_call", fake)
    return script


async def test_example_2_owner_confirms_stock_corrects_record(client, auth, brain):
    biz = await onboard(client, auth, business_type="kirana", languages=["hi"], state="Tamil Nadu")
    await seed(biz["id"])
    s = await start(client, auth)
    sid = s["session"]["id"]
    brain.append({"items": [{"phrase": "Maggi", "catalog_hint": "maggi", "qty": 2, "unit": "pkt"}],
                  "intents": ["request_items"], "meaning_owner_lang": "दो पैकेट मैगी"})
    out = await say(client, auth, sid, "Rendu packet Maggi.", lang="ta")
    assert out["customer_lang"] == "ta" and out["owner_question"]["type"] == "stock"
    assert out["turn"]["meaning"] == "दो पैकेट मैगी"
    assert "मैगी" in out["owner_question"]["text"] or "maggi" in out["owner_question"]["text"].lower()
    out = await chip(client, auth, sid, "yes")
    assert out["basket"]["total"] == 28 and "28" in out["ai"]["customer_text"]
    assert out["system"] and "maggi" in out["system"][0].lower()
    assert any(sp.get("phrase_key") == "anything_else" and sp["lang"] == "ta" for sp in out["speak"])
    items = (await client.get("/v1/stock", headers=auth)).json()["items"]
    maggi = next(i for i in items if i["name"] == "maggi")
    moves = (await client.get(f"/v1/stock/{maggi['id']}/movements", headers=auth)).json()["movements"]
    assert moves[0]["type"] == "adjust" and "owner confirmed" in moves[0]["note"]


# ── Example 3: not in the catalog, no price ───────────────────────────────────────────────
async def test_example_3_unknown_item_created_with_owner_price(client, auth, brain):
    biz = await onboard(client, auth, business_type="kirana", languages=["hi"])
    await seed(biz["id"], SHOP + [("sabun", 20, "pc", 30, ["soap"], "home care")])
    sid = (await start(client, auth))["session"]["id"]
    brain.append({"items": [{"phrase": "Dettol soap", "catalog_hint": "Dettol soap", "qty": 1, "unit": "pc"}],
                  "intents": ["request_items"]})
    out = await say(client, auth, sid, "Oka Dettol soap ivvandi.", lang="te")
    assert out["owner_question"]["type"] == "unknown"  # "Dettol soap" is not the plain soap
    brain.append({"answer": "yes"})
    out = await say(client, auth, sid, "Hai, 45 rupaye.", speaker="owner", lang="hi")
    assert out["basket"]["total"] == 45 and "45" in out["ai"]["customer_text"]
    assert out["system"] and "45" in out["system"][0]
    stock = (await client.get("/v1/stock", headers=auth)).json()["items"]
    assert any(i["name"].lower() == "dettol soap" and i["price"] == 45 for i in stock)


async def test_model_numbers_never_reach_the_customer(client, auth, brain):
    """A quantity nobody said is not used, and a free reply with digits is dropped."""
    biz = await onboard(client, auth, business_type="kirana", languages=["hi"])
    await seed(biz["id"])
    sid = (await start(client, auth))["session"]["id"]
    brain.append({"items": [{"phrase": "sakhar", "catalog_hint": "cheeni", "qty": 7, "unit": "kg"}],
                  "reply_template_customer_lang": "Sakhar 99 rupaye", "intents": ["request_items"]})
    out = await say(client, auth, sid, "2 kilo sakhar dya")
    assert out["basket"]["total"] == 90 and "99" not in out["ai"]["customer_text"]


# ── Example 4: local units ────────────────────────────────────────────────────────────────
async def test_example_4_local_units(client, auth):
    biz = await onboard(client, auth, business_type="kirana", languages=["hi"])
    await seed(biz["id"], SHOP + [("dal", 40, "kg", 120, ["chana dal"], "grocery")])
    sid = (await start(client, auth))["session"]["id"]
    out = await say(client, auth, sid, "Pav kilo jeera aur ek ser chana dal.", lang="hi")
    lines = {l["name"]: l for l in out["basket"]["lines"]}
    assert lines["jeera"]["qty"] == 0.25 and lines["dal"]["qty"] == 1
    assert out["basket"]["total"] == 60 + 120


# ── Example 5: tailor rate card + a date promise only the owner can make ─────────────────
async def test_example_5_tailor_price_alone_date_to_owner(client, auth, brain):
    await onboard(client, auth, business_type="tailor", languages=["mr"])
    sid = (await start(client, auth))["session"]["id"]
    brain.append({"items": [{"phrase": "blouse", "catalog_hint": "blouse", "qty": 1, "unit": "pc"}],
                  "other_owner_lang": "ग्राहकाला 10 तारखेला ब्लाउज हवा आहे", "intents": ["request_items", "other"]})
    out = await say(client, auth, sid, "Ekta blouse banate hobe, Pujar aage chai, dosh tarikh.", lang="bn")
    assert out["basket"]["total"] == 500 and "500" in out["ai"]["customer_text"]
    brain.append({"items": [], "other_owner_lang": "ग्राहक 10 तारीख विचारत आहेत", "intents": ["other"]})
    out = await say(client, auth, sid, "Dosh tarikh-e debe?", lang="bn")
    assert out["owner_question"]["type"] == "other"


# ── system skill, settings, guards ────────────────────────────────────────────────────────
async def test_speaky_is_pinned_first_and_locked(client, auth):
    for persona in ("kirana", "tailor", "contractor", "dairy"):
        await onboard(client, auth, business_type=persona)
        sk = (await client.get("/v1/skills", headers=auth)).json()
        assert sk["pinned"][0]["key"] == "speaky" and sk["pinned"][0]["system"] is True
        assert sk["pinned"][0]["pinned_slot"] == 1
    speaky_id = sk["pinned"][0]["id"]
    others = [p["id"] for p in sk["pinned"][1:]]
    r = await client.delete(f"/v1/skills/{speaky_id}", headers=auth)
    assert r.status_code == 409 and r.json()["system"] is True
    r = await client.put("/v1/skills/pins", json={"skill_ids": others[:2]}, headers=auth)
    assert r.status_code == 200
    pinned = r.json()["pinned"]
    assert pinned[0]["key"] == "speaky" and [p["id"] for p in pinned[1:]] == others[:2]
    r = await client.put(f"/v1/skills/{speaky_id}", json={"name": "x", "prompt": "y"}, headers=auth)
    assert r.status_code == 409


async def test_settings_validated(client, auth):
    await onboard(client, auth, business_type="kirana")
    r = await client.put("/v1/speaky/settings", json={"pause_ms": 3000, "home_delivery": True,
                                                       "delivery_charge": 20}, headers=auth)
    assert r.status_code == 200 and r.json()["settings"]["pause_ms"] == 3000
    assert (await client.put("/v1/speaky/settings", json={"pause_ms": 999}, headers=auth)).status_code == 422
    sid = (await start(client, auth))["session"]["id"]
    out = await say(client, auth, sid, "home delivery hai kya?", lang="hi")
    assert "20" in out["ai"]["customer_text"]


async def test_not_understood_and_cancel_and_scope(client, auth):
    await onboard(client, auth, business_type="kirana")
    sid = (await start(client, auth))["session"]["id"]
    out = await say(client, auth, sid, "hmm", lang="hi")
    assert out["understood"] is False and any(sp.get("phrase_key") == "sorry_repeat" for sp in out["speak"])
    other = {"Authorization": "Bearer dev:00000000-0000-0000-0000-000000000001"}
    await onboard(client, other, business_type="kirana")
    r = await client.post("/v1/speaky/turn", json={"session_id": sid, "text": "ek kilo"}, headers=other)
    assert r.status_code == 404  # another business's session: not found (rule 2; was 422 before U6)
    r = await client.post(f"/v1/speaky/{sid}/cancel", headers=auth)
    assert r.json()["session"]["outcome"] == "cancelled"


# ── ears: the turn's audio heard + understood by Gemini in one call ──────────────────────
@pytest.fixture
def ears(monkeypatch):
    """AI on; gemini.generate (the audio call) returns scripted JSON and records what it got."""
    import json as _json

    from app.core.config import get_settings
    from app.services import gemini

    monkeypatch.setattr(get_settings(), "gemini_api_key", "test-key")
    state = {"script": [], "seen": []}

    async def fake_generate(system, contents, tools=None, json_mode=False, model=None, temperature=0.3,
                            max_tokens=1024, timeout=20.0):
        parts = contents[0]["parts"]
        assert parts[0]["inline_data"]["mime_type"] == "audio/wav"
        state["seen"].append(_json.loads(parts[1]["text"]))
        return {"role": "model", "parts": [{"text": _json.dumps(state["script"].pop(0))}]}

    async def no_text(system, prompt, max_tokens=2048, model=None):
        return {}

    monkeypatch.setattr(gemini, "generate", fake_generate)
    monkeypatch.setattr(gemini, "json_call", no_text)
    return state


SECOND = b"\x01\x00" * 16000  # one second of 16 kHz 16-bit audio


async def speak_audio(client, auth, sid, turn_id, seconds=2, speaker="customer", send_pieces=True):
    if send_pieces:
        for i in range(seconds):
            r = await client.post(f"/v1/speaky/{sid}/audio", params={"turn": turn_id, "seq": i}, content=SECOND,
                                  headers={**auth, "Content-Type": "application/octet-stream"})
            assert r.status_code == 200, r.text
    return await client.post("/v1/speaky/turn-audio", json={"session_id": sid, "turn_id": turn_id,
                                                            "speaker": speaker, "total_chunks": seconds},
                             headers=auth)


async def test_audio_turn_heard_and_understood_in_one_call(client, auth, ears):
    biz = await onboard(client, auth, business_type="kirana", languages=["kn"], state="Karnataka")
    await seed(biz["id"])
    s = await start(client, auth)
    sid = s["session"]["id"]
    assert s["ears"]["ready"] is True
    ears["script"].append({"transcript": "Ek kilo sakhar ani ardha litre tel dya", "language": "mr",
                           "items": [{"phrase": "sakhar", "catalog_hint": "cheeni", "qty": 1, "unit": "kg"},
                                     {"phrase": "tel", "catalog_hint": "tel", "qty": 0.5, "unit": "L"}],
                           "intents": ["request_items"], "meaning_owner_lang": "ಒಂದು ಕೆಜಿ ಸಕ್ಕರೆ, ಅರ್ಧ ಲೀಟರ್ ಎಣ್ಣೆ"})
    r = await speak_audio(client, auth, sid, "t1")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["turn"]["text"] == "Ek kilo sakhar ani ardha litre tel dya" and out["customer_lang"] == "mr"
    assert out["basket"]["total"] == 120 and "45" in out["ai"]["customer_text"]
    assert ears["seen"][0]["CATALOG"] and "price" not in str(ears["seen"][0]["CATALOG"]).lower()

    # Turn 2: the brain gets the conversation so far (customer line + Speaky's reply).
    ears["script"].append({"transcript": "Ho", "language": "mr", "answer": "yes", "intents": ["other"],
                           "done": True})
    out = (await speak_audio(client, auth, sid, "t2", seconds=1)).json()
    past = ears["seen"][1]["CONVERSATION_SO_FAR"]
    assert past[0] == {"who": "customer", "said": "Ek kilo sakhar ani ardha litre tel dya"}
    assert past[1]["who"] == "assistant" and "45" in past[1]["said"]
    assert out["state"] == "HANDOVER"


async def test_audio_pieces_missing_resend_whole_turn(client, auth, ears):
    import base64

    biz = await onboard(client, auth, business_type="kirana", languages=["hi"])
    await seed(biz["id"])
    sid = (await start(client, auth))["session"]["id"]
    r = await speak_audio(client, auth, sid, "t9", seconds=2, send_pieces=False)
    assert r.status_code == 409 and r.json()["missing"] is True  # e.g. another worker got them
    ears["script"].append({"transcript": "do kilo cheeni", "language": "hi",
                           "items": [{"phrase": "cheeni", "catalog_hint": "cheeni", "qty": 2, "unit": "kg"}]})
    r = await client.post("/v1/speaky/turn-audio", json={
        "session_id": sid, "turn_id": "t9", "speaker": "customer", "total_chunks": 2,
        "audio_b64": base64.b64encode(SECOND * 2).decode()}, headers=auth)
    assert r.status_code == 200 and r.json()["basket"]["total"] == 90


async def test_unfinished_sentence_is_joined_to_the_next_part(client, auth, ears):
    biz = await onboard(client, auth, business_type="kirana", languages=["hi"])
    await seed(biz["id"])
    sid = (await start(client, auth))["session"]["id"]
    ears["script"].append({"transcript": "Ek kilo sakhar ani", "language": "mr",
                           "items": [{"phrase": "sakhar", "catalog_hint": "cheeni", "qty": 1, "unit": "kg"}]})
    out = (await speak_audio(client, auth, sid, "a1", seconds=1)).json()
    assert out["continue"] is True and out["next_mic"] == "customer" and out["basket"]["total"] == 0
    ears["script"].append({"transcript": "ardha litre tel dya", "language": "mr",
                           "items": [{"phrase": "sakhar", "catalog_hint": "cheeni", "qty": 1, "unit": "kg"},
                                     {"phrase": "tel", "catalog_hint": "tel", "qty": 0.5, "unit": "L"}]})
    out = (await speak_audio(client, auth, sid, "a2", seconds=1)).json()
    assert ears["seen"][1]["EARLIER_PART_OF_THIS_SENTENCE"] == "Ek kilo sakhar ani"
    assert out["turn"]["text"] == "Ek kilo sakhar ani ardha litre tel dya"
    assert out["basket"]["total"] == 120


async def test_audio_needs_the_ai_key(client, auth):
    await onboard(client, auth, business_type="kirana")
    sid = (await start(client, auth))["session"]["id"]
    r = await speak_audio(client, auth, sid, "x", seconds=1)
    assert r.status_code == 503


async def test_business_made_before_speaky_gets_it_on_first_load(client, auth):
    """Older businesses: no speaky row, is_system NULL on every skill (column added at startup)."""
    from sqlalchemy import delete, update

    from app.db import session_scope
    from app.models import Skill

    biz = await onboard(client, auth, business_type="kirana")
    async with session_scope() as db:
        await db.execute(delete(Skill).where(Skill.business_id == biz["id"], Skill.key == "speaky"))
        await db.execute(update(Skill).where(Skill.business_id == biz["id"]).values(is_system=None))
        await db.execute(update(Skill).where(Skill.business_id == biz["id"], Skill.pinned_slot.is_not(None))
                         .values(pinned_slot=Skill.pinned_slot - 1))
        await db.commit()
    r = await client.get("/v1/skills", headers=auth)
    assert r.status_code == 200, r.text
    pinned = r.json()["pinned"]
    assert pinned[0]["key"] == "speaky" and [p["pinned_slot"] for p in pinned] == [1, 2, 3, 4, 5, 6]
    r = await client.get("/v1/skills", headers=auth)  # second load: no second Speaky
    assert [p["key"] for p in r.json()["pinned"]].count("speaky") == 1


async def test_owner_voice_answer_ending_in_a_price_is_spoken_to_the_customer(client, auth, ears):
    """English customer asks for Parle-G (not in the catalog) → owner says "Parle-G hai, price 10"
    → the customer must HEAR the answer (it is a complete sentence, not an unfinished one)."""
    biz = await onboard(client, auth, business_type="kirana", languages=["hi"])
    await seed(biz["id"])
    sid = (await start(client, auth))["session"]["id"]
    ears["script"].append({"transcript": "Do you have Parle-G biscuit?", "language": "en",
                           "items": [{"phrase": "Parle-G biscuit", "catalog_hint": "Parle-G biscuit", "qty": 1,
                                      "unit": "pkt", "question_only": True}]})
    out = (await speak_audio(client, auth, sid, "c1", seconds=1)).json()
    assert out["owner_question"]["type"] == "unknown" and out["next_mic"] == "owner"
    ears["script"].append({"transcript": "Parle-G hai, price 10", "language": "hi", "answer": "yes"})
    out = (await speak_audio(client, auth, sid, "o1", seconds=1, speaker="owner")).json()
    assert not out.get("continue")
    assert out["basket"]["total"] == 10 and "10" in out["ai"]["customer_text"]
    to_customer = [sp for sp in out["speak"] if sp["to"] == "customer"]
    assert to_customer and to_customer[0]["lang"] == "en" and "10" in to_customer[0]["text"]
    assert out["next_mic"] == "customer"


async def test_two_skills_can_never_share_a_bubble_slot(client, auth):
    """Same rule as Supabase's ux_skills_pin, so the tests catch slot clashes (phone bug 2026-12-09)."""
    import sqlalchemy

    from app.db import session_scope
    from app.models import Skill

    biz = await onboard(client, auth, business_type="kirana")
    async with session_scope() as db:
        db.add(Skill(business_id=biz["id"], key="x", name="x", pinned_slot=1))
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            await db.commit()


async def test_bubble_slots_stop_at_six(client, auth):
    """Same check as Supabase (1-6: Speaky + the owner's 5)."""
    import sqlalchemy

    from app.db import session_scope
    from app.models import Skill

    biz = await onboard(client, auth, business_type="kirana")
    async with session_scope() as db:
        db.add(Skill(business_id=biz["id"], key="y", name="y", pinned_slot=7))
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            await db.commit()


async def test_startup_check_sync_compares_rules_exactly():
    """db.sync_checks replaces the pin-slot check only when its rule differs (old 1-5 databases)."""
    from app.db import check_matches

    want = "pinned_slot BETWEEN 1 AND 6"
    assert check_matches("CHECK (((pinned_slot >= 1) AND (pinned_slot <= 6)))", want)  # Postgres's own text
    assert not check_matches("CHECK (((pinned_slot >= 1) AND (pinned_slot <= 5)))", want)  # old rule
    assert not check_matches("CHECK (((pinned_slot >= 1) AND (pinned_slot <= 16)))", want)


async def test_skills_still_load_when_the_database_refuses_the_pin_move(client, auth, monkeypatch):
    """Phone bug 2026-12-10: an old 1-5 pin check made GET /v1/skills a 500 and the screen empty.
    Whatever the database refuses while moving pins, the skills must still be listed."""
    import sqlalchemy
    from sqlalchemy import delete

    from app.api import skills as skills_api
    from app.db import session_scope
    from app.models import Skill

    biz = await onboard(client, auth, business_type="kirana")
    async with session_scope() as db:
        await db.execute(delete(Skill).where(Skill.business_id == biz["id"], Skill.key == "speaky"))
        await db.commit()

    async def refuse(db, slots):
        raise sqlalchemy.exc.IntegrityError("UPDATE skills", {}, Exception("skills_pinned_slot_check"))

    monkeypatch.setattr(skills_api, "_set_slots", refuse)
    r = await client.get("/v1/skills", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["pinned"] and "speaky" not in [p["key"] for p in r.json()["pinned"]]


async def test_owner_language_follows_the_app_setting(client, auth):
    """The owner picked Hindi in the app ("Speak in") while the business was set up in Marathi:
    the session speaks to the owner in Hindi. Empty or unknown codes fall back to the business."""
    await onboard(client, auth, business_type="kirana", languages=["mr"])
    s = await start(client, auth, owner_lang="hi")
    assert s["session"]["owner_lang"] == "hi" and "hi" in s["languages"]
    assert any(p["lang"] == "hi" for p in s["phrases"])
    assert (await start(client, auth))["session"]["owner_lang"] == "mr"
    assert (await start(client, auth, owner_lang="xx"))["session"]["owner_lang"] == "mr"
    assert (await start(client, auth, owner_lang="hi_latn"))["session"]["owner_lang"] == "hi"


async def test_history_keeps_line_before_reply_on_equal_timestamps(client, auth):
    """A customer line and Speaky's reply saved in the same instant come back in that order."""
    from datetime import datetime

    from app.core.clock import IST
    from app.db import session_scope
    from app.models import Business, SpeakySession, SpeakyTurn
    from app.services import speaky, turnctx

    await onboard(client, auth, business_type="kirana")
    sid = (await start(client, auth))["session"]["id"]
    async with session_scope() as db:
        sess = await db.get(SpeakySession, sid)
        biz = await db.get(Business, sess.business_id)
        for i in range(10):  # each pair shares one instant, saved in either order
            at = datetime(2026, 12, 10, 9, i, tzinfo=IST)
            rows = [SpeakyTurn(business_id=biz.id, session_id=sid, speaker="customer", text_original=f"line {i}",
                               created_at=at),
                    SpeakyTurn(business_id=biz.id, session_id=sid, speaker="ai", text_customer_lang=f"reply {i}",
                               created_at=at)]
            for r in (rows if i % 2 else rows[::-1]):
                db.add(r)
                await db.flush()
        await db.commit()
        c = await turnctx.load(db, biz, "u", None, turnctx.scratch_session())
        past = await speaky.history(c, sess, limit=4)
    assert past == [{"who": "customer", "said": "line 8"}, {"who": "assistant", "said": "reply 8"},
                    {"who": "customer", "said": "line 9"}, {"who": "assistant", "said": "reply 9"}]


@pytest.mark.parametrize("persona,mode", [("kirana", "retail_counter"), ("tailor", "retail_counter"),
                                          ("contractor", "interpreter"), ("dairy", "interpreter")])
async def test_speaky_mode_per_business_type(client, auth, persona, mode):
    """D41: Speaky is there for every type; contractor and dairy get interpreter mode."""
    await onboard(client, auth, business_type=persona)
    assert (await client.get("/v1/config", headers=auth)).json()["speaky"]["mode"] == mode


async def test_interpreter_relays_both_ways_without_a_basket(client, auth):
    """Contractor + a worker who speaks another language: no catalog, no basket, no bill; without AI
    the words pass through unchanged (nothing invented)."""
    await onboard(client, auth, business_type="contractor")
    sid = (await start(client, auth))["session"]["id"]
    out = await say(client, auth, sid, "kal main nahi aa paunga, 2 kilo cement chahiye", lang="hi")
    assert out["state"] == "INTERPRETING" and out["next_mic"] == "owner"
    assert out["owner_note"] == "kal main nahi aa paunga, 2 kilo cement chahiye"
    assert out["basket"]["lines"] == [] and not out["owner_question"]
    out = await say(client, auth, sid, "theek hai, parso aana", speaker="owner", lang="hi")
    assert out["state"] == "INTERPRETING" and out["next_mic"] == "customer"
    assert any("theek hai, parso aana" in sp["text"] for sp in out["speak"] if sp["to"] != "owner")


async def test_tailor_intake_quotes_asks_and_saves_an_order_on_approval(client, auth):
    """Tailor intake (no AI): garment → rate-card quote + the measurements still needed; when complete,
    the owner approves → a pending order + measurements (no bill)."""
    await onboard(client, auth, business_type="tailor", languages=["en"])
    r = await client.put("/v1/speaky/settings", json={"mode": "tailor_intake"}, headers=auth)  # the owner's choice
    assert r.status_code == 200, r.text
    assert (await client.get("/v1/config", headers=auth)).json()["speaky"]["mode"] == "tailor_intake"
    sid = (await start(client, auth))["session"]["id"]
    out = await say(client, auth, sid, "mujhe kuch silwana hai", lang="hi")
    assert out["state"] == "INTAKE" and out["ai"]["customer_text"]  # asks which garment
    out = await say(client, auth, sid, "ek shirt silwani hai, chest 38", lang="hi")
    text = out["ai"]["customer_text"]
    assert "450" in text and out["state"] == "INTAKE" and out["basket"]["lines"] == []
    out = await say(client, auth, sid, "length 28, Friday tak chahiye", lang="hi")
    assert out["state"] == "INTAKE_READY" and out["next_mic"] == "owner" and "shirt" in out["owner_note"]
    r = await client.post(f"/v1/speaky/{sid}/approve", json={}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["order"]["garment"] == "shirt" and r.json()["order"]["measurements"] == {"chest": 38.0,
                                                                                            "length": 28.0}
    docs = (await client.get("/v1/documents", headers=auth)).json()["documents"]
    assert docs == []  # an order, not a bill


async def test_speaky_settings_do_not_hide_the_type_mode(client, auth):
    """Saving any Speaky setting keeps the type's default mode (a contractor stays interpreter)."""
    await onboard(client, auth, business_type="contractor")
    await client.put("/v1/speaky/settings", json={"pause_ms": 2000}, headers=auth)
    assert (await client.get("/v1/config", headers=auth)).json()["speaky"]["mode"] == "interpreter"
    r = await client.put("/v1/speaky/settings", json={"mode": "shopkeeper"}, headers=auth)
    assert r.status_code == 422
