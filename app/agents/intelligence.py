"""Business Intelligence Agent: analyses data across every configured register and sheet and
returns KPIs, trends, comparisons, forecasts, insights and recommendations.

All numbers come from services/analytics.py. With AI on, Gemini may phrase a short summary
from the already-computed insights; it is told to copy numbers, and the deterministic summary is
used whenever AI is off or fails.
"""

import json
import re
from datetime import date, timedelta

from app.agents.base import Agent, AgentContext, AgentRequest, AgentResult
from app.agents.registry import register
from app.core.config import get_settings
from app.services import analytics, calc, catalog, gemini, guardian, inventory, store
from app.services import sheets as sheet_svc
from app.services.calc import IST

settings = get_settings()


async def load_data(ctx: AgentContext) -> analytics.Data:
    c = await ctx.c()
    today = calc.now_ist().date()
    entries = [store.as_dict(e) for e in await store.entries(ctx.db, ctx.biz.id)]
    flows = analytics.flows_from_entries(c.regs, entries)
    ledger_ids = {r.id for r in c.kinds("ledger")}
    balances: dict[str, float] = {}
    for e in entries:
        if e["person_id"] and e["register_id"] in ledger_ids:
            balances[e["person_id"]] = balances.get(e["person_id"], 0.0) + e["delta"]
    last_paid: dict[str, date] = {}
    first_credit: dict[str, date] = {}
    for f in flows:
        if not f.person_id:
            continue
        if f.kind == "in":
            last_paid[f.person_id] = max(last_paid.get(f.person_id, f.day), f.day)
        elif f.kind == "credit":
            first_credit[f.person_id] = min(first_credit.get(f.person_id, f.day), f.day)

    # stock: levels from quantity registers, consumption = negative quantities in the last 30 days
    all_sheets = await ctx.sheets()
    products = next((s for s in all_sheets if s.key == "products"), None)
    reorder: dict[str, float] = {}
    if products:
        for r in await sheet_svc.table_rows(ctx.db, products):
            v = r.values_json or {}
            if v.get("name") and v.get("reorder_level") is not None:
                reorder[str(v["name"]).strip().lower()] = float(v["reorder_level"])
    stock: dict[str, dict] = {}
    since = today - timedelta(days=29)
    for reg in c.kinds("quantity"):
        if reg.spec.get("daily"):
            continue
        rows = [e for e in entries if e["register_id"] == reg.id]
        low_default = float(reg.spec.get("low_stock") or 5)
        for item, lv in calc.stock_levels(rows).items():
            used = sum(-float((e["values"] or {}).get("qty") or 0) for e in rows
                       if str((e["values"] or {}).get("item") or "").strip().lower() == item
                       and not (e["values"] or {}).get("set") and float((e["values"] or {}).get("qty") or 0) < 0
                       and e["occurred_at"].astimezone(IST).date() >= since)
            stock[item] = {"qty": lv["qty"], "unit": lv["unit"], "low": reorder.get(item, low_default), "used_30d": used}

    expiry: list[dict] = []
    appts: list[dict] = []
    for s in all_sheets:
        if s.key == "expiry":
            for r in await sheet_svc.rows_json(ctx.db, ctx.biz, s):
                v = r["values"]
                try:
                    d = date.fromisoformat(str(v.get("expiry_date")))
                except ValueError:
                    continue
                expiry.append({"label": r["display"].get("product") or str(v.get("batch") or ""), "qty": v.get("qty"),
                               "expiry_date": d})
        elif s.key == "appointments":
            for r in await sheet_svc.rows_json(ctx.db, ctx.biz, s):
                try:
                    appts.append({"date": date.fromisoformat(str(r["values"].get("date"))),
                                  "status": r["values"].get("status") or "booked"})
                except ValueError:
                    continue
    def day(e: dict) -> date:
        return e["occurred_at"].astimezone(IST).date()

    def num(v) -> float:
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    litres = []
    collections: list[dict] = []
    for reg in c.kinds("collection"):
        for e in entries:
            if e["register_id"] == reg.id:
                v = e["values"] or {}
                litres.append((day(e), num(v.get("litres"))))
                collections.append({"day": day(e), "litres": num(v.get("litres")), "fat": num(v.get("fat")),
                                    "amount": num(e["amount"]), "person_id": e["person_id"]})
    suppliers = {x["person_id"] for x in collections if x["person_id"]}
    supplier_paid: dict[str, float] = {}
    for f in flows:
        if f.kind == "out" and f.person_id in suppliers:
            supplier_paid[f.person_id] = supplier_paid.get(f.person_id, 0.0) + f.amount

    attendance: list[dict] = []
    for reg in c.kinds("attendance"):
        attendance += [{"day": day(e), "status": (e["values"] or {}).get("status") or "present",
                        "count": num((e["values"] or {}).get("count")), "person_id": e["person_id"]}
                       for e in entries if e["register_id"] == reg.id]
    orders: list[dict] = []
    for reg in c.kinds("order"):
        for e in entries:
            if e["register_id"] == reg.id:
                v = e["values"] or {}
                orders.append({"day": day(e), "due": analytics.order_due(day(e), v.get("due")),
                               "status": v.get("status") or "pending", "person_id": e["person_id"],
                               "item": str(v.get("item") or "")})
    return analytics.Data(today=today, flows=flows, balances=balances, people={p.id: p.name for p in c.people},
                          last_paid=last_paid, first_credit=first_credit, stock=stock, expiry=expiry,
                          appointments=appts, litres=litres, has_expenses=bool(c.reg("expenses")),
                          entry_count=len(entries) + sum(1 for _ in expiry) + len(appts),
                          attendance=attendance, orders=orders, collections=collections,
                          supplier_paid=supplier_paid,
                          last_entry=max((day(e) for e in entries), default=None),
                          entry_days={day(e) for e in entries})


