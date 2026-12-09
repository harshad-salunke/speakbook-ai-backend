"""Intent understanding and orchestration: conversation stays conversation, requests still act.

Two halves:
- AI off (the deterministic path): greetings, thanks, "what can you do", to-dos, and pending
  questions that must not capture small talk. Real behaviour, end to end through /v1/turn.
- AI on with a SCRIPTED planner: Gemini is replaced by a fake that returns the plan we choose,
  including deliberately wrong plans, so these tests check what OUR orchestration does with the
  planner's decision (the guard, multi-step runs, the open question, recovery, the prompt).
"""

import re
from datetime import timedelta

import pytest

from app.agents.base import AgentRequest
from app.agents.orchestrator import choose
from app.core.clock import now_ist
from app.services import ai, brain, gemini, rules, tools
from tests.test_flows import WHATSAPP, onboard, say

pytestmark = pytest.mark.asyncio

# The bubble opened over the home screen: only the visible text is sent (no screenshot).
HOME = {"surface": "bubble", "app": "com.android.launcher3", "visible_text": "Phone Messages Chrome"}


# ── helpers ───────────────────────────────────────────────────────────────────────────────
async def tasks(client, auth) -> list[dict]:
    r = await client.post("/v1/agent", json={"intent": "action.list"}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()["data"]["tasks"]


@pytest.fixture
def planner(monkeypatch):
    """AI on, with Gemini scripted. `plans[said] = {...}` is what the planner returns for that
    utterance; every prompt it receives is kept in `prompts` (in order)."""
    state = {"plans": {}, "prompts": []}
    monkeypatch.setattr(brain.settings, "gemini_api_key", "test-key")

    async def fake_json(system, prompt, max_tokens=2048, model=None):
        said = re.search(r"OWNER JUST SAID: (.*)\n", prompt).group(1)
        state["prompts"].append(prompt)
        state["system"] = system
        plan = state["plans"][said]
        return plan(prompt) if callable(plan) else plan

    async def offline(*a, **kw):
        raise gemini.GeminiError("no network in tests")

    async def no_old_path(*a, **kw):
        raise AssertionError("the old one-shot tool chooser must not be used")

    monkeypatch.setattr(gemini, "json_call", fake_json)
    monkeypatch.setattr(gemini, "text", offline)
    monkeypatch.setattr(gemini, "generate", offline)
    monkeypatch.setattr(ai, "choose_tool", no_old_path)

    async def seed(client, auth, session, *lines):
        """Record entries on the rules path (AI off for a moment), as the owner did earlier."""
        brain.settings.gemini_api_key = ""
        try:
            for line in lines:
                await say(client, auth, line, session)
        finally:
            brain.settings.gemini_api_key = "test-key"

    state["seed"] = seed
    return state


# ── the deterministic understanding (works without AI) ────────────────────────────────────
@pytest.mark.parametrize("text", ["Hey, good morning!", "How are you?", "Thank you!", "thank you so much bhai",
                                  "Namaste ji", "Good evening", "Ram Ram", "शुक्रिया", "कैसे हो?", "ok", "bye"])
async def test_pure_small_talk_is_recognised(text):
    assert rules.is_pure_small_talk(text), text


@pytest.mark.parametrize("text", ["Good morning, Ramesh ka balance batao", "Hi, add 10 units of rice",
                                  "thanks, Ramesh ne 500 diye", "Hello, show me yesterday's sales",
                                  "Ramesh 250 udhaar", "Remind me to call the supplier", "What is the current stock?"])
async def test_requests_are_not_small_talk(text):
    assert not rules.is_pure_small_talk(text), text


@pytest.mark.parametrize("text,helps", [("What can you do for me?", True), ("Can you help me?", True),
                                        ("who are you", True), ("madad karo", True),
                                        ("help me make Ramesh's bill", False), ("Ramesh ka balance", False)])
async def test_help_requests(text, helps):
    assert rules.asks_for_help(text) is helps


async def test_greeting_over_the_home_screen_is_just_a_greeting(client, auth):
    """The reported bug: over the home screen 'Hey, good morning!' became 'Add to stock, make a
    bill, or explain it?'."""
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "Hey, good morning!", s, context=HOME)
    assert out["intent"] == "answer", out
    assert out["followup"] is None and out["lang"] == "en"
    assert out["speak_text"].startswith("Good morning")
    # Nothing is left waiting for an answer: the next request is handled on its own.
    out = await say(client, auth, "Ramesh 250 udhaar", s, context=HOME)
    assert out["intent"] != "answer" and "250" in (out["speak_text"] or "")


