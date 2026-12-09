"""Skills: library, custom skills made by voice, the 5 bubble pins, run and test."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business, Skill
from app.services import ai, gemini, orchestrator, skills_engine, turnctx
from app.services.onboarding import system_skill
from app.services.personas import SKILLS, SPEAKY_KEY, title_in

log = logging.getLogger("speakbook")
router = APIRouter(prefix="/v1")
MAX_PINS = 5  # the owner's own pins; Speaky (system, slot 1) is extra and always there
PIN_LIMIT_MSG = "5 skills tak pin ho sakti hain"
SYSTEM_LOCKED_MSG = "Ye skill hamesha bubble mein rahega"


def is_system(s: Skill) -> bool:
    return bool(s.is_system) or s.key == SPEAKY_KEY


def skill_json(s: Skill, lang: str) -> dict:
    r = s.recipe_json or {}
    return {"id": s.id, "key": s.key, "name": title_in(r.get("names") or s.name, lang), "icon": s.icon,
            "triggers": s.triggers, "pinned_slot": s.pinned_slot, "output": r.get("output", "speak"),
            "description": title_in(r.get("description") or "", lang) if r.get("description") else "",
            "custom": not r.get("library"), "needs_voice": r.get("handler") in ("write_reply",) or bool(r.get("needs_voice")),
            "sample": r.get("sample", ""), "recipe": r, "system": is_system(s),
            "route": r.get("route") or ""}


async def _set_slots(db: AsyncSession, slots: dict[Skill, int | None]) -> None:
    """Move skills to new bubble slots. Two steps (clear, then set) because the database allows
    only one skill per slot and saves row by row: moving 1→2 while 2→3 is still pending would
    clash for a moment and the whole save would fail (ux_skills_pin)."""
    for s in slots:
        s.pinned_slot = None
    await db.flush()
    for s, slot in slots.items():
        s.pinned_slot = slot
    await db.flush()


async def _load(db: AsyncSession, biz: Business) -> list[Skill]:
    return list((await db.execute(select(Skill).where(Skill.business_id == biz.id)
                                  .order_by(Skill.created_at))).scalars())


async def _skills(db: AsyncSession, biz: Business) -> list[Skill]:
    """The business's skills, with Speaky put in slot 1 first if needed. If that repair is
    refused by the database (e.g. an old pin-slot check), the skills are still returned as
    they are, so the Skills screen never breaks over the bubble order."""
    try:
        return await _ensure_speaky(db, biz, await _load(db, biz))
    except IntegrityError:
        await db.rollback()
        if biz in db:  # a rollback expires every loaded row; reload before reading biz again
            await db.refresh(biz)
        log.warning("could not move Speaky to bubble slot 1; returning skills unchanged", exc_info=True)
        return await _load(db, biz)


async def _ensure_speaky(db: AsyncSession, biz: Business, rows: list[Skill]) -> list[Skill]:
    # Speaky is pinned to slot 1 for every business, also ones made before it existed.
    speaky = next((s for s in rows if s.key == SPEAKY_KEY), None)
    if speaky is None:
        # Older business: the owner's pins move down one slot to make room in slot 1.
        own = sorted([s for s in rows if s.pinned_slot], key=lambda s: s.pinned_slot)
        await _set_slots(db, {s: i + 2 for i, s in enumerate(own[:MAX_PINS])} |
                         {s: None for s in own[MAX_PINS:]})
        speaky = system_skill(biz.id, (biz.languages or ["hi"])[0])
        db.add(speaky)
        rows.insert(0, speaky)
        await db.commit()
    elif speaky.pinned_slot != 1 or not speaky.is_system:
        holder = next((s for s in rows if s.pinned_slot == 1 and s is not speaky), None)
        own = sorted([s for s in rows if s.pinned_slot and s is not speaky], key=lambda s: s.pinned_slot)
        if holder is not None:
            await _set_slots(db, {s: i + 2 for i, s in enumerate(own[:MAX_PINS])} |
                             {s: None for s in own[MAX_PINS:]} | {speaky: 1})
        else:
            await _set_slots(db, {speaky: 1})
        speaky.is_system = 1
        await db.commit()
    return rows


@router.get("/skills")
async def list_skills(biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    lang = (biz.languages or ["hi"])[0]
    rows = await _skills(db, biz)
    have = {s.key for s in rows}
    pinned = sorted([s for s in rows if s.pinned_slot], key=lambda s: s.pinned_slot)
    catalog = [{"key": k, "name": title_in(v["name"], lang), "icon": v["icon"],
                "description": title_in(v["description"], lang)} for k, v in SKILLS.items() if k not in have]
    return {"pinned": [skill_json(s, lang) for s in pinned],
            "library": [skill_json(s, lang) for s in rows if (s.recipe_json or {}).get("library")],
            "mine": [skill_json(s, lang) for s in rows if not (s.recipe_json or {}).get("library")],
            "catalog": catalog, "max_pins": MAX_PINS}


class AddLibrary(BaseModel):
    key: str


@router.post("/skills/library")
async def add_library_skill(body: AddLibrary, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    s = SKILLS.get(body.key)
    if not s:
        raise HTTPException(404, "Unknown skill")
    lang = (biz.languages or ["hi"])[0]
    row = Skill(business_id=biz.id, key=body.key, name=title_in(s["name"], lang), icon=s["icon"], triggers=s["triggers"],
                recipe_json={**s["recipe"], "description": s["description"], "names": s["name"], "library": True})
    db.add(row)
    await db.commit()
    return skill_json(row, lang)


class PinsIn(BaseModel):
    skill_ids: list[str]


@router.put("/skills/pins")
async def set_pins(body: PinsIn, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    rows = await _skills(db, biz)
    by_id = {s.id: s for s in rows}
    own = [sid for sid in body.skill_ids if sid in by_id and not is_system(by_id[sid])]
    if len(own) > MAX_PINS:
        return JSONResponse({"detail": PIN_LIMIT_MSG, "max_pins": MAX_PINS}, status_code=409)
    await _set_slots(db, {s: (1 if is_system(s) else None) for s in rows} |
                     {by_id[sid]: i + 2 for i, sid in enumerate(own)})
    await db.commit()
    lang = (biz.languages or ["hi"])[0]
    pinned = sorted([s for s in rows if s.pinned_slot], key=lambda s: s.pinned_slot)
    return {"pinned": [skill_json(s, lang) for s in pinned]}


class DraftIn(BaseModel):
    text: str


@router.post("/skills/draft")
async def draft(body: DraftIn, biz: Business = Depends(get_business)):
    """'Jab main order confirm dabaun, customer ko likho ki order mil gaya…' → recipe preview."""
    lang = (biz.languages or ["hi"])[0]
    try:
        d = await ai.draft_skill(body.text, lang)
    except gemini.AiKeyNotSet:
        raise HTTPException(503, "AI key not set")
    except gemini.GeminiError:
        raise HTTPException(502, "Could not draft the skill, try again")
    return {"name": d.get("name"), "icon": d.get("icon") or "bolt", "triggers": d.get("triggers") or [],
            "output": d.get("output") if d.get("output") in ("type", "speak") else "type",
            "prompt": d.get("prompt") or body.text, "sample": d.get("sample") or "", "description": body.text}


class SkillIn(BaseModel):
    name: str
    icon: str = "bolt"
    triggers: list[str] = []
    output: str = "type"
    prompt: str
    sample: str = ""
    description: str = ""
    pin: bool = False


@router.post("/skills")
async def create_skill(body: SkillIn, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    rows = await _skills(db, biz)
    slot = None
    if body.pin:
        used = {s.pinned_slot for s in rows if s.pinned_slot and not is_system(s)}
        if len(used) >= MAX_PINS:
            return JSONResponse({"detail": PIN_LIMIT_MSG, "max_pins": MAX_PINS}, status_code=409)
        slot = next(i for i in range(2, MAX_PINS + 2) if i not in used)
    key = "custom_" + "".join(ch for ch in body.name.lower() if ch.isalnum())[:30]
    s = Skill(business_id=biz.id, key=key, name=body.name, icon=body.icon, triggers=body.triggers or [body.name.lower()],
              recipe_json={"handler": "", "prompt": body.prompt, "output": body.output, "sample": body.sample,
                           "description": body.description, "inputs": ["text_box", "selected_text", "clipboard",
                                                                       "chat_name"], "library": False},
              pinned_slot=slot)
    db.add(s)
    await db.commit()
    return skill_json(s, (biz.languages or ["hi"])[0])


@router.put("/skills/{skill_id}")
async def edit_skill(skill_id: str, body: SkillIn, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    s = await db.get(Skill, skill_id)
    if s is None or s.business_id != biz.id:
        raise HTTPException(404, "Skill not found")
    if is_system(s):
        return JSONResponse({"detail": SYSTEM_LOCKED_MSG, "system": True}, status_code=409)
    s.name, s.icon, s.triggers = body.name, body.icon, body.triggers or s.triggers
    s.recipe_json = {**(s.recipe_json or {}), "prompt": body.prompt, "output": body.output, "sample": body.sample,
                     "description": body.description or (s.recipe_json or {}).get("description", "")}
    await db.commit()
    return skill_json(s, (biz.languages or ["hi"])[0])


@router.delete("/skills/{skill_id}")
async def delete_skill(skill_id: str, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    s = await db.get(Skill, skill_id)
    if s is None or s.business_id != biz.id:
        raise HTTPException(404, "Skill not found")
    if is_system(s):
        return JSONResponse({"detail": SYSTEM_LOCKED_MSG, "system": True}, status_code=409)
    await db.delete(s)
    await db.commit()
    return {"deleted": skill_id}


class RunIn(BaseModel):
    context: dict = {}
    transcript: str = ""
    session_id: str = ""


@router.post("/skills/{skill_id}/run")
async def run(skill_id: str, body: RunIn, user: CurrentUser = Depends(get_current_user),
              biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    return await orchestrator.handle_turn(db, biz, user.id, {"action": "skill", "value": skill_id,
                                                             "transcript": body.transcript, "context": body.context,
                                                             "session_id": body.session_id})


class TestIn(BaseModel):
    prompt: str
    output: str = "type"
    sample_message: str = "Bhaiya mera order kab tak aayega?"
    chat_name: str = "Ramesh"


@router.post("/skills/test")
async def test_skill(body: TestIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    """Runs a draft recipe on a sample message before saving."""
    session = turnctx.scratch_session()
    c = await turnctx.load(db, biz, user.id, {"surface": "app", "chat_title": body.chat_name,
                                              "selected_text": body.sample_message}, session)
    fake = Skill(business_id=biz.id, key="test", name="test", recipe_json={"prompt": body.prompt, "output": body.output})
    out = await skills_engine.run_skill(c, fake)
    return {"text": out.type_text or out.speak_text or "", "ok": out.ok}
