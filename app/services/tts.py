"""Cloud voice fallback (Gemini TTS) for phones with no built-in voice for the owner's language.

Reused from the Kriya keyboard backend (services/voice/tts.py), plus a WAV wrapper: Gemini
returns raw 24 kHz 16-bit mono PCM, and Android's MediaPlayer plays a WAV file directly.
"""

import base64
import logging
import struct

import httpx

from app.core import http
from app.core.config import get_settings

settings = get_settings()
log = logging.getLogger("speakbook")
API_ROOT = "https://generativelanguage.googleapis.com/v1beta"

# The TTS model reads its input as a prompt; without this instruction a short line or a
# question can make it try to *answer* and the call 400s (measured in the keyboard project).
# Plain text only: the TTS models read any instruction prefix out loud.


class TtsError(RuntimeError):
    pass


def pcm_to_wav(pcm: bytes, rate: int = 24000, channels: int = 1, bits: int = 16) -> bytes:
    byte_rate = rate * channels * bits // 8
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, byte_rate, channels * bits // 8, bits)
    header += b"data" + struct.pack("<I", len(pcm))
    return header + pcm


def extract_pcm(raw: bytes, mime: str) -> tuple[bytes, int]:
    """Gemini TTS returns either raw PCM ("audio/L16;rate=24000") or a whole WAV file
    ("audio/wav") that carries a C2PA content-credentials chunk AFTER the audio. Played as sound,
    that signature is the loud glitch at the end of every reply, and a WAV header read as samples
    is a click at the start. Keep only the samples of the 'data' chunk."""
    rate = 24000
    if "rate=" in mime:
        try:
            rate = int(mime.split("rate=")[1].split(";")[0])
        except ValueError:
            pass
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return raw[: len(raw) - len(raw) % 2], rate
    pos, pcm = 12, b""
    while pos + 8 <= len(raw):
        cid, size = raw[pos:pos + 4], struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        body = raw[pos + 8:pos + 8 + size]
        if cid == b"fmt " and len(body) >= 8:
            rate = struct.unpack("<I", body[4:8])[0]
        elif cid == b"data":
            pcm = body
            break
        pos += 8 + size + (size & 1)
    return pcm[: len(pcm) - len(pcm) % 2], rate


