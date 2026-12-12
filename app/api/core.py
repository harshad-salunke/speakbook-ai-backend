"""Health, languages, onboarding, business profile, Home, briefing, spoken answers (TTS).

Speech-to-text happens on the phone; the backend only ever receives text."""

import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import (Business, ConfigChange, Conversation, Document, Entry, Import, Person, Register, Sheet,
                        SheetRow, Skill, Task, VoiceSession)
from app.services import ai, documents, gemini, home, onboarding, profiles, tts, turnctx
from app.services.lang import all_packs, suggest_for_state
from app.services.personas import BUSINESS_TYPES, PERSONAS, title_in

settings = get_settings()
log = logging.getLogger("speakbook")
router = APIRouter(prefix="/v1")


@router.get("/health")
async def health(deep: bool = False, db: AsyncSession = Depends(get_db)):
    db_ok = True
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "ai": "on" if settings.ai_enabled else "AI key not set",
            "db": db_ok, "pdf": _pdf_available(), "build": "brain-2026-12-08",
            "planner": "ai" if settings.ai_enabled else "rules", "tts": f"{settings.tts_provider}:{settings.gemini_tts_model}",
            **(await _deep_check() if deep else {})}


async def _deep_check() -> dict:
    """/v1/health?deep=1: one tiny real call to the planner model and the voice model, so a
    wrong key / model / voice on the server shows up here instead of as silent rule fallbacks."""
    out: dict = {"models": {"planner": settings.gemini_model_primary, "fallback": settings.gemini_model_fallback,
                            "tts": settings.gemini_tts_model, "voice": settings.gemini_tts_voice}}
    try:
        await gemini.text("Reply with OK.", "ping", max_tokens=8)
        out["planner_check"] = "ok"
    except gemini.GeminiError as e:
        out["planner_check"] = f"FAILED {e}"
    try:
        await tts.synthesize_wav("OK")
        out["tts_check"] = "ok"
    except tts.TtsError as e:
        out["tts_check"] = f"FAILED {e}"
    return out


def _pdf_available() -> bool:
    return documents._WeasyHTML is not None


@router.get("/languages")
async def languages(state: str = ""):
    return {"languages": all_packs(), "suggested_order": suggest_for_state(state)}


class UiPackIn(BaseModel):
    strings: dict[str, str]


@router.post("/language-packs/{code}")
async def language_pack(code: str, body: UiPackIn):
    """UI strings for a language the app does not ship: translated once from English, cached."""
    folder = Path(settings.storage_dir) / "lang"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{code}.json"
    cached: dict = json.loads(path.read_text("utf-8")) if path.exists() else {}
    missing = {k: v for k, v in body.strings.items() if k not in cached}
    if missing:
        try:
            for chunk_start in range(0, len(missing), 120):
                chunk = dict(list(missing.items())[chunk_start:chunk_start + 120])
                cached.update(await ai.translate_ui(chunk, code))
                # Saved after every chunk: the first full pack takes a while, and if the phone gives up
                # waiting, its retry continues from here instead of starting over.
                path.write_text(json.dumps(cached, ensure_ascii=False, indent=1), "utf-8")
        except gemini.AiKeyNotSet:
            raise HTTPException(503, "AI key not set")
        except gemini.GeminiError:
            raise HTTPException(502, "Translation unavailable")
    return {"code": code, "strings": {k: cached.get(k, v) for k, v in body.strings.items()}}


@router.get("/business-types")
async def business_types():
    """Every business type; the 4 focus types (full features) come first."""
    return {"types": profiles.business_types_json()}


# ── onboarding ────────────────────────────────────────────────────────────────────────────
class ParseIn(BaseModel):
    field: str
    text: str


@router.post("/onboard/parse")
async def onboard_parse(body: ParseIn, _: CurrentUser = Depends(get_current_user)):
    return await onboarding.parse_step(body.field, body.text)


class OnboardIn(BaseModel):
    owner_name: str = ""
    business_type: str = ""
    business_name: str = ""
    custom_text: str = ""
    daily_words: str = ""
    city: str = ""
    district: str = ""
    state: str = ""
    languages: list[str] = ["hi"]
    phone: str = ""
    upi_id: str = ""
    text: str = ""  # a single spoken answer, e.g. "Main kirana dukaan chalata hoon, Sai General Store"
    modules: list[str] = []  # U2: modules the owner turned on at setup, on top of the type's essential ones


@router.post("/onboard")
async def onboard(body: OnboardIn, user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    data = body.model_dump()
    if body.text and not body.business_type:
        data.update({k: v for k, v in (await onboarding.parse_step("business", body.text)).items() if v})
        data["custom_text"] = data.get("custom_text") or body.text
    biz = await onboarding.create_business(db, user.id, data)
    return {"business": home.business_json(biz)}


# ── business ──────────────────────────────────────────────────────────────────────────────
@router.get("/businesses")
async def businesses(user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(Business).where(Business.owner_id == user.id)
                             .order_by(Business.created_at.desc()))).scalars()
    return {"businesses": [home.business_json(b) for b in rows]}


@router.get("/config")
async def business_config(lang: str = "", biz: Business = Depends(get_business)):
    """The resolved business configuration (PLAN U1): modules, capabilities, terms in the owner's
    language (or `lang`, any of the 23), nav, documents, KPI lens, and `version` for app caching."""
    from app.services import config

    codes = {p["code"] for p in all_packs()}
    if lang and lang not in codes:
        raise HTTPException(422, "Unknown language")
    return config.config_json(config.resolve(biz), lang or None)


