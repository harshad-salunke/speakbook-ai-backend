"""Per-user rate limit on the routes that call Gemini (cost and abuse control).

A sliding one-minute window per (user, route group), in process memory: each worker counts on
its own, so the real ceiling is AI_RATE_LIMIT_PER_MIN × workers. The key is a hash of the
bearer token, never the token itself.
"""

import hashlib
import re
import time
from collections import deque

from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.config import get_settings

# Route templates (as FastAPI matched them) whose handlers may call Gemini.
AI_ROUTES = {
    "/v1/turn", "/v1/agent", "/v1/config/propose", "/v1/sheets/{sheet_id}/extract", "/v1/import/notebook",
    "/v1/skills/draft", "/v1/skills/test", "/v1/language-packs/{code}", "/v1/onboard/parse", "/v1/tts",
    "/v1/guardian", "/v1/invoices/draft", "/v1/scan", "/v1/scan/text", "/v1/schemes/{scheme_id}/explain",
    "/v1/documents/{doc_id}/edit", "/v1/insights/rebuild",
    "/v1/speaky/turn", "/v1/speaky/turn-audio", "/v1/tts/stream",
}
_PATTERNS = [(t, re.compile("^" + re.sub(r"\{[^/]+\}", "[^/]+", t) + "$")) for t in AI_ROUTES]
_HITS: dict[str, deque] = {}


def ai_route(path: str) -> str | None:
    """The AI route template a raw path belongs to, or None."""
    return next((t for t, rx in _PATTERNS if rx.match(path)), None)
_last_sweep = 0.0


def _key(request: Request) -> str:
    auth = request.headers.get("authorization", "") or (request.client.host if request.client else "-")
    return hashlib.sha256(auth.encode()).hexdigest()[:16]


def _sweep(now: float) -> None:
    global _last_sweep
    if now - _last_sweep < 60:
        return
    _last_sweep = now
    for k in [k for k, q in _HITS.items() if not q or now - q[-1] > 60]:
        _HITS.pop(k, None)


def check(request: Request) -> JSONResponse | None:
    """None when allowed; a 429 response when this user is over the limit for AI routes."""
    limit = get_settings().ai_rate_limit_per_min
    if limit <= 0 or ai_route(request.url.path) is None:
        return None
    now = time.monotonic()
    _sweep(now)
    q = _HITS.setdefault(_key(request), deque())
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        retry = max(1, int(60 - (now - q[0])))
        return JSONResponse({"detail": "Too many requests, please wait a moment"}, status_code=429,
                            headers={"Retry-After": str(retry)})
    q.append(now)
    return None
