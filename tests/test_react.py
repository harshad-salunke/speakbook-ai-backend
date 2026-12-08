"""ReAct agent (services/react.py): a customer's WhatsApp order → read → check stock → answer.

Tests run with AI off. The loop itself is driven by a scripted fake model, so we check what OUR
code does with each step: run read-only tools, keep numbers honest and never send anything."""

import pytest

from app.services import gemini, react

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestWarning")

ORDER = "Bhaiya 5 kilo aata aur 2 litre tel bhej do, 1 packet biscuit bhi"
WHATSAPP = {"surface": "bubble", "app": "com.whatsapp", "box_focused": True, "chat_title": "Suresh Patil",
            "last_message": ORDER}


async def setup_shop(client, auth):
    body = {"owner_name": "Ramesh", "languages": ["hi"], "city": "Pune", "state": "Maharashtra",
            "business_type": "kirana"}
    assert (await client.post("/v1/onboard", json=body, headers=auth)).status_code == 200
    stock = [{"register_key": "stock", "values": {"item": "aata", "qty": 12, "unit": "kg"}},
             {"register_key": "stock", "values": {"item": "tel", "qty": 1, "unit": "L"}}]
    r = await client.post("/v1/entries", json={"entries": stock}, headers=auth)
    assert r.status_code == 200, r.text


def test_items_match_across_scripts_but_not_lookalikes():
    assert react.best_item("आटा", ["aata", "tel"]) == "aata"
    assert react.best_item("atta", ["aata", "tel"]) == "aata"
    assert react.best_item("तेल", ["aata", "tel"]) == "tel"
    assert react.best_item("tea", ["aata", "tel"]) is None
    items = {i["name"].lower(): (i["qty"], i["unit"]) for i in react.order_items(ORDER, ["aata", "tel", "biscuit"])}
    assert items == {"aata": (5, "kg"), "tel": (2, "L"), "biscuit": (1, "pkt")}


@pytest.mark.asyncio
async def test_order_stock_check_without_ai(client, auth):
    await setup_shop(client, auth)
    r = await client.post("/v1/turn", json={"transcript": "ye order Hindi mein batao, stock hai kya?",
                                            "context": WHATSAPP}, headers=auth)
    out = r.json()
    assert out["intent"] == "react", out
    lines = [line["label"] for line in out["card"]["lines"]]
    assert lines[0].startswith("aata: 12 kg है, 5 kg चाहिए")  # enough
    assert lines[1].startswith("tel: सिर्फ़ 1 L है, 2 L चाहिए")  # short
    assert "biscuit" in lines[2] and "लिखा नहीं" in lines[2]  # never recorded: not claimed either way
    assert "Suresh Patil" in out["speak_text"]
    ids = [a["id"] for a in out["actions"]]
    assert "type" in ids and "copy" in ids  # a draft to send by hand, never sent
    draft = out["type_text"]
    assert "aata 5 kg: available hai" in draft and "abhi sirf 1 L hai" in draft


async def _scripted(monkeypatch, steps):
    calls = []

    async def fake(system, prompt, max_tokens=2048, model=None):
        calls.append(prompt)
        return steps[len(calls) - 1]

    monkeypatch.setattr(gemini, "json_call", fake)
    return calls


@pytest.mark.asyncio
async def test_react_loop_reads_checks_and_answers(client, auth, monkeypatch):
    await setup_shop(client, auth)
    calls = await _scripted(monkeypatch, [
        {"thought": "read the order", "action": "read_screen", "args": {"source": "message"}},
        {"thought": "check stock", "action": "check_stock",
         "args": {"items": [{"name": "आटा", "qty": 5, "unit": "kg"}, {"name": "tel", "qty": 20, "unit": "L"}]}},
        {"thought": "answer", "action": "finish",
         "args": {"speak": "Suresh ne 5 kilo aata aur tel manga hai. Aata 12 kilo hai, tel sirf 1 litre.",
                  "reply": "Ji, aata 5 kg bhej sakte hain, tel abhi 1 litre hi hai.", "reply_language": "hi"}},
    ])
    r = await client.post("/v1/agent", json={"agent": "reasoning", "text": "isko Hindi mein batao aur stock check karo",
                                             "context": WHATSAPP}, headers=auth)
    body = r.json()
    turn = body["data"]["turn"]
    assert body["routed_to"] == "reasoning" and body["ok"]
    assert turn["speak_text"].startswith("Suresh ne 5 kilo aata")  # the model's words, numbers all observed
    assert turn["card"]["working"] == "read_screen → check_stock"
    assert "step:check_stock" in body["trace"]
    assert ORDER in calls[1]  # the observation of step 1 was fed back to the model
    # 20 litres was never written: the quantity is dropped, not trusted
    tel = next(line for line in turn["card"]["lines"] if line["label"].startswith("tel"))
    assert "20" not in tel["label"]
    assert turn["type_text"].startswith("Ji, aata 5 kg")


@pytest.mark.asyncio
async def test_invented_numbers_fall_back_to_the_books(client, auth, monkeypatch):
    await setup_shop(client, auth)
    await _scripted(monkeypatch, [
        {"thought": "check", "action": "check_stock", "args": {"items": [{"name": "aata", "qty": 5, "unit": "kg"}]}},
        {"thought": "answer", "action": "finish",
         "args": {"speak": "Aata 50 kilo hai, Rs 40 kilo", "reply": "Aata Rs 40 per kg", "reply_language": "hi"}},
    ])
    r = await client.post("/v1/agent", json={"agent": "reasoning", "text": "aata ka stock?", "context": WHATSAPP},
                          headers=auth)
    turn = r.json()["data"]["turn"]
    assert "50" not in turn["speak_text"] and "12 kg" in turn["speak_text"]  # rebuilt from the stock register
    assert "40" not in (turn["type_text"] or "")


@pytest.mark.asyncio
async def test_react_stops_after_max_steps(client, auth, monkeypatch):
    await setup_shop(client, auth)
    calls = await _scripted(monkeypatch, [{"thought": "again", "action": "stock_list", "args": {}}] * 10)
    r = await client.post("/v1/agent", json={"agent": "reasoning", "text": "stock dekho"}, headers=auth)
    assert r.status_code == 200 and len(calls) == react.MAX_STEPS + 1
