"""Agent registry. Agents register themselves on import; the orchestrator routes among
whatever is registered, so adding an agent is one new module plus one import in __init__."""

from app.agents.base import Agent

AGENTS: dict[str, Agent] = {}


def register(cls: type[Agent]) -> type[Agent]:
    agent = cls()
    if not agent.name or agent.name in AGENTS:
        raise ValueError(f"agent name missing or duplicate: {agent.name!r}")
    AGENTS[agent.name] = agent
    return cls


def get(name: str) -> Agent | None:
    return AGENTS.get(name)


def describe() -> list[dict]:
    return [a.describe() for a in AGENTS.values()]
