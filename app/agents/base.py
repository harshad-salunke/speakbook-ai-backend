"""Shared pieces for every agent: the business context they all read, the request they get
and the result they return.

Agents never query the database for another business: AgentContext is built from the business
resolved by auth (get_business) and every service call passes that business along.
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business
from app.services import sheets as sheet_svc
from app.services import turnctx


@dataclass
class AgentRequest:
    text: str = ""  # what the owner said or typed (Wispr Flow dictation lands here as text)
    intent: str = ""  # explicit intent, e.g. "bi.dashboard"; empty = let the orchestrator decide
    agent: str = ""  # explicit agent name; empty = let the orchestrator decide
    payload: dict = field(default_factory=dict)
    source: str = "app"  # app | voice | bubble | document | invoice | image
    session_id: str = ""
    context: dict = field(default_factory=dict)


@dataclass
class AgentResult:
    agent: str
    intent: str
    speak_text: str = ""
    data: dict = field(default_factory=dict)
    proposals: list[dict] = field(default_factory=list)  # changes waiting for owner approval
    needs_approval: bool = False
    ok: bool = True
    error: str = ""

    def to_json(self) -> dict:
        return {"agent": self.agent, "intent": self.intent, "speak_text": self.speak_text, "data": self.data,
                "proposals": self.proposals, "needs_approval": self.needs_approval, "ok": self.ok,
                "error": self.error}


class AgentContext:
    """One business's context, shared by all agents in a request and loaded lazily."""

    def __init__(self, db: AsyncSession, biz: Business, user_id: str):
        self.db = db
        self.biz = biz
        self.user_id = user_id
        self._c: turnctx.C | None = None
        self.trace: list[str] = []

    @property
    def lang(self) -> str:
        return (self.biz.languages or ["hi"])[0]

    @property
    def modules(self) -> list[str]:
        return sheet_svc.active_modules(self.biz)

    async def c(self, context: dict | None = None, session_id: str = "") -> turnctx.C:
        if self._c is None:
            _, session = turnctx.get_session(session_id)
            self._c = await turnctx.load(self.db, self.biz, self.user_id, context, session)
        return self._c

    async def sheets(self):
        return await sheet_svc.configure(self.db, self.biz)


class Agent:
    """Base class. A new agent sets name/intents/keywords, implements handle() and registers
    itself with @register in agents/registry.py; the orchestrator needs no change."""

    name: str = ""
    title: str = ""
    description: str = ""
    intents: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()  # lowercase words in any language that suggest this agent
    priority: int = 0  # tie-breaker when keyword scores are equal

    def score(self, req: AgentRequest) -> float:
        if req.intent and req.intent in self.intents:
            return 100.0
        low = (req.text or "").lower()
        return float(sum(1 for k in self.keywords if k in low))

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:  # pragma: no cover
        raise NotImplementedError

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description, "intents": list(self.intents)}
