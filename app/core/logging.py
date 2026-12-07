"""Structured request logging (Architecture §6 hard rule: NEVER log user text).

Every request line carries only: method, path template, status, duration, and a
user-id prefix hash. No bodies, no query strings (they can contain user content),
no headers. Optional Sentry: set SENTRY_DSN and `pip install sentry-sdk`.
"""

import hashlib
import logging
import os
import sys
import time

from fastapi import FastAPI, Request

logger = logging.getLogger("speakbook")


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    # httpx logs the full outbound URL at INFO — for Gemini that includes ?key=…,
    # which must never reach host logs. Warnings/errors still come through.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    dsn = os.environ.get("SENTRY_DSN", "")
    if dsn:
        try:
            import sentry_sdk

            sentry_sdk.init(dsn=dsn, traces_sample_rate=0.05, send_default_pii=False)
            logger.info("sentry enabled")
        except ImportError:
            logger.warning("SENTRY_DSN set but sentry-sdk is not installed (pip install sentry-sdk)")


def _user_hash(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth:
        return "-"
    return hashlib.sha256(auth.encode()).hexdigest()[:8]


def install_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        ms = (time.perf_counter() - start) * 1000
        # path only — query strings may contain user content, never log them
        logger.info(
            "%s %s %s %.0fms u=%s",
            request.method,
            request.url.path,
            response.status_code,
            ms,
            _user_hash(request),
        )
        return response
