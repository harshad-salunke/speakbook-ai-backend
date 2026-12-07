"""Thin Gemini REST provider with function calling and model fallback.

Reused from the Kriya keyboard backend (providers/gemini.py): one pooled HTTP client, key in a
header (never the URL), primary → fallback model chain, one attempt per user action, and
raw `content` round-tripping so Gemini 3 thought signatures survive multi-step tool calls.
Context caching was dropped: SpeakBook prompts are far below the minimum cacheable size.
"""

import base64
import json
import logging
from typing import Any

import httpx

from app.core import http
from app.core.config import get_settings

settings = get_settings()
log = logging.getLogger("speakbook")
BASE = "https://generativelanguage.googleapis.com/v1beta/models"
FALLBACK_WORTHY = {404, 429, 500, 502, 503, 504}


class GeminiError(RuntimeError):
    pass


class AiKeyNotSet(GeminiError):
    pass


def _model_chain(model: str | None) -> tuple[str, ...]:
    candidates = (model or settings.gemini_model_primary, settings.gemini_model_fallback)
    return tuple(dict.fromkeys(m for m in candidates if m))


def _headers() -> dict[str, str]:
    return {"x-goog-api-key": settings.gemini_api_key}


def _payload(system: str, contents: list[dict], tools: list[dict] | None, json_mode: bool,
             temperature: float, max_tokens: int) -> dict:
    config: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
    if json_mode:
        config["responseMimeType"] = "application/json"
    body: dict[str, Any] = {"contents": contents, "generationConfig": config}
    if system:
        body["system_instruction"] = {"parts": [{"text": system}]}
    if tools:
        body["tools"] = [{"function_declarations": tools}]
    return body


async def generate(
    system: str,
    contents: list[dict],
    tools: list[dict] | None = None,
    json_mode: bool = False,
    model: str | None = None,
    temperature: float = 0.3,
    max_tokens: int = 1024,
    timeout: float = 20.0,
) -> dict:
    """Returns the first candidate's content dict {role, parts:[...]}."""
    if not settings.ai_enabled:
        raise AiKeyNotSet("AI key not set")
    client = await http.get_client()
    for m in _model_chain(model):
        try:
            resp = await client.post(
                f"{BASE}/{m}:generateContent",
                headers=_headers(),
                json=_payload(system, contents, tools, json_mode, temperature, max_tokens),
                timeout=timeout,
            )
        except httpx.HTTPError as e:
            log.warning("gemini %s -> %s", m, e.__class__.__name__)
            continue
        if resp.status_code != 200:
            reason = ""
            try:
                reason = resp.json().get("error", {}).get("status", "")
            except (json.JSONDecodeError, AttributeError):
                pass
            log.warning("gemini %s -> HTTP %s %s", m, resp.status_code, reason)
            if resp.status_code in FALLBACK_WORTHY:
                continue
            raise GeminiError(f"Gemini {resp.status_code}")
        candidates = resp.json().get("candidates") or []
        if not candidates:
            raise GeminiError("Gemini returned no candidates")
        content = candidates[0].get("content") or {"parts": []}
        content.setdefault("role", "model")
        content.setdefault("parts", [])
        return content
    raise GeminiError("All Gemini models unavailable")


async def text(system: str, prompt: str, json_mode: bool = False, max_tokens: int = 1024,
               temperature: float = 0.3) -> str:
    content = await generate(system, [{"role": "user", "parts": [{"text": prompt}]}],
                             json_mode=json_mode, max_tokens=max_tokens, temperature=temperature)
    return extract_text(content).strip()


async def json_call(system: str, prompt: str, max_tokens: int = 2048) -> Any:
    raw = await text(system, prompt, json_mode=True, max_tokens=max_tokens, temperature=0.2)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        # Models occasionally wrap JSON in a fence even in JSON mode.
        cleaned = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            raise GeminiError("Gemini returned invalid JSON") from e


async def vision_json(system: str, prompt: str, image: bytes, mime: str = "image/jpeg") -> Any:
    if not settings.ai_enabled:
        raise AiKeyNotSet("AI key not set")
    contents = [{"role": "user", "parts": [
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(image).decode()}},
        {"text": prompt},
    ]}]
    content = await generate(system, contents, json_mode=True, model=settings.gemini_vision_model,
                             max_tokens=4096, timeout=45.0)
    raw = extract_text(content)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise GeminiError("Gemini returned invalid JSON") from e


def extract_function_call(content: dict) -> tuple[str, dict] | None:
    for part in content.get("parts", []):
        fc = part.get("functionCall")
        if fc:
            return fc.get("name", ""), fc.get("args") or {}
    return None


def extract_text(content: dict) -> str:
    return "".join(p.get("text", "") for p in content.get("parts", []) if not p.get("thought"))
