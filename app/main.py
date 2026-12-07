"""SpeakBook AI backend: orchestration, Gemini calls, calc, PDFs and data (PRD "Technical architecture")."""

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import delete

from app.api import core, data, platform, skills
from app.core import http
from app.core.config import get_settings
from app.core.logging import install_request_logging, setup_logging
from app.db import create_all, session_scope
from app.models import Conversation

settings = get_settings()
setup_logging()
log = logging.getLogger("speakbook")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await create_all()
    # Conversations are auto-deleted after 30 days (privacy).
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.conversation_retention_days)
    async with session_scope() as db:
        await db.execute(delete(Conversation).where(Conversation.created_at < cutoff))
        await db.commit()
    log.info("speakbook up · ai=%s", "on" if settings.ai_enabled else "AI key not set")
    yield
    await http.aclose()


app = FastAPI(title="SpeakBook AI", version="1.0.0", lifespan=lifespan)
install_request_logging(app)
if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
                       allow_methods=["*"], allow_headers=["*"])
app.include_router(core.router)
app.include_router(data.router)
app.include_router(skills.router)
app.include_router(platform.router)
app.include_router(data.public)


@app.get("/")
async def root():
    return {"app": "SpeakBook AI", "docs": "/docs", "health": "/v1/health"}
