"""Supabase JWT verification (adapted from the Kriya keyboard backend) + active business.

Prod: JWKS (ES256/RS256) verification against SUPABASE_JWKS_URL. The app signs in with a
Supabase anonymous session on first launch and can link a phone number via OTP later.

Dev (APP_ENV=dev, no JWKS): tokens decode unverified, and "dev:<device-uuid>" bearer tokens
are accepted so the whole stack runs without a Supabase project.
"""

import asyncio
import time
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db import get_db
from app.models import Business

settings = get_settings()

_jwks_client: jwt.PyJWKClient | None = None
_jwks_loaded_at = 0.0


@dataclass
class CurrentUser:
    id: str
    phone: str = ""


def _get_jwks_client() -> jwt.PyJWKClient:
    global _jwks_client, _jwks_loaded_at
    if _jwks_client is None or time.time() - _jwks_loaded_at > 3600:
        _jwks_client = jwt.PyJWKClient(settings.supabase_jwks_url, lifespan=3600)
        _jwks_loaded_at = time.time()
    return _jwks_client


def _decode_verified(token: str) -> dict:
    key = _get_jwks_client().get_signing_key_from_jwt(token).key
    return jwt.decode(token, key, algorithms=["RS256", "ES256"], audience="authenticated")


async def decode_token(token: str) -> dict:
    if token.startswith("dev:"):
        if not settings.is_dev:
            raise HTTPException(401, "Dev tokens are disabled")
        device = token[4:].strip()
        if not device:
            raise HTTPException(401, "Empty dev token")
        return {"sub": f"dev-{device}"[:64]}
    try:
        if settings.supabase_jwks_url.startswith("http"):
            # Off the event loop: the hourly JWKS refetch is blocking urllib.
            return await asyncio.to_thread(_decode_verified, token)
        if settings.is_dev:
            return jwt.decode(token, options={"verify_signature": False, "verify_aud": False})
        raise HTTPException(500, "Auth verification not configured")
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"Invalid token: {e.__class__.__name__}") from e


def bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    return auth[7:]


async def get_current_user(request: Request) -> CurrentUser:
    claims = await decode_token(bearer(request))
    sub = str(claims.get("sub") or "")
    if not sub:
        raise HTTPException(401, "Invalid token subject")
    return CurrentUser(id=sub, phone=str(claims.get("phone") or ""))


async def get_business(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Business:
    """The active business: X-Business-Id when given (multi-business owners), else the
    owner's most recent one. 404 before onboarding."""
    wanted = request.headers.get("x-business-id", "").strip()
    q = select(Business).where(Business.owner_id == user.id)
    if wanted:
        q = q.where(Business.id == wanted)
    q = q.order_by(Business.created_at.desc()).limit(1)
    biz = (await db.execute(q)).scalar_one_or_none()
    if biz is None:
        raise HTTPException(404, "No business yet — finish onboarding")
    return biz
