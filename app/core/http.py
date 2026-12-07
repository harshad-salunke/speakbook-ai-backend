"""One long-lived outbound HTTP client, shared by the latency-critical providers.

Why this exists
---------------
Every provider used to open a fresh `httpx.AsyncClient` per call, which means a new
TCP connect + TLS handshake to Google on EVERY Gemini hop. From Singapore that is
roughly 200-300 ms of pure setup, paid up to four times in a single agent action,
before the model has read a single token. A pooled client keeps those connections
warm, so hop 2 onwards costs nothing to establish.

Only hot-path callers use this (gemini, and the read tools the agent hits mid-run).
Billing/OAuth/connector calls are one-off and user-initiated, so they keep their own
short-lived clients — there is nothing to amortise there.

Per-event-loop by design: pytest gives each test its own loop, and an httpx client
bound to a closed loop raises on use. Rebuilding when the running loop changes keeps
tests working without any per-test wiring. The construction is a plain synchronous
call, so it cannot interleave — no lock needed.
"""

import asyncio
import logging

import httpx

log = logging.getLogger("speakbook")

# Google closes idle connections fairly aggressively; 120 s keeps a keyboard user's
# back-to-back actions on a warm socket without hoarding dead ones.
_LIMITS = httpx.Limits(
    max_keepalive_connections=32,
    max_connections=64,
    keepalive_expiry=120.0,
)
# Per-request timeouts override this (gemini streaming wants longer); connect stays
# short everywhere, because a slow connect is a dead host, not a slow model.
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)

_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


async def get_client() -> httpx.AsyncClient:
    """The shared client for the current event loop, created on first use."""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client.is_closed or _client_loop is not loop:
        _client = httpx.AsyncClient(limits=_LIMITS, timeout=_TIMEOUT)
        _client_loop = loop
    return _client


async def aclose() -> None:
    """Shut the pool down cleanly (app lifespan). Safe to call when never used."""
    global _client, _client_loop
    client, _client, _client_loop = _client, None, None
    if client is not None and not client.is_closed:
        try:
            await client.aclose()
        except Exception:  # a dead loop at shutdown must not mask the real exit path
            log.debug("shared http client close failed", exc_info=True)
