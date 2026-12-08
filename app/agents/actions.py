"""Action & Automation Agent: turns approved recommendations into tasks and runs the actions
it is permitted to run.

Rules (PRD "Safety"):
  - Every task starts as `proposed`. Nothing runs until the owner approves it.
  - Executors only PREPARE things: message drafts with WhatsApp links, purchase-order text.
    No executor sends a message, moves money, writes ledger entries or deletes data.
  - An action not in POLICY cannot run; it stays a manual to-do.
"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.core.clock import now_ist
from app.agents.base import Agent, AgentContext, AgentRequest, AgentResult
from app.agents.intelligence import load_data
from app.agents.registry import register
from app.models import Person, Task
from app.services import tools
from app.services.numbers import fmt_money, fmt_num

# action -> what it may do. `executes`: has an executor; `sensitive`: touches customers/suppliers.
POLICY: dict[str, dict] = {
    "manual": {"executes": False, "sensitive": False, "effect": "A to-do for the owner"},
    "payment_reminders": {"executes": True, "sensitive": True,
                          "effect": "Prepares reminder messages; the owner sends each one"},
    "draft_purchase_order": {"executes": True, "sensitive": True,
                             "effect": "Prepares a purchase-order message; the owner sends it"},
}


def task_json(tk: Task) -> dict:
    pol = POLICY.get(tk.action, POLICY["manual"])
    return {"id": tk.id, "title": tk.title, "detail": tk.detail, "action": tk.action, "status": tk.status,
            "payload": tk.payload_json, "insight_key": tk.insight_key, "result": tk.result_json,
            "sensitive": pol["sensitive"], "executes": pol["executes"], "effect": pol["effect"],
            "created_at": tk.created_at.isoformat() if tk.created_at else ""}


@register
class ActionAgent(Agent):
    name = "actions"
    title = "Action & Automation Agent"
    description = "Turns approved recommendations into tasks; prepares permitted actions (never sends or pays on its own)."
    intents = ("action.create", "action.approve", "action.dismiss", "action.done", "action.list")
    keywords = ("task", "todo", "to-do", "kaam ki list", "काम की सूची", "reminder bhejo")
    priority = 1

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        intent = req.intent or "action.list"
        p = req.payload
        if intent == "action.list":
            rows = await ctx.db.execute(select(Task).where(Task.business_id == ctx.biz.id,
                                                           Task.status.in_(("proposed", "approved")))
                                        .order_by(Task.created_at.desc()))
            return AgentResult(self.name, intent, data={"tasks": [task_json(x) for x in rows.scalars()]})
        if intent == "action.create":
            action = str(p.get("action") or "manual")
            if action not in POLICY:
                action = "manual"
            title = str(p.get("title") or "").strip()[:200]
            if not title:
                return AgentResult(self.name, intent, ok=False, error="Task needs a title")
            key = str(p.get("insight_key") or "")
            if key:
                dup = await ctx.db.execute(select(Task).where(Task.business_id == ctx.biz.id, Task.insight_key == key,
                                                              Task.status.in_(("proposed", "approved"))))
                found = dup.scalars().first()
                if found:
                    return AgentResult(self.name, intent, data={"task": task_json(found)}, needs_approval=True)
            tk = Task(business_id=ctx.biz.id, title=title, detail=str(p.get("detail") or "")[:2000], action=action,
                      payload_json=dict(p.get("payload") or {}), insight_key=key)
            ctx.db.add(tk)
            await ctx.db.commit()
            return AgentResult(self.name, intent, data={"task": task_json(tk)}, needs_approval=True)
        tk = await ctx.db.get(Task, str(p.get("task_id") or ""))
        if tk is None or tk.business_id != ctx.biz.id:
            return AgentResult(self.name, intent, ok=False, error="Task not found")
        now = now_ist()
        if intent == "action.dismiss":
            tk.status, tk.decided_at = "dismissed", now
        elif intent == "action.done":
            tk.status = "done"
        elif intent == "action.approve":
            if tk.status != "proposed":
                return AgentResult(self.name, intent, ok=False, error=f"Task is {tk.status}")
            tk.status, tk.decided_at = "approved", now
            if POLICY.get(tk.action, POLICY["manual"])["executes"]:
                tk.result_json = await self.execute(ctx, tk)
        await ctx.db.commit()
        return AgentResult(self.name, intent, data={"task": task_json(tk)})

    async def execute(self, ctx: AgentContext, tk: Task) -> dict:
        if tk.action == "payment_reminders":
            return await self._reminders(ctx, tk.payload_json.get("person_ids") or [])
        if tk.action == "draft_purchase_order":
            return await self._purchase_order(ctx, tk.payload_json.get("items") or [])
        return {}

    async def _reminders(self, ctx: AgentContext, person_ids: list[str]) -> dict:
        data = await load_data(ctx)
        c = await ctx.c()
        drafts = []
        for pid in person_ids[:20]:
            person = await ctx.db.get(Person, pid)
            if person is None or person.business_id != ctx.biz.id:
                continue
            bal = round(data.balances.get(pid, 0.0), 2)
            if bal <= 0.5:
                continue  # paid up since the insight: no reminder
            lang = c.recipient_lang(person)
            text = (f"नमस्ते {person.name} जी, आपका {fmt_money(bal)} बाकी है। कृपया जल्द भुगतान करें 🙏" if lang == "hi" else
                    f"नमस्कार {person.name}, तुमचे {fmt_money(bal)} बाकी आहे. कृपया लवकर भरा 🙏" if lang == "mr" else
                    f"Namaste {person.name} ji, aapka {fmt_money(bal)} baaki hai. Kripya jaldi bhugtan karein 🙏"
                    if lang in ("hi_latn", "mr_latn") else
                    f"Hello {person.name}, {fmt_money(bal)} is due. Please pay at your convenience 🙏")
            phone = person.whatsapp or person.phone
            drafts.append({"person_id": pid, "name": person.name, "balance": bal, "text": text,
                           "whatsapp_url": tools.wa_link(phone, text) if phone else None, "share": not phone})
        return {"kind": "messages", "drafts": drafts, "sent": 0}

    async def _purchase_order(self, ctx: AgentContext, items: list[str]) -> dict:
        data = await load_data(ctx)
        lines = []
        for it in items[:30]:
            s = data.stock.get(str(it).lower())
            if s is None:
                continue
            # Two weeks of recent use, at least twice the reorder level, minus what is in stock.
            want = max(s["used_30d"] / 30 * 14, s["low"] * 2) - max(s["qty"], 0)
            if want > 0:
                lines.append({"item": it, "qty": round(want, 1), "unit": s["unit"]})
        text = ("Order:\n" + "\n".join(f"- {line['item']}: {fmt_num(line['qty'])} {line['unit']}".rstrip()
                                       for line in lines)) if lines else ""
        return {"kind": "purchase_order", "lines": lines, "text": text, "sent": 0,
                "note": "Quantities are suggestions from the last 30 days of use; edit before sending."}
