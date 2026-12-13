"""Bills by voice from the bubble (owner request 2026-12-12, PLAN M7 bubble billing).

1. "Harshad has taken 1 Parle-G biscuit worth ₹100" makes the bill at once: no "credit or paid?"
   question, the bill is pending on Harshad's account unless a payment was said.
2. The planner's `paid` arrives as true / false / "credit" as well as numbers: understood, never dropped.
3. The same bill planned twice in a row (a re-plan) is not booked twice.
4. "Create the bill for Harshad" checks what Harshad already took today: add more (chips) or make the
   bill; nothing today → asks what he took. A bill made from entries already in the books never
   books them a second time when it is shared.
"""

import pytest

from app.services import prompts
from tests.test_finale_flows import balance, stock
from tests.test_flows import onboard, say

pytestmark = pytest.mark.asyncio
BUBBLE = {"surface": "bubble", "app": "com.android.launcher"}


def fake_planner(monkeypatch, *plans):
    from app.services import brain, orchestrator

    queue = iter([brain.Plan(tool, args) for tool, args in plans])

    async def fake_plan(c, said, skills):
        return next(queue)

    monkeypatch.setattr(orchestrator.brain, "plan", fake_plan)


def test_make_bill_paid_arg_forms_are_kept():
    clean = lambda v: prompts.clean_args("make_bill", {"paid": v})  # noqa: E731
    assert clean(False) == ({"paid": None}, [])
    assert clean(True) == ({"paid": "full"}, [])
    assert clean("credit") == ({"paid": None}, [])
    assert clean("UPI") == ({"paid": "full"}, [])
    assert clean(50) == ({"paid": 50.0}, [])
    assert clean("₹50") == ({"paid": 50.0}, [])
    assert clean(0) == ({"paid": None}, [])
    assert clean("kuch") == ({}, ["paid"])
    assert clean(["x"]) == ({}, ["paid"])


async def test_direct_bill_is_made_without_asking_and_stays_pending(client, auth, monkeypatch):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    plan = ("make_bill", {"person": "Harshad", "items": [{"name": "Parle-G", "qty": 1, "unit": "", "price": 100}],
                          "paid": False})
    fake_planner(monkeypatch, plan, plan)
    said = "Harshad has taken 1 Parle-G biscuit worth ₹100"
    out = await say(client, auth, said, s, context=BUBBLE)
    assert out["intent"] == "bill", out["speak_text"]
    assert out["followup"] is None and out["document"]["total"] == 100
    assert "Harshad" in out["speak_text"] and "उधार" in out["speak_text"]
    assert out["card"]["tone"] == "owed"
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 100
    # The planner plans the same bill again on the next turn: shown again, never booked twice.
    out = await say(client, auth, said, s, context=BUBBLE)
    assert out["intent"] in ("bill", "document") and out["document"]["id"]
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 100


async def test_replanned_bill_with_a_change_updates_the_same_bill(client, auth, monkeypatch):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    fake_planner(monkeypatch,
                 ("make_bill", {"person": "Harshad", "items": [{"name": "chawal", "qty": 2, "unit": "kg", "price": 50},
                                                               {"name": "tel", "qty": 1, "unit": "", "price": 80}]}),
                 ("make_bill", {"person": "Harshad", "items": [{"name": "chawal", "qty": 2, "unit": "kg", "price": 50},
                                                               {"name": "tel", "qty": 1, "unit": "", "price": 100}]}))
    out = await say(client, auth, "Harshad la 2 kilo chawal 50 rupaye kilo ani 1 litre tel 80", s, context=BUBBLE)
    first = out["document"]
    assert out["intent"] == "bill" and first["gross"] == 180
    out = await say(client, auth, "nahi, tel 100 rupaye cha ahe", s, context=BUBBLE)
    assert out["document"]["id"] == first["id"] and out["document"]["gross"] == 200, out["speak_text"]
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 200