@pytest.mark.parametrize("text,expect", [("How are you?", "doing well"), ("Thank you!", "welcome"),
                                         ("Good night", "Good night")])
async def test_conversation_gets_a_natural_reply(client, auth, text, expect):
    await onboard(client, auth, business_type="kirana")
    out = await say(client, auth, text, {"id": ""}, context=WHATSAPP)
    assert out["intent"] == "answer" and expect in out["speak_text"], out
    assert out["output_mode"] != "type" and not out["type_text"]  # nothing typed into the chat


async def test_hindi_greeting_is_answered_in_hindi(client, auth):
    await onboard(client, auth, business_type="kirana")
    out = await say(client, auth, "Namaste ji, kaise ho?", {"id": ""})
    assert out["intent"] == "answer" and "धन्यवाद" in out["speak_text"]


async def test_what_can_you_do_lists_this_business_capabilities(client, auth):
    await onboard(client, auth, business_type="kirana")
    out = await say(client, auth, "What can you do for me?", {"id": ""}, context=HOME)
    assert out["intent"] == "capabilities", out
    labels = " ".join(line["label"] for line in out["card"]["lines"])
    assert "stock" in labels and "bills" in labels  # kirana keeps stock
    out = await say(client, auth, "Can you help me?", {"id": ""})
    assert out["intent"] == "capabilities" and out["followup"] is None