def fade_out(pcm: bytes, rate: int, ms: int = 25) -> bytes:
    """A few ms of fade so the speaker never ends on a cut-off sample (no pop)."""
    n = len(pcm) // 2
    k = min(n, rate * ms // 1000)
    if k <= 0:
        return pcm
    samples = list(struct.unpack(f"<{k}h", pcm[-k * 2:]))
    for i in range(k):
        samples[i] = int(samples[i] * (k - i) / k)
    return pcm[: -k * 2] + struct.pack(f"<{k}h", *samples)


async def synthesize_wav(text: str, voice_name: str | None = None) -> bytes:
    if not settings.ai_enabled:
        raise TtsError("AI key not set")
    if not text.strip():
        raise TtsError("empty text")
    client = await http.get_client()
    body = {
        "contents": [{"role": "user", "parts": [{"text": text.strip()[:600]}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {
                "voiceName": voice_name or settings.gemini_tts_voice}}},
        },
    }
    try:
        resp = await client.post(
            f"{API_ROOT}/models/{settings.gemini_tts_model}:generateContent",
            headers={"x-goog-api-key": settings.gemini_api_key}, json=body, timeout=30.0,
        )
    except httpx.HTTPError as e:
        raise TtsError(f"TTS request failed: {e.__class__.__name__}") from e
    if resp.status_code != 200:
        from app.services.gemini import error_reason
        reason = error_reason(resp)
        log.warning("gemini tts %s -> HTTP %s %s", settings.gemini_tts_model, resp.status_code, reason)
        raise TtsError(f"TTS {resp.status_code}: {reason}")
    data = resp.json()
    for cand in data.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts", []):
            inline = part.get("inlineData") or {}
            if inline.get("data"):
                pcm, rate = extract_pcm(base64.b64decode(inline["data"]), inline.get("mimeType", ""))
                if not pcm:
                    continue
                return pcm_to_wav(fade_out(pcm, rate), rate)
    raise TtsError("TTS returned no audio")


# ── Speaky: one voice per language, streaming, disk cache ────────────────────────────────
# Only the sentence itself is sent: the TTS models read any instruction prefix out loud
# ("Say as a friendly shop assistant: …" was spoken before every reply).
async def _no_lines():
    return
    yield  # noqa: unreachable - makes this an (empty) async generator


def voice_for(lang: str) -> str:
    """GEMINI_TTS_VOICE_<LANG> (process env or backend/.env), else GEMINI_TTS_VOICE."""
    import os

    key = f"GEMINI_TTS_VOICE_{(lang or '').split('_')[0].upper()}"
    if os.environ.get(key):
        return os.environ[key].strip()
    try:
        from dotenv import dotenv_values

        v = dotenv_values(".env").get(key)
        if v:
            return v.strip()
    except Exception:  # noqa: BLE001 - a missing/odd .env must never break speech
        pass
    return settings.gemini_tts_voice


def _cache_path(lang: str, voice: str, text: str):
    import hashlib
    from pathlib import Path

    h = hashlib.sha256(f"v2|{lang}|{voice}|{text}".encode()).hexdigest()[:32]
    return Path(settings.storage_dir) / "tts" / f"{h}.pcm"


async def stream_pcm(text: str, lang: str):
    """Yields raw 24 kHz 16-bit mono PCM as Gemini produces it (streamGenerateContent, SSE), so
    the phone starts playing at the first chunk. Finished audio is cached on disk by
    (lang, voice, text); a cached line is returned at once."""
    import json as _json

    if not settings.ai_enabled:
        raise TtsError("AI key not set")
    text = (text or "").strip()[:600]
    if not text:
        raise TtsError("empty text")
    voice = voice_for(lang)
    path = _cache_path(lang, voice, text)
    if path.exists():
        yield path.read_bytes()
        return
    body = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
    }
    client = await http.get_client()
    got = bytearray()
    carry = b""
    try:
        async with client.stream(
            "POST", f"{API_ROOT}/models/{settings.gemini_tts_model}:streamGenerateContent?alt=sse",
            headers={"x-goog-api-key": settings.gemini_api_key}, json=body, timeout=30.0,
        ) as resp:
            if resp.status_code != 200:
                await resp.aread()
                from app.services.gemini import error_reason
                log.warning("gemini tts stream -> HTTP %s %s", resp.status_code, error_reason(resp))
                stream_failed = True
            else:
                stream_failed = False
            async for line in (resp.aiter_lines() if not stream_failed else _no_lines()):
                if not line.startswith("data:"):
                    continue
                try:
                    chunk = _json.loads(line[5:].strip())
                except ValueError:
                    continue
                for cand in chunk.get("candidates") or []:
                    for part in (cand.get("content") or {}).get("parts", []):
                        inline = part.get("inlineData") or {}
                        if not inline.get("data"):
                            continue
                        pcm, _ = extract_pcm(base64.b64decode(inline["data"]), inline.get("mimeType", ""))
                        pcm = carry + pcm
                        even = len(pcm) - len(pcm) % 2
                        carry = pcm[even:]
                        if even:
                            got.extend(pcm[:even])
                            yield bytes(pcm[:even])
    except httpx.HTTPError as e:
        raise TtsError(f"TTS request failed: {e.__class__.__name__}") from e
    if not got:
        # Streaming refused this line (some short lines / questions are rejected): one retry the
        # plain way, so the customer still hears it.
        wav = await synthesize_wav(text, voice)
        pcm, _ = extract_pcm(wav, "audio/wav")
        got.extend(pcm)
        yield bytes(pcm)
    if got:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(got))
