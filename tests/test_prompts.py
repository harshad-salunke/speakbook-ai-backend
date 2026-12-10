"""U3 (PLAN M7): prompt + tool registry. The planner sees only the tools this business can use,
Kirana's prompt stays byte-identical (U0 snapshot `planner_system.txt`), and dispatch refuses a
plan for a tool the business does not have."""

import pytest

from tests.test_flows import onboard, say
from tests.test_intent import planner  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio


async def _system(client, auth, planner, said="namaste"):
    planner["plans"][said] = {"kind": "conversation", "tool": "answer", "args": {"text": "नमस्ते"}}
    await say(client, auth, said, {"id": ""})
    return planner["system"]


def _tools(system: str) -> set[str]:
    from tests.test_snapshots import tool_names

    return set(tool_names(system))


async def test_prompt_files_rebuild_todays_prompt():
    """The prompt files split into tool blocks and join back to exactly the same text."""
    from app.services import prompts

    for section in prompts.SECTIONS:
        head, blocks, tail = prompts.tool_blocks(section)
        assert head + "".join(b for _, b in blocks) + tail == prompts.read(section)
    assert len(prompts.all_tools()) == 34  # + worker_advance (U4, 2026-12-11)
    assert set(prompts.TOOL_NEEDS) <= set(prompts.all_tools())


async def test_dairy_prompt_has_no_retail_tools(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    kirana = await _system(client, auth, planner)
    await onboard(client, auth, business_type="dairy")
    dairy = await _system(client, auth, planner, "namaste ji")
    assert {"galla", "labour_bill", "quote_to_bill"} <= _tools(kirana)
    assert not {"galla", "labour_bill", "quote_to_bill"} & _tools(dairy)
    assert {"get_stock", "adjust_stock"} <= _tools(dairy)  # cattle feed is stock
    assert len(dairy) < len(kirana)


async def test_forged_plan_for_a_disabled_tool_is_refused(client, auth, planner):
    """Dairy has no cash drawer: a plan for `galla` (e.g. a model mistake) runs nothing."""
    await onboard(client, auth, business_type="dairy", languages=["en"])
    planner["plans"]["galle mein 5000 hai"] = {"kind": "action", "tool": "galla", "args": {"counted": 5000}}
    out = await say(client, auth, "galle mein 5000 hai", {"id": ""})
    assert out["intent"] == "capabilities", out


async def test_enabled_module_unlocks_its_tool(client, auth, planner):
    """Owner turns on `sales` for a dairy (milk counter): galla appears in the prompt and runs."""
    await onboard(client, auth, business_type="dairy", languages=["en"])
    assert "galla" not in _tools(await _system(client, auth, planner))
    r = await client.post("/v1/config/propose", json={"change": {"kind": "enable_module", "module": "sales"}},
                          headers=auth)
    await client.post(f"/v1/config/changes/{r.json()['suggestions'][0]['id']}/apply", headers=auth)
    assert "galla" in _tools(await _system(client, auth, planner, "hello"))
    planner["plans"]["galle mein 5000 hai"] = {"kind": "action", "tool": "galla", "args": {"counted": 5000}}
    out = await say(client, auth, "galle mein 5000 hai", {"id": ""})
    assert out["intent"] != "capabilities", out


async def test_planner_args_are_checked_before_a_tool_runs():
    from app.services import prompts

    assert prompts.clean_args("get_totals", {"period": "decade", "register": "sales"}) == (
        {"register": "sales"}, ["period"])
    assert prompts.clean_args("adjust_stock", {"item": "aata", "qty": "25"}) == ({"item": "aata", "qty": 25.0}, [])
    assert prompts.clean_args("adjust_stock", {"item": "aata", "qty": True}) == ({"item": "aata"}, ["qty"])
    assert prompts.clean_args("pending_list", {"payable": "yes"}) == ({}, ["payable"])
    assert prompts.clean_args("answer", {"text": 5}) == ({"text": 5}, [])  # not in the schema: unchanged


async def test_invented_period_falls_back_to_the_default(client, auth, planner):
    await onboard(client, auth, business_type="kirana", languages=["en"])
    planner["plans"]["aaj ki bikri"] = {"kind": "question", "tool": "get_totals",
                                        "args": {"register": "sales", "period": "decade"}}
    out = await say(client, auth, "aaj ki bikri", {"id": ""})
    assert out["intent"] == "totals" and out["ok"] is not False, out


# ── AI-path fixes found by the live eval (scripts/live_eval.py, 2026-12-10), pinned offline ──
async def _ai(client, auth, planner, persona, said, plan):
    await onboard(client, auth, business_type=persona, languages=["en"])
    planner["plans"][said] = plan
    return await say(client, auth, said, {"id": ""})


def _values(out):
    return [l.get("value") for l in (out.get("card") or {}).get("lines") or []]


async def test_ai_flat_single_entry_is_accepted(client, auth, planner):
    out = await _ai(client, auth, planner, "tailor", "Rahul chest 38 length 28",
                    {"kind": "action", "tool": "add_entries", "args": {"register": "measurements", "person": "Rahul",
                                                                       "values": {"chest": 38, "length": 28}}})
    assert out["intent"] == "entries_saved", out


async def test_ai_stock_units_are_normalised(client, auth, planner):
    out = await _ai(client, auth, planner, "kirana", "10 बोरी आटा आया",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "stock", "values": {"item": "aata", "qty": 10, "unit": "bori"}}]}})
    assert out["intent"] == "entries_saved" and any("+10 bag" in str(v) for v in _values(out)), out