async def test_direct_bill_paid_in_the_same_sentence(client, auth, monkeypatch):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    fake_planner(monkeypatch, ("make_bill", {"person": "Harshad", "paid": True,
                                             "items": [{"name": "Parle-G", "qty": 1, "unit": "", "price": 100}]}))
    out = await say(client, auth, "Harshad ne 1 Parle-G 100 ka liya, paise de diye", s, context=BUBBLE)
    assert out["intent"] == "bill" and out["followup"] is None
    assert out["document"]["gross"] == 100 and out["document"]["total"] == 0
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 0


async def test_part_payment_must_be_said(client, auth, monkeypatch):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    fake_planner(monkeypatch, ("make_bill", {"person": "Harshad", "paid": 40,
                                             "items": [{"name": "Parle-G", "qty": 1, "unit": "", "price": 100}]}))
    out = await say(client, auth, "Harshad ne 1 Parle-G 100 ka liya", s, context=BUBBLE)
    assert out["intent"] == "bill"
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 100  # the 40 nobody said is not booked (rule 1)


async def test_bill_without_items_checks_today_and_makes_the_bill(client, auth, monkeypatch):
    """No AI: the rules path, English sentence, chips answered by tap."""
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Harshad 250 udhaar", s)
    out = await say(client, auth, "Create the bill for Harshad", s, context=BUBBLE)
    assert out["intent"] == "confirm_activity", out["speak_text"]
    assert "250" in out["speak_text"] and "और कुछ जोड़ना है" in out["speak_text"]
    assert out["followup"]["options"] == ["हाँ, और जोड़ें", "नहीं, बिल बनाओ"]
    out = await say(client, auth, "", s, context=BUBBLE, action="option", value="नहीं, बिल बनाओ")
    assert out["intent"] == "document" and out["document"]["gross"] == 250
    doc = out["document"]
    r = await client.post(f"/v1/documents/{doc['id']}/finalize", json={"how": "share"}, headers=auth)
    assert r.status_code == 200
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 250  # made from the khata entry: sharing books nothing twice


async def test_bill_without_items_add_more_books_only_the_new_items(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "biscuit 50 packet price 10", s)
    await say(client, auth, "Harshad 250 udhaar", s)
    out = await say(client, auth, "Harshad ka bill banao", s, context=BUBBLE)
    assert out["intent"] == "confirm_activity"
    out = await say(client, auth, "", s, context=BUBBLE, action="option", value="हाँ, और जोड़ें")
    assert out["intent"] == "ask_items" and "Harshad" in out["speak_text"]
    out = await say(client, auth, "3 biscuit", s, context=BUBBLE)
    assert out["intent"] == "document", out["speak_text"]
    assert out["document"]["gross"] == 280 and out["document"]["status"] == "final"
    bal, _ = await balance(client, auth, "Harshad")
    assert bal == 280  # 250 already on the khata + 30 for the biscuits
    assert (await stock(client, auth))["biscuit"]["qty"] == 47
    # Sharing again books nothing more.
    r = await client.post(f"/v1/documents/{out['document']['id']}/finalize", json={"how": "share"}, headers=auth)
    assert r.status_code == 200
    assert (await balance(client, auth, "Harshad"))[0] == 280


async def test_bill_without_items_and_nothing_today_asks_what_was_taken(client, auth, monkeypatch):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "biscuit 50 packet price 10", s)
    # The planner sends make_bill with no items: the bill agent takes over (no empty bill).
    fake_planner(monkeypatch, ("make_bill", {"person": "Harshad", "items": []}))
    out = await say(client, auth, "Create the bill for Harshad", s, context=BUBBLE)
    assert out["intent"] == "ask_items" and "Harshad" in out["speak_text"]
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    assert any(p["name"] == "Harshad" for p in people)  # a new customer is created, not a silent failure
    out = await say(client, auth, "2 biscuit", s, context=BUBBLE)
    assert out["intent"] == "bill" and out["document"]["total"] == 20 and out["followup"] is None
    assert (await balance(client, auth, "Harshad"))[0] == 20
