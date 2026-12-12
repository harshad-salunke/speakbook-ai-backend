"""Configurable platform: modules, dynamic sheets, configuration proposals, Business
Intelligence, tasks and the central agent endpoint.

Every route resolves the active business from auth (get_business) and passes it down, so one
business can never read or change another's sheets, rows, changes or tasks.
"""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import orchestrator, registry
from app.agents.base import AgentRequest
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business
from app.services import notebook
from app.services import sheets as sheet_svc
from app.services.sheets import http_status as sheet_status

router = APIRouter(prefix="/v1")
MAX_UPLOAD = 8 * 1024 * 1024
UPLOAD_TYPES = ("image/jpeg", "image/png", "image/webp", "application/pdf")


async def _run(db, biz, user, **kw) -> dict:
    out = await orchestrator.route(db, biz, user.id, AgentRequest(**kw))
    if not out["ok"] and out["error"] in ("Sheet not found", "Task not found", "Change not found"):
        raise HTTPException(404, out["error"])
    return out


def _lang(biz: Business) -> str:
    return (biz.languages or ["hi"])[0]


# ── agents ────────────────────────────────────────────────────────────────────────────────
class AgentIn(BaseModel):
    text: str = Field("", max_length=4000)
    intent: str = ""
    agent: str = ""
    payload: dict = {}
    session_id: str = ""
    context: dict = {}
    source: str = "app"


@router.get("/agents")
async def agents():
    return {"agents": registry.describe()}


@router.post("/agent")
async def agent(body: AgentIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                db: AsyncSession = Depends(get_db)):
    """One entry point: the central orchestrator picks the agent."""
    payload = {k: v for k, v in body.payload.items() if k != "image"}  # uploads only via /extract
    return await _run(db, biz, user, text=body.text, intent=body.intent, agent=body.agent, payload=payload,
                      session_id=body.session_id, context=body.context, source=body.source)


# ── configuration ─────────────────────────────────────────────────────────────────────────
@router.get("/platform")
async def platform(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                   db: AsyncSession = Depends(get_db)):
    out = await _run(db, biz, user, intent="config.overview")
    return {**out["data"], "agents": registry.describe()}


