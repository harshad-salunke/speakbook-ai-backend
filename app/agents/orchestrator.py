"""Central orchestrator: routes each request to one agent and coordinates follow-on work.

Routing order:
  1. explicit `agent` on the request
  2. explicit `intent` owned by an agent
  3. keyword score over the owner's words (any language); ties broken by agent priority
  4. default: Business Operations Agent, which runs the existing voice brain

Coordination: after a configuration change is applied, the BI layer is refreshed by the next
dashboard request (it reads live data), and when the BI agent returns recommendations the
caller can hand them to the Action agent via intent "action.create".
"""

import logging
import time

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import registry
from app.agents.base import AgentContext, AgentRequest, AgentResult
from app.models import Business
from app.services import rules

log = logging.getLogger("speakbook")
DEFAULT_AGENT = "operations"


def choose(req: AgentRequest) -> str:
    return choose_with_reason(req)[0]


def choose_with_reason(req: AgentRequest) -> tuple[str, str]:
    if req.agent and registry.get(req.agent):
        return req.agent, "explicit agent"
    if req.intent:
        for a in registry.AGENTS.values():
            if req.intent in a.intents:
                return a.name, f"intent {req.intent}"
    # Conversation ("thanks!", "what can you do?") goes to the voice brain, which talks back;
    # a keyword inside it must not open the dashboard or the task list.
    if req.text and (rules.is_pure_small_talk(req.text) or rules.asks_for_help(req.text)):
        return DEFAULT_AGENT, "conversation"
    scored = sorted(((a.score(req), a.priority, a.name) for a in registry.AGENTS.values()), reverse=True)
    if scored and scored[0][0] > 0:
        return scored[0][2], f"keywords score {scored[0][0]:g}"
    return DEFAULT_AGENT, "default"


async def route(db: AsyncSession, biz: Business, user_id: str, req: AgentRequest) -> dict:
    ctx = AgentContext(db, biz, user_id)
    name, why = choose_with_reason(req)
    ctx.note(f"route:{name} ({why})")
    agent = registry.get(name)
    started = time.perf_counter()
    try:
        result = await agent.handle(ctx, req)
    except Exception:
        log.exception("agent %s failed", name)
        result = AgentResult(name, req.intent, ok=False, error="Something went wrong")
    ctx.note(f"done:{result.intent or '-'} ok={result.ok}")
    out = result.to_json()
    out["routed_to"] = name
    out["trace"] = ctx.trace
    out["ms"] = round((time.perf_counter() - started) * 1000)
    return out