def plain_summary(result: dict) -> str:
    top = [i for i in result["insights"] if i["severity"] in ("critical", "warning", "opportunity", "good")][:3]
    if not top:
        top = result["insights"][:1]
    if not top:  # data but nothing unusual: say the headline numbers
        return " · ".join(f"{k['label']} {k['display']}" for k in result["kpis"][:3])
    return " ".join(f"{i['title']}: {i['detail']}" for i in top)


@register
class IntelligenceAgent(Agent):
    name = "intelligence"
    title = "Business Intelligence Agent"
    description = "Finds trends, risks, opportunities and operational issues across all business data; builds the dashboard."
    intents = ("bi.dashboard", "bi.ask", "bi.preview", "bi.guardian")
    keywords = ("insight", "analysis", "trend", "kaisa chal", "kaise chal", "business kaisa", "suggestion", "sujhav",
                "salah", "सुझाव", "सलाह", "कैसा चल", "forecast", "anuman", "अनुमान", "growth", "profit", "munafa", "मुनाफ़ा",
                "मुनाफा", "report card", "health", "guardian", "recommend", "recommendation", "kya karu",
                "kya karun", "क्या करूँ", "काय करू")
    priority = 3

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        intent = req.intent or "bi.ask"
        period = str(req.payload.get("period") or "month")
        if period not in analytics.PERIODS:
            period = "month"
        data = await load_data(ctx)
        if intent == "bi.guardian" or (intent == "bi.ask" and guardian_words(req.text)):
            return await self._guardian(ctx, data, intent)
        result = analytics.analyze(data, period, ctx.lang, ctx.modules, catalog.insight_lens(ctx.biz.persona))
        summary = plain_summary(result)
        if intent in ("bi.dashboard", "bi.ask") and req.payload.get("ai_summary", True) and settings.ai_enabled \
                and result["has_data"]:
            summary = await self._ai_summary(ctx, result) or summary
        result["summary"] = summary
        if intent == "bi.preview":
            result = {"kpis": result["kpis"][:4], "insights": result["insights"][:3], "health": result["health"],
                      "trend": result["trend"], "summary": summary, "has_data": result["has_data"],
                      "earns": result["earns"]}
        return AgentResult(self.name, intent, speak_text=summary, data=result)

    async def _ai_summary(self, ctx: AgentContext, result: dict) -> str:
        system = ("You are a business advisor for a small Indian shop owner. Write 2 short sentences in the owner's "
                  "language: what matters most and what to do next. Use ONLY the numbers given, copied exactly. "
                  "No greetings.")
        facts = {"kpis": [{k: v for k, v in x.items() if k in ("label", "display", "change_pct")} for x in result["kpis"]],
                 "insights": [{"title": i["title"], "detail": i["detail"]} for i in result["insights"][:5]],
                 "language": ctx.lang}
        try:
            return (await gemini.text(system, json.dumps(facts, ensure_ascii=False), max_tokens=220)).strip()
        except gemini.GeminiError:
            return ""

    async def _guardian(self, ctx: AgentContext, data: analytics.Data, intent: str) -> AgentResult:
        bi = analytics.analyze(data, "month", ctx.lang, ctx.modules, catalog.insight_lens(ctx.biz.persona))
        stock = await inventory.items(await ctx.c())
        result = guardian.assess(data, bi, stock, ctx.lang)
        result["ai_summary"] = False
        if settings.ai_enabled and result["score"] is not None:
            text = await self._guardian_summary(ctx, result)
            if text:
                result["summary"], result["ai_summary"] = text, True
        return AgentResult(self.name, intent, speak_text=result["summary"], data=result)

    async def _guardian_summary(self, ctx: AgentContext, result: dict) -> str:
        """Two short sentences from the computed results. Any number not in the facts → dropped."""
        facts = {"score": result["score"], "label": result["label"],
                 "pillars": [{k: p[k] for k in ("label", "score", "reason")} for p in result["pillars"]],
                 "next_steps": [{"title": r["title"], "detail": r["detail"]} for r in result["recommendations"][:4]],
                 "language": ctx.lang}
        system = ("You are the business health guardian of a small Indian shop. In the owner's language write two "
                  "short sentences: how the business is doing and the single most useful next step. Use ONLY the "
                  "numbers given, copied exactly. No greetings.")
        raw = json.dumps(facts, ensure_ascii=False)
        try:
            text = (await gemini.text(system, raw, max_tokens=200)).strip()
        except gemini.GeminiError:
            return ""
        nums = re.findall(r"\d[\d,]*(?:\.\d+)?", text)
        if any(n not in raw and n.replace(",", "") not in raw for n in nums):
            return ""
        return text


def guardian_words(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in ("guardian", "health", "recommend", "kya karu", "kya karun", "क्या करूँ", "काय करू",
                                  "sehat", "सेहत"))