@router.get("/config/suggestions")
async def suggestions(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    out = await _run(db, biz, user, intent="config.recommend")
    return {"suggestions": out["proposals"]}


class ProposeIn(BaseModel):
    text: str = Field("", max_length=1000)
    # Structured alternative to text, e.g. from the sheet editor:
    # {"kind": "remove_column" | "update_column" | "delete_sheet" | "add_column" | "add_sheet", "sheet": key, ...}
    change: dict = {}


@router.post("/config/propose")
async def propose(body: ProposeIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                  db: AsyncSession = Depends(get_db)):
    if not body.text.strip() and not body.change:
        raise HTTPException(422, "Say what you want to change")
    out = await _run(db, biz, user, intent="config.propose", text=body.text, payload=body.change)
    if not out["ok"]:
        raise HTTPException(422, out["error"])
    return {"suggestions": out["proposals"]}


@router.post("/config/changes/{change_id}/{decision}")
async def decide(change_id: str, decision: str, user: CurrentUser = Depends(get_current_user),
                 biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if decision not in ("apply", "reject"):
        raise HTTPException(404, "Unknown decision")
    out = await _run(db, biz, user, intent=f"config.{decision}", payload={"change_id": change_id})
    if not out["ok"]:
        raise HTTPException(422, out["error"])
    return out["data"]


# ── sheets ────────────────────────────────────────────────────────────────────────────────
@router.get("/sheets")
async def list_sheets(biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    all_sheets = await sheet_svc.configure(db, biz)
    out = []
    for s in all_sheets:
        out.append(sheet_svc.sheet_json(s, _lang(biz), len(await sheet_svc.rows_json(db, biz, s))))
    return {"sheets": out, "modules": sheet_svc.active_modules(biz)}


@router.get("/sheets/{sheet_id}")
async def get_sheet(sheet_id: str, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    await sheet_svc.configure(db, biz)
    try:
        s = await sheet_svc.get_sheet(db, biz, sheet_id)
    except sheet_svc.SheetError as e:
        raise HTTPException(404, str(e))
    rows = await sheet_svc.rows_json(db, biz, s)
    return {"sheet": sheet_svc.sheet_json(s, _lang(biz), len(rows)), "rows": rows}


class RowIn(BaseModel):
    values: dict


async def _sheet(db, biz, sheet_id):
    try:
        return await sheet_svc.get_sheet(db, biz, sheet_id)
    except sheet_svc.SheetError as e:
        raise HTTPException(404, str(e))


@router.post("/sheets/{sheet_id}/rows")
async def add_row(sheet_id: str, body: RowIn, user: CurrentUser = Depends(get_current_user),
                  biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    s = await _sheet(db, biz, sheet_id)
    try:
        return {"row": await sheet_svc.add_row(db, biz, s, body.values, "app", user.id)}
    except sheet_svc.SheetError as e:
        raise HTTPException(sheet_status(e), str(e))


@router.put("/sheets/{sheet_id}/rows/{row_id}")
async def update_row(sheet_id: str, row_id: str, body: RowIn, biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    s = await _sheet(db, biz, sheet_id)
    try:
        return {"row": await sheet_svc.update_row(db, biz, s, row_id, body.values)}
    except sheet_svc.SheetError as e:
        raise HTTPException(sheet_status(e), str(e))


@router.delete("/sheets/{sheet_id}/rows/{row_id}")
async def delete_row(sheet_id: str, row_id: str, biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    s = await _sheet(db, biz, sheet_id)
    try:
        await sheet_svc.delete_row(db, biz, s, row_id)
    except sheet_svc.SheetError as e:
        raise HTTPException(sheet_status(e), str(e))
    return {"deleted": True}


@router.post("/sheets/suggest")
async def suggest_sheet(file: UploadFile = File(...), user: CurrentUser = Depends(get_current_user),
                        biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """A photo or PDF of earlier records -> which notebook it belongs in (the owner confirms or picks
    another), then /sheets/{id}/extract reads it into drafts. Saves nothing."""
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large (8 MB max)")
    mime = (file.content_type or "").split(";")[0].strip().lower()
    if mime not in UPLOAD_TYPES:
        raise HTTPException(415, "Send a photo (JPG, PNG, WEBP) or a PDF")
    out = await _run(db, biz, user, intent="data.route", payload={"image": (data, mime)}, source="document")
    if not out["ok"]:
        raise HTTPException(503 if out["error"] == "AI key not set" else 422, out["error"])
    return out["data"]


@router.post("/sheets/{sheet_id}/extract")
async def extract(sheet_id: str, text: str = Form(""), kind: str = Form("document"),
                  file: UploadFile | None = File(None), user: CurrentUser = Depends(get_current_user),
                  biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Text, a document photo, an invoice or any image -> draft rows to review. Saves nothing."""
    payload: dict = {"sheet_id": sheet_id}
    if file is not None:
        data = await file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "File too large (8 MB max)")
        mime = (file.content_type or "").split(";")[0].strip().lower()
        payload["image"] = (data, mime if mime in UPLOAD_TYPES else "image/jpeg")
    elif not text.strip():
        raise HTTPException(422, "Send text or a file")
    out = await _run(db, biz, user, intent="data.extract", text=text, payload=payload,
                     source=kind if kind in ("document", "invoice", "image", "voice") else "document")
    if not out["ok"]:
        raise HTTPException(503 if out["error"] == "AI key not set" else 422, out["error"])
    return out["data"]


class SaveRowsIn(BaseModel):
    rows: list[dict]
    source: str = "app"


@router.post("/sheets/{sheet_id}/rows/batch")
async def save_rows(sheet_id: str, body: SaveRowsIn, user: CurrentUser = Depends(get_current_user),
                    biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Saves drafts the owner confirmed. Each row is validated again; failures are reported per row."""
    out = await _run(db, biz, user, intent="data.save", payload={"sheet_id": sheet_id, "rows": body.rows},
                     source=body.source if body.source in ("app", "document", "invoice", "image", "voice") else "app")
    return out["data"] or {"saved": [], "errors": [{"error": out["error"]}]}


class CommandIn(BaseModel):
    text: str = Field(..., max_length=1000)


@router.post("/sheets/{sheet_id}/command")
async def notebook_command(sheet_id: str, body: CommandIn, user: CurrentUser = Depends(get_current_user),
                           biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """One spoken or typed sentence on a notebook page -> a plan the app confirms. Saves nothing:
    rows change through the row routes after the owner says yes; a structure change is saved here only as
    a pending ConfigChange (validated now and again when applied)."""
    s = await _sheet(db, biz, sheet_id)
    try:
        plan = await notebook.interpret(db, biz, s, body.text, _lang(biz))
    except sheet_svc.SheetError as e:
        raise HTTPException(422, str(e))
    if plan["action"] == "structure":
        out = await _run(db, biz, user, intent="config.propose", payload=plan.pop("change"))
        if not out["ok"]:
            raise HTTPException(422, out["error"])
        plan["suggestions"] = out["proposals"]
    elif plan["action"] == "add_row":
        # Drafts from the sentence (Data Management Agent: number guard, duplicate check). No AI and no
        # "name: value" words -> no drafts, and the app opens an empty form instead.
        out = await _run(db, biz, user, intent="data.extract", text=body.text, payload={"sheet_id": s.id},
                         source="voice")
        plan["drafts"] = [d for d in ((out.get("data") or {}).get("drafts") or []) if d.get("values")] if out["ok"] else []
    return plan


# ── business intelligence ─────────────────────────────────────────────────────────────────
@router.get("/insights")
async def insights(period: str = "month", user: CurrentUser = Depends(get_current_user),
                   biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    out = await _run(db, biz, user, intent="bi.dashboard", payload={"period": period})
    return out["data"]


@router.get("/operations/today")
async def ops_today(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    return (await _run(db, biz, user, intent="ops.today"))["data"]


# ── tasks ─────────────────────────────────────────────────────────────────────────────────
class TaskIn(BaseModel):
    title: str
    detail: str = ""
    action: str = "manual"
    payload: dict = {}
    insight_key: str = ""


@router.get("/tasks")
async def tasks(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                db: AsyncSession = Depends(get_db)):
    return (await _run(db, biz, user, intent="action.list"))["data"]


@router.post("/tasks")
async def create_task(body: TaskIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                      db: AsyncSession = Depends(get_db)):
    out = await _run(db, biz, user, intent="action.create", payload=body.model_dump())
    if not out["ok"]:
        raise HTTPException(422, out["error"])
    return out["data"]


@router.post("/tasks/{task_id}/{decision}")
async def decide_task(task_id: str, decision: str, user: CurrentUser = Depends(get_current_user),
                      biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if decision not in ("approve", "dismiss", "done"):
        raise HTTPException(404, "Unknown decision")
    out = await _run(db, biz, user, intent=f"action.{decision}", payload={"task_id": task_id})
    if not out["ok"]:
        raise HTTPException(422, out["error"])
    return out["data"]