async def test_ai_milk_given_is_never_a_collection(client, auth, planner):
    out = await _ai(client, auth, planner, "dairy", "Ramesh ko 2 litre milk deliver kiya",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "milk", "person": "Ramesh", "values": {"litres": 2}}]}})
    assert out["intent"] == "ask_rate", out  # a delivery: asks the rate, never a collection


async def test_ai_collection_without_farmer_asks(client, auth, planner):
    out = await _ai(client, auth, planner, "dairy", "Aaj 50 litre milk collect hua",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "milk", "values": {"litres": 50}}]}})
    assert out["intent"] == "ask_person", out


async def test_ai_ambiguous_credit_asks(client, auth, planner):
    out = await _ai(client, auth, planner, "kirana", "Ramesh ne 500 rupaye udhaar diye",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "udhaar", "person": "Ramesh", "amount": 500, "flow": "in"}]}})
    assert out["intent"] == "ask_register", out


async def test_ai_order_gets_rate_card_price_and_date(client, auth, planner):
    out = await _ai(client, auth, planner, "tailor", "Rahul ka shirt order Friday tak",
                    {"kind": "action", "tool": "add_entries", "args": {"register": "orders", "person": "Rahul",
                                                                       "values": {"item": "shirt", "qty": 1,
                                                                                  "due": "Friday"}}})
    assert out["intent"] == "entries_saved" and "₹450" in " ".join(map(str, _values(out))), out


async def test_ai_placeholder_person_is_not_a_person(client, auth, planner):
    """Live eval: the planner sometimes writes person 'unknown'. Ask whose milk, never create 'unknown'."""
    out = await _ai(client, auth, planner, "dairy", "Aaj 50 litre milk collect hua",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "milk", "person": "unknown", "values": {"litres": 50}}]}})
    assert out["intent"] == "ask_person", out
    assert not (await client.get("/v1/people", headers=auth)).json()["people"]


