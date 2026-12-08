"""Reasoning Agent: multi-step ReAct over the business's books (services/react.py).

Reached from the voice planner (tool "react") and from /v1/agent with intent "reason.run" or
agent "reasoning". It only reads: stock, balances, people and the text on screen. Any reply
it drafts is returned for the owner to send.
"""

from app.agents.base import Agent, AgentContext, AgentRequest, AgentResult
from app.agents.registry import register
from app.services import react, turnctx


@register
class ReasoningAgent(Agent):
    name = "reasoning"
    title = "Reasoning Agent"
    description = "Answers requests that need several steps: reads a message, checks stock or balances, then answers and drafts a reply."
    intents = ("reason.run",)
    keywords = ("in stock", "stock hai", "available hai", "check stock", "स्टॉक है", "माल है", "शिल्लक आहे")
    priority = 2

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        c = await turnctx.load(ctx.db, ctx.biz, ctx.user_id, req.context or {"surface": "app"},
                               turnctx.scratch_session(), source=req.source or "app")
        goal = str(req.payload.get("goal") or req.text)
        out = await react.run(c, goal, req.text, ctx.lang)
        steps = (out.card or {}).get("working") or ""
        for s in steps.split(" → ") if steps else []:
            ctx.note(f"step:{s}")
        return AgentResult(self.name, "reason.run", speak_text=out.speak_text or "", ok=out.ok,
                           data={"turn": out.to_json("", out.speak_lang or ctx.lang)})