@router.get("/business")
async def get_biz(biz: Business = Depends(get_business)):
    return {"business": home.business_json(biz)}


class BusinessPatch(BaseModel):
    name: str | None = None
    owner_name: str | None = None
    languages: list[str] | None = None
    city: str | None = None
    district: str | None = None
    state: str | None = None
    phone: str | None = None
    upi_id: str | None = None
    briefing_time: str | None = None


@router.put("/business")
async def update_biz(body: BusinessPatch, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(biz, k, v)
    if body.languages:
        for reg in (await db.execute(select(Register).where(Register.business_id == biz.id))).scalars():
            reg.title = title_in((reg.fields_json or {}).get("title") or reg.title, body.languages[0])
    await db.commit()
    return {"business": home.business_json(biz)}


@router.delete("/business")
async def delete_biz(biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """Privacy: delete everything for this business, including generated document files."""
    paths = (await db.execute(select(Document.storage_path).where(Document.business_id == biz.id))).scalars().all()
    files_removed = await documents.remove(list(paths))
    from app.models import (BusinessSchemeStatus, Insight, Item, Notification, PaymentInbox, Purchase, PurchaseLine,
                            Reminder, Scan, Site, StockMovement)
    scan_paths = (await db.execute(select(Scan.storage_path).where(Scan.business_id == biz.id))).scalars().all()
    files_removed += await documents.remove(list(scan_paths))
    for model in (PurchaseLine, Purchase, StockMovement, Item, Site, Scan, Insight, BusinessSchemeStatus, PaymentInbox,
                  Reminder, Notification, SheetRow, Sheet, ConfigChange, Task, Entry, Conversation, Document, Import,
                  Skill, Person, Register, VoiceSession):
        await db.execute(delete(model).where(model.business_id == biz.id))
    await db.delete(biz)
    await db.commit()
    return {"deleted": True, "files_removed": files_removed}


class RegisterPatch(BaseModel):
    settings: dict | None = None
    title: str | None = None


@router.put("/registers/{reg_id}")
async def update_register(reg_id: str, body: RegisterPatch, biz: Business = Depends(get_business),
                          db: AsyncSession = Depends(get_db)):
    reg = await db.get(Register, reg_id)
    if reg is None or reg.business_id != biz.id:
        raise HTTPException(404, "Register not found")
    if body.settings is not None:
        reg.settings_json = {**(reg.settings_json or {}), **body.settings}
    if body.title:
        reg.title = body.title
    await db.commit()
    return {"id": reg.id, "settings": reg.settings_json, "title": reg.title}


# ── home + briefing ───────────────────────────────────────────────────────────────────────
@router.get("/home")
async def home_data(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                    db: AsyncSession = Depends(get_db)):
    session = turnctx.scratch_session()
    c = await turnctx.load(db, biz, user.id, None, session)
    from app.services import store

    recent = await store.entries(db, biz.id, limit=5)
    # Business Intelligence strip on Home: top KPIs + insights, numbers from the analytics engine.
    from app.agents import orchestrator as agents
    from app.agents.base import AgentRequest
    preview = await agents.route(db, biz, user.id, AgentRequest(intent="bi.preview", payload={"period": "week"}))
    return {
        "intelligence": preview["data"] if preview["ok"] else None,
        "business": home.business_json(biz),
        "cards": await home.register_cards(c),
        "ledger": await home.ledger_totals(c),
        "briefing": await home.briefing(c),
        "trade": await home.trade_widgets(c),
        "recent": [store.entry_json(e, c.reg_models.get(e.register_id), c.person_by_id(e.person_id)) for e in recent],
        "quick_questions": [{"label": title_in(q["label"], c.lang), "query": q["query"]}
                            for q in (biz.profile_json or {}).get("quick_questions", [])],
        "examples": ((biz.profile_json or {}).get("examples") or {}).get(c.lang)
        or ((biz.profile_json or {}).get("examples") or {}).get("hi") or [],
        "ai": settings.ai_enabled,
        "voice": {"provider": "cloud" if settings.tts_provider == "cloud" and settings.ai_enabled else "device",
                  "name": settings.gemini_tts_voice},
    }


@router.get("/briefing")
async def get_briefing(audio: bool = False, user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    session = turnctx.scratch_session()
    c = await turnctx.load(db, biz, user.id, None, session)
    b = await home.briefing(c)
    if c.lang not in ("hi", "mr", "en"):
        b["text"] = await ai.localize(b["text"], c.lang)
    if audio:
        try:
            wav = await tts.synthesize_wav(b["text"])
            return Response(wav, media_type="audio/wav")
        except tts.TtsError as e:
            raise HTTPException(503, str(e))
    return b


# ── voice: cloud fallbacks ────────────────────────────────────────────────────────────────
class TtsIn(BaseModel):
    text: str
    lang: str = "hi"


@router.post("/tts")
async def speak(body: TtsIn, _: CurrentUser = Depends(get_current_user)):
    """Cloud Indian-language voice for phones without a built-in voice for this language."""
    try:
        return Response(await tts.synthesize_wav(body.text), media_type="audio/wav")
    except tts.TtsError as e:
        raise HTTPException(503, str(e))
