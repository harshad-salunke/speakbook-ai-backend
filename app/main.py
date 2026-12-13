"""SpeakBook AI backend: orchestration, Gemini calls, calc, PDFs and data (PRD "Technical architecture")."""

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import delete

from app.core.clock import now_ist
from app.api import commerce, core, data, finale, platform, skills, speaky
from app.core import http
from app.dummy import routes as dummy_routes
from app.core.config import get_settings
from app.core.logging import install_request_logging, setup_logging
from app.db import create_all, session_scope
from app.models import Conversation
from app.services import turnctx

settings = get_settings()
setup_logging()
log = logging.getLogger("speakbook")


@asynccontextmanager
async def lifespan(_: FastAPI):
    problems = settings.problems()
    if problems and settings.app_env != "dev":
        # Fail fast: an unsafe production server must not start at all.
        raise RuntimeError("unsafe configuration: " + "; ".join(problems))
    if settings.app_env == "dev":
        log.warning("APP_ENV=dev: dev tokens are accepted%s. Never expose this server publicly.",
                    "" if settings.jwks_url else " and sign-in tokens are NOT verified")
    await create_all()
    # Conversations are auto-deleted after 30 days (privacy).
    cutoff = now_ist() - timedelta(days=settings.conversation_retention_days)
    async with session_scope() as db:
        await db.execute(delete(Conversation).where(Conversation.created_at < cutoff))
        await turnctx.purge_sessions(db)
        await db.commit()
        # Finale: verified scheme records, and bill photos / screenshots nobody saved (30 days).
        from app.services import scan, schemes
        await schemes.seed(db)
        await scan.purge_old(db, settings.scan_retention_days)
        await db.commit()
        # Speaky turns not linked to a bill (30 days, privacy).
        from app.services import speaky as speaky_service
        await speaky_service.purge(db, settings.speaky_retention_days)
        await db.commit()
    log.info("speakbook up · ai=%s", "on" if settings.ai_enabled else "AI key not set")
    yield
    await http.aclose()


app = FastAPI(title="SpeakBook AI", version="1.0.0", lifespan=lifespan,
              # The API description is not public in production.
              docs_url=None if settings.is_prod else "/docs", redoc_url=None,
              openapi_url=None if settings.is_prod else "/openapi.json")


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    """A bug never leaks internals to the phone. Logged with its type and stack (Sentry too)."""
    log.exception("unhandled %s on %s", exc.__class__.__name__, getattr(request.scope.get("route"), "path", "?"))
    if settings.app_env == "dev":
        # Local development only: show the cause on the phone so a bug can be found from a screenshot.
        return JSONResponse({"detail": f"Something went wrong ({exc.__class__.__name__}: {str(exc)[:300]})"},
                            status_code=500)
    return JSONResponse({"detail": "Something went wrong, please try again"}, status_code=500)


install_request_logging(app)
if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
                       allow_methods=["*"], allow_headers=["*"])
app.include_router(core.router)
app.include_router(data.router)
app.include_router(skills.router)
app.include_router(platform.router)
app.include_router(commerce.router)
app.include_router(finale.router)
app.include_router(speaky.router)
app.include_router(dummy_routes.router)
app.include_router(data.public)


@app.get("/")
async def root():
    return {"app": "SpeakBook AI", "health": "/v1/health"}
