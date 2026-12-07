"""Business Operations Agent: understands and supports the business's day-to-day workflows.

Two jobs:
  ops.today - a checklist for today built from the active modules' workflows
  ops.voice - everything else the owner says: handed to the existing voice brain
              (rules first, Gemini tools when unsure), so logging, questions, bills, replies
              and skills keep working exactly as before.
"""

from app.agents.base import Agent, AgentContext, AgentRequest, AgentResult
from app.agents.intelligence import load_data
from app.agents.registry import register
from app.services import catalog, home, orchestrator
from app.services.numbers import fmt_money
from app.services.personas import t, title_in


@register
class OperationsAgent(Agent):
    name = "operations"
    title = "Business Operations Agent"
    description = "Runs business-specific workflows (dues, reorders, expiry, appointments, deliveries) and the voice brain for everyday logging and questions."
    intents = ("ops.today", "ops.voice")
    keywords = ()  # the default route
    priority = 0

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        if req.intent == "ops.today":
            items = await self.today(ctx)
            return AgentResult(self.name, "ops.today", data={"items": items},
                               speak_text=" · ".join(i["title"] for i in items[:3]))
        out = await orchestrator.handle_turn(ctx.db, ctx.biz, ctx.user_id,
                                             {"transcript": req.text, "session_id": req.session_id,
                                              "context": req.context or {"surface": "app"}, "action": "", "value": ""})
        return AgentResult(self.name, "ops.voice", speak_text=out.get("speak_text") or "", data={"turn": out})

    async def today(self, ctx: AgentContext) -> list[dict]:
        L = ctx.lang
        workflows = {w for m in ctx.modules for w in catalog.MODULES.get(m, {}).get("workflows", [])}
        data = await load_data(ctx)
        items: list[dict] = []
        if "collect_dues" in workflows:
            owed = sorted(((p, v) for p, v in data.balances.items() if v > 0.5), key=lambda kv: -kv[1])[:3]
            if owed:
                items.append({"key": "collect_dues", "icon": "account_balance_wallet",
                              "title": title_in(t("Collect dues", "बाकी वसूलें", "बाकी वसूल करा"), L),
                              "detail": ", ".join(f"{data.people.get(p, '?')} {fmt_money(v)}" for p, v in owed)})
        if "reorder_low_stock" in workflows:
            low = [k for k, v in data.stock.items() if v["qty"] <= v["low"]]
            if low:
                items.append({"key": "reorder", "icon": "inventory_2",
                              "title": title_in(t("Reorder stock", "सामान मँगाएँ", "माल मागवा"), L),
                              "detail": ", ".join(low[:5])})
        if "clear_expiring" in workflows:
            soon = [e["label"] for e in data.expiry if (e["expiry_date"] - data.today).days <= 15]
            if soon:
                items.append({"key": "expiring", "icon": "event_busy",
                              "title": title_in(t("Clear expiring items", "एक्सपायर होने वाला सामान निकालें", "मुदत संपणारा माल काढा"), L),
                              "detail": ", ".join(soon[:5])})
        if "todays_appointments" in workflows:
            n = sum(1 for a in data.appointments if a["date"] == data.today and a["status"] == "booked")
            if n:
                items.append({"key": "appointments", "icon": "event",
                              "title": title_in(t("Appointments today", "आज के अपॉइंटमेंट", "आजच्या अपॉइंटमेंट"), L),
                              "detail": str(n)})
        if "deliveries_due" in workflows:
            b = await home.briefing(await ctx.c())
            for line in b["lines"][:2]:
                items.append({"key": "briefing", "icon": "local_shipping", "title": line, "detail": ""})
        return items