async def test_ai_collection_farmer_must_be_named(client, auth, planner):
    """Live eval: whatever placeholder the planner invents, a farmer not named in the sentence → ask."""
    out = await _ai(client, auth, planner, "dairy", "Aaj 50 litre milk collect hua",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "milk", "person": "Milk Collection", "values": {"litres": 50}}]}})
    assert out["intent"] == "ask_person", out
    planner["plans"]["रमेश 12 लीटर"] = {"kind": "action", "tool": "add_entries", "args": {"entries": [
        {"register": "milk", "person": "Ramesh", "values": {"litres": 12}}]}}
    out = await say(client, auth, "रमेश 12 लीटर", {"id": ""})
    assert out["intent"] == "entries_saved", out  # named in Devanagari, planned in Latin: same person


async def test_ai_bill_with_a_discount_in_the_same_sentence(client, auth, planner):
    """U5 (Rahul example, live eval): 'Create an invoice for Rahul … apply a 5 percent discount' → 2,660;
    '2 shirts' is never read as 2 %."""
    from app.services import docflow

    assert docflow.discount_in("2 shirts for 800 each, apply a 5 percent discount") == {"op": "discount_pct", "value": 5}
    assert docflow.discount_in("200 rupaye discount do") == {"op": "discount", "value": 200}
    assert docflow.discount_in("2 shirt 800 ke") is None
    said = "Create an invoice for Rahul. He purchased 2 shirts for 800 rupees each and one trouser for 1200 rupees. Apply a 5 percent discount."
    out = await _ai(client, auth, planner, "tailor", said,
                    {"kind": "action", "tool": "make_bill", "args": {"person": "Rahul", "items": [
                        {"name": "shirt", "qty": 2, "price": 800}, {"name": "trouser", "qty": 1, "price": 1200}]}})
    assert "2,660" in out["speak_text"], out["speak_text"]


async def test_ai_milk_delivery_is_recorded_for_the_buyer(client, auth, planner):
    out = await _ai(client, auth, planner, "dairy", "Ramesh ko 2 litre milk deliver kiya 60 rupaye litre",
                    {"kind": "action", "tool": "add_entries", "args": {"entries": [
                        {"register": "milk", "person": "Ramesh", "values": {"litres": 2}}]}})
    assert out["intent"] == "milk_delivery" and "₹120" in out["speak_text"], out


async def test_ai_missing_detail_is_asked_once(client, auth, planner):
    """U3 generic slot follow-up: a plan without a required detail asks for it (no model call),
    and the answer goes back to the planner with the question in view."""
    out = await _ai(client, auth, planner, "kirana", "aata ka stock theek karo",
                    {"kind": "action", "tool": "adjust_stock", "args": {"item": "aata"}})
    assert out["intent"] == "ask_followup" and out["speak_text"] == "How much?", out
    planner["plans"]["25 kilo"] = lambda prompt: (
        {"kind": "action", "tool": "answer", "args": {"text": "ok"}} if "OPEN QUESTION" in prompt
        else {"kind": "unclear", "tool": "answer", "args": {"text": "?"}})
    out = await say(client, auth, "25 kilo", {"id": out["session_id"]})
    assert "OPEN QUESTION" in planner["prompts"][-1]


async def test_react_prompt_from_files_and_gated(client, auth):
    """U3: ReAct reads its prompt from backend/prompts/react/; with stock the prompt is exactly today's
    text; without stock the stock tools are not offered (and refused if asked for)."""
    from app.services import prompts
    from app.services.turnctx import load, scratch_session
    from app.db import session_scope
    from app.models import Business
    from sqlalchemy import select

    today = (prompts.read("intro.md", "react") + prompts.read("tools.md", "react") + prompts.read("rules.md", "react"))
    for persona, has_stock in (("kirana", True), ("salon", False)):
        biz = await onboard(client, auth, business_type=persona)
        async with session_scope() as db:
            b = (await db.execute(select(Business).where(Business.id == biz["id"]))).scalar_one()
            c = await load(db, b, "u", None, scratch_session())
            system = prompts.react_system(c)
            assert (system == today) is has_stock
            assert ("check_stock" in system) is has_stock and "get_balance" in system