async def test_screen_text_is_background_for_business_questions(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 250 udhaar", s)
    out = await say(client, auth, "Ramesh ka kitna baaki hai", s, context=HOME)
    assert out["intent"] == "balance", out  # a business question, not a question about the screen


async def test_bubble_screenshots_are_gone(client, auth):
    """The bubble no longer sends screenshots. An old app build that still sends an image_id is
    ignored: no "stock / bill / explain?" question, no "upload this photo?"."""
    await onboard(client, auth, business_type="kirana")
    old_build = {**HOME, "image_id": "scan-from-an-old-build"}
    for text in ("ye kya hai?", "is bill ko stock mein daalo"):
        out = await say(client, auth, text, {"id": ""}, context=old_build)
        assert out["intent"] not in ("ask_screen", "ask_upload"), out


async def test_planner_empty_screen_points_to_scan(client, auth, planner):
    """'Is bill ko stock mein daalo' with no text on screen (a photo): use Scan in the app."""
    await onboard(client, auth, business_type="kirana")
    said = "is bill ko stock mein daalo"
    planner["plans"][said] = {"kind": "screen_work", "tool": "read_screen", "args": {"action": "stock"}}
    out = await say(client, auth, said, {"id": ""}, context={"surface": "bubble", "app": "com.google.android.apps.photos"})
    assert out["intent"] == "screen_empty" and out["actions"][0]["route"] == "/scan", out


async def test_business_request_with_a_greeting_is_still_a_request(client, auth):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await say(client, auth, "Ramesh 250 udhaar", s)
    out = await say(client, auth, "Good morning, Ramesh ka kitna baaki hai", s)
    assert out["intent"] == "balance" and "250" in out["speak_text"]


async def test_small_talk_never_answers_a_pending_question(client, auth):
    """'Kiska bill?' → 'how are you' must not create a customer named 'how are you'."""
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    out = await say(client, auth, "bill banao", s)
    assert out["intent"] == "ask_person", out
    out = await say(client, auth, "how are you", s)
    assert out["intent"] == "answer", out
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    assert not any(p["name"].lower() == "how are you" for p in people)


async def test_remind_me_becomes_an_owner_todo(client, auth):
    await onboard(client, auth, business_type="kirana")
    out = await say(client, auth, "Remind me to call the supplier tomorrow", {"id": ""}, context=HOME)
    assert out["intent"] == "task_added", out
    tomorrow = (now_ist().date() + timedelta(days=1)).isoformat()
    assert out["card"]["due"] == tomorrow
    (task,) = await tasks(client, auth)
    assert task["title"] == "call the supplier" and task["status"] == "proposed"  # rule 3: tasks start proposed
    assert task["payload"]["due"] == tomorrow


# ── the planner path (AI on, scripted model) ──────────────────────────────────────────────
async def test_planner_greeting_with_wrong_tool_is_overruled(client, auth, planner):
    """Even if the model labels a greeting as screen work and picks a tool, nothing acts."""
    await onboard(client, auth, business_type="kirana")
    planner["plans"]["Hey, good morning!"] = {"kind": "screen_work", "tool": "read_screen",
                                              "args": {"action": "stock"}, "reply_language": "hi"}
    out = await say(client, auth, "Hey, good morning!", {"id": ""}, context=HOME)
    assert len(planner["prompts"]) == 1  # the planner decided; no shortcut ran before it
    assert out["intent"] == "answer" and out["followup"] is None, out
    assert "Good morning" in out["speak_text"]


async def test_planner_conversation_label_blocks_actions(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    planner["plans"]["kya haal hai bhai"] = {
        "kind": "conversation", "tool": "add_entries", "reply_language": "hi",
        "args": {"entries": [{"register": "udhaar", "person": "bhai", "amount": 0, "flow": "none"}]}}
    out = await say(client, auth, "kya haal hai bhai", {"id": ""})
    assert out["intent"] == "answer" and not out["entries"], out


async def test_planner_answer_is_spoken_as_written(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    planner["plans"]["How are you?"] = {"kind": "conversation", "tool": "answer", "reply_language": "en",
                                        "args": {"text": "I'm great, thank you! What can I do for you today?"}}
    out = await say(client, auth, "How are you?", {"id": ""})
    assert out["speak_text"] == "I'm great, thank you! What can I do for you today?" and out["lang"] == "en"


async def test_planner_sees_the_screen_as_background_and_the_conversation(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    planner["plans"]["Hello"] = {"kind": "conversation", "tool": "answer", "args": {"text": "Hello!"}}
    planner["plans"]["aur kya haal"] = {"kind": "conversation", "tool": "answer", "args": {"text": "Sab badhiya!"}}
    await say(client, auth, "Hello", s, context=HOME)
    await say(client, auth, "aur kya haal", s, context=HOME)
    first, second = planner["prompts"]
    assert "SCREEN (background only)" in first and "has_image" not in first and "image" not in planner["system"].lower()
    assert '"tool": "answer"' in second and '"speakbook": "Hello!"' in second  # history carries what happened
    assert "THE SCREEN IS BACKGROUND" in planner["system"] and "What KIND of message" in planner["system"]


async def test_planner_lead_in_and_multi_step_request(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await planner["seed"](client, auth, s, "Ramesh 250 udhaar", "Suresh 400 udhaar")
    said = "Good morning! Ramesh ka balance batao aur Suresh ka bhi"
    planner["plans"][said] = {"kind": "question", "tool": "get_balance", "args": {"person": "Ramesh"},
                              "say": "Good morning!", "reply_language": "hi",
                              "then": [{"tool": "get_balance", "args": {"person": "Suresh"}}]}
    out = await say(client, auth, said, s)
    assert out["speak_text"].startswith("Good morning!"), out
    assert "250" in out["speak_text"] and "400" in out["speak_text"]
    assert any("250" in (line.get("label") or "") + str(line.get("value") or "") for line in out["card"]["lines"])


async def test_planner_reads_run_before_actions(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await planner["seed"](client, auth, s, "Ramesh 250 udhaar")
    said = "Suresh ne 100 udhaar liya aur Ramesh ka balance batao"
    planner["plans"][said] = {
        "kind": "action", "tool": "add_entries", "reply_language": "hi",
        "args": {"entries": [{"register": "udhaar", "person": "Suresh", "amount": 100, "flow": "credit"}]},
        "then": [{"tool": "get_balance", "args": {"person": "Ramesh"}}]}
    out = await say(client, auth, said, s)
    assert "250" in out["speak_text"] and "100" in out["speak_text"], out
    assert out["speak_text"].index("250") < out["speak_text"].index("100")  # the question first, then the entry


async def test_planner_open_question_goes_back_to_the_planner(client, auth, planner):
    """The planner's own question is not a trap: a greeting or a new request after it is
    planned again with the question in view (the old path glued it onto the first request)."""
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    planner["plans"]["Ramesh ne aata liya"] = {"kind": "action", "tool": "ask_followup",
                                               "args": {"question": "Kitne ka?", "options": []}}
    planner["plans"]["thank you"] = {"kind": "conversation", "tool": "answer", "args": {"text": "Koi baat nahi!"}}
    out = await say(client, auth, "Ramesh ne aata liya", s)
    assert out["followup"]["question"] == "Kitne ka?"
    out = await say(client, auth, "thank you", s)
    assert out["speak_text"] == "Koi baat nahi!"
    assert 'OPEN QUESTION: SpeakBook asked {"question": "Kitne ka?", "about": "Ramesh ne aata liya"}' in planner["prompts"][-1]


async def test_planner_business_insight_uses_the_books(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    said = "My sales are decreasing, what should I do?"
    planner["plans"][said] = {"kind": "question", "tool": "business_insight",
                              "args": {"question": "why are sales decreasing", "period": "month"}}
    out = await say(client, auth, said, {"id": ""})
    assert out["intent"] == "business_insight" and out["speak_text"], out
    assert "enough in the books" in out["speak_text"] or "किताब" in out["speak_text"]  # empty books: no invented trend


async def test_planner_add_task_dates_come_from_the_words(client, auth, planner):
    await onboard(client, auth, business_type="kirana")
    said = "Remind me to contact my supplier tomorrow"
    planner["plans"][said] = {"kind": "action", "tool": "add_task", "args": {"title": "Contact my supplier"},
                              "reply_language": "en"}
    out = await say(client, auth, said, {"id": ""})
    assert out["intent"] == "task_added", out
    (task,) = await tasks(client, auth)
    assert task["title"] == "Contact my supplier"
    assert task["payload"]["due"] == (now_ist().date() + timedelta(days=1)).isoformat()


async def test_planner_tool_failure_is_a_polite_answer(client, auth, planner, monkeypatch):
    await onboard(client, auth, business_type="kirana")

    async def broken(*a, **kw):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(tools, "pending_list", broken)
    planner["plans"]["kisne kitna dena hai"] = {"kind": "question", "tool": "pending_list", "args": {}}
    s = {"id": ""}
    out = await say(client, auth, "kisne kitna dena hai", s)
    assert out["intent"] == "tool_failed" and out["ok"] is False, out
    planner["plans"]["thanks"] = {"kind": "conversation", "tool": "answer", "args": {"text": "Welcome!"}}
    out = await say(client, auth, "thanks", s)  # the session survives
    assert out["speak_text"] == "Welcome!"


async def test_planner_decides_long_sentences_while_a_bill_is_open(client, auth, planner, monkeypatch):
    """A bill is open. 'Ramesh ko message bhej do ki kal dukaan jaldi khulegi' contains 'bhej do'
    but is not 'finalise the bill': the planner decides. A short 'pakka karo' still finalises."""
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await planner["seed"](client, auth, s, "aata 50 kilo aaya 40 rupaye kilo", "Ramesh ka bill: aata 5 kilo", "udhaar")
    from app.services import finale_voice
    real, calls = finale_voice.docflow.finalize, []

    async def counted(*a, **kw):
        calls.append(kw)
        return await real(*a, **kw)

    monkeypatch.setattr(finale_voice.docflow, "finalize", counted)
    out = await say(client, auth, "pakka karo", s)  # short and unambiguous: no model call needed
    assert len(calls) == 1 and not planner["prompts"] and out["document"]["status"] == "final", out

    said = "Ramesh ko message bhej do ki kal dukaan jaldi khulegi"  # the bill is still open
    planner["plans"][said] = {"kind": "action", "tool": "answer", "args": {"text": "OK"}}
    out = await say(client, auth, said, s)
    assert out["speak_text"] == "OK" and len(planner["prompts"]) == 1, out
    assert len(calls) == 1  # "bhej do" inside a longer sentence did not finalise anything


async def test_planner_stock_question_reads_stock_levels(client, auth, planner):
    """'What is the current stock?' reads quantities (it used to fall back to money totals: '₹0')."""
    await onboard(client, auth, business_type="kirana")
    s = {"id": ""}
    await planner["seed"](client, auth, s, "rice 20 kilo aaya 60 rupaye kilo")
    planner["plans"]["What is the current stock?"] = {"kind": "question", "tool": "get_stock", "args": {"item": None}}
    out = await say(client, auth, "What is the current stock?", s)
    assert out["intent"] == "stock" and "₹" not in out["speak_text"], out
    assert any(line["label"] == "rice" and line["value"].startswith("20") for line in out["card"]["lines"])
    planner["plans"]["chawal kitna bacha?"] = {"kind": "question", "tool": "get_stock", "args": {"item": "Rice"}}
    out = await say(client, auth, "chawal kitna bacha?", s)
    assert out["card"]["value"].startswith("20"), out


async def test_todo_title_drops_the_day_words():
    from app.services import assistant

    assert assistant.todo_title("Remind me to call the supplier on Monday tomorrow") == "call the supplier on Monday"
    assert assistant.todo_title("Mujhe kal bank jaana hai, yaad dila dena") == "Mujhe bank jaana hai"


# ── the agent router ──────────────────────────────────────────────────────────────────────
async def test_agent_router_sends_conversation_to_the_voice_brain():
    assert choose(AgentRequest(text="Thank you so much!")) == "operations"
    assert choose(AgentRequest(text="What can you do?")) == "operations"
    assert choose(AgentRequest(text="profit kitna hua is mahine")) == "intelligence"  # requests still route
