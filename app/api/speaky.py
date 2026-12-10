"""Speaky routes: the AI counter assistant (docs/SpeakBook_Speaky_Prompt.md).

POST /v1/speaky/session            open a session: languages, phrases, welcome, settings
POST /v1/speaky/{id}/audio         one 1-second audio piece of the turn being spoken (memory only)
POST /v1/speaky/turn-audio         the turn ended: Gemini hears + understands it in one call
POST /v1/speaky/turn               one turn (customer or owner) as text + detected language
POST /v1/speaky/owner-answer       the owner tapped a chip on the Owner Question card
POST /v1/speaky/{id}/handover      the order explained to the owner
POST /v1/speaky/{id}/approve       bill via the bill agent, stock, payment / udhaar, language saved
POST /v1/speaky/{id}/cancel        drop the order
POST /v1/speaky/{id}/basket/remove the owner swiped a line away
GET  /v1/speaky/{id}               the session (reopen the sheet with the basket intact)
GET  /v1/speaky/{id}/bill/customer the bill with headings in the customer's language
GET/PUT /v1/speaky/settings        shop facts + turn-taking settings
POST /v1/speaky/phrase             audio of a fixed phrase (cached on the server and the phone)
POST /v1/tts/stream                streamed Gemini TTS (raw 24 kHz PCM) for Speaky's replies

Turn audio is held in this worker's memory only until the turn ends, sent to Gemini, then
dropped. It is never written to disk, the database or the logs.
"""

import asyncio
import base64
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business
from app.services import documents, speaky, speaky_lang, tts, turnctx
from app.services.sheets import SheetError

settings = get_settings()
router = APIRouter(prefix="/v1")


async def _c(db, biz, user):
    return await turnctx.load(db, biz, user.id, {"surface": "app"}, turnctx.scratch_session(), source="speaky")


def _err(e: Exception):
    from app.services.sheets import http_status

    raise HTTPException(http_status(e), str(e)) from e  # 404 for NotFound (rule 2), else 422


async def _translate(langs: list[str]) -> None:
    for lg in langs:
        try:
            await speaky_lang.ensure(lg)
        except Exception:  # noqa: BLE001 - background work must never crash the server
            pass


class SessionIn(BaseModel):
    mode: str = "app"  # bubble | app | counter
    person_id: str | None = None
    # The language the owner speaks, from the app ("Speak in" setting). Empty: the business's
    # primary language. An unknown code is ignored.
    owner_lang: str = ""


@router.post("/speaky/session")
async def open_session(body: SessionIn, user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    sess = await speaky.open_session(c, body.mode, body.person_id, body.owner_lang)
    s = speaky.shop_settings(biz)
    langs = speaky.likely_languages(biz, c.people, s)
    if sess.owner_lang in speaky.PACKS and sess.owner_lang not in langs:
        langs = [sess.owner_lang, *langs][:5]
    if sess.customer_lang and sess.customer_lang not in langs:
        langs = [sess.customer_lang, *langs][:5]
    # Languages without a built-in phrase pack are translated once with AI, in the background:
    # the first session uses Hindi phrases for them, every later one their own.
    missing = [lg for lg in langs if lg not in speaky_lang.BUILT_IN]
    if missing and settings.ai_enabled and settings.app_env != "test":
        asyncio.create_task(_translate(missing))
    items = await speaky.catalog(c, sess.id)
    await db.commit()
    return {
        "session": speaky.session_json(sess),
        # Ears + brain are Gemini: without the AI key Speaky cannot hear (no fallback).
        "ears": {"ready": settings.ai_enabled, **({} if settings.ai_enabled else {"error": "ai_off"})},
        "languages": langs,
        "dictionary_context": speaky.dictionary_context(c, items),
        "phrases": speaky.phrase_manifest(list(dict.fromkeys([sess.owner_lang, *langs]))),
        "welcome": speaky.welcome(langs, sess.owner_lang),
        "settings": s,
        "unfinished_endings": list(speaky_lang.UNFINISHED_ENDINGS),
        "voice": {"tts": settings.ai_enabled, "model": settings.gemini_tts_model},
    }


@router.get("/speaky/settings")
async def get_settings_(biz: Business = Depends(get_business)):
    return {"settings": speaky.shop_settings(biz), "pause_choices": list(speaky.PAUSE_CHOICES),
            "ears": settings.ai_enabled, "tts": settings.ai_enabled}


@router.put("/speaky/settings")
async def put_settings(body: dict, biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    try:
        patch = speaky.clean_settings(body)
    except (SheetError, ValueError, TypeError) as e:
        _err(e)
    prof = dict(biz.profile_json or {})
    prof["speaky"] = {**(prof.get("speaky") or {}), **patch}
    biz.profile_json = prof
    await db.commit()
    return {"settings": speaky.shop_settings(biz)}


class TurnIn(BaseModel):
    session_id: str
    speaker: str = "customer"  # customer | owner
    text: str = Field("", max_length=2000)
    detected_language: str = ""
    latency_ms: dict = {}


@router.post("/speaky/turn")
async def turn(body: TurnIn, user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
               db: AsyncSession = Depends(get_db)):
    if body.speaker not in ("customer", "owner"):
        raise HTTPException(422, "speaker must be customer or owner")
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, body.session_id)
        if len(body.text.strip()) < 1:
            raise SheetError("Nothing was heard")
        return await speaky.turn(c, sess, body.speaker, body.text, body.detected_language,
                                 {k: v for k, v in body.latency_ms.items() if isinstance(v, int | float)})
    except SheetError as e:
        _err(e)


# ── turn audio: pieces while speaking, then one Gemini call ──────────────────────────────
CHUNK_BYTES = 32_000  # 1 s of 16 kHz mono 16-bit
_AUDIO: dict[tuple[str, str], dict] = {}  # (session_id, turn_id) -> {"t": time, "parts": {seq: bytes}}


def _sweep_audio() -> None:
    now = time.monotonic()
    for k in [k for k, v in _AUDIO.items() if now - v["t"] > 120]:
        _AUDIO.pop(k, None)


@router.post("/speaky/{session_id}/audio")
async def audio_piece(session_id: str, request: Request, turn: str, seq: int,
                      _: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business)):
    """One 1-second piece of the turn being spoken. Kept in memory until the turn ends."""
    data = await request.body()
    if not data or len(data) > CHUNK_BYTES * 2 or not 0 <= seq < settings.speaky_max_turn_seconds + 2 \
            or len(turn) > 40:
        raise HTTPException(422, "Bad audio piece")
    _sweep_audio()
    slot = _AUDIO.setdefault((f"{biz.id}:{session_id}", turn), {"t": time.monotonic(), "parts": {}})
    slot["parts"][seq] = data
    slot["t"] = time.monotonic()
    return {"ok": True, "have": len(slot["parts"])}


class TurnAudioIn(BaseModel):
    session_id: str
    turn_id: str = Field(..., max_length=40)
    speaker: str = "customer"
    total_chunks: int = Field(..., ge=1, le=70)
    # The whole turn (16 kHz mono 16-bit PCM, base64) when this worker did not get every piece.
    audio_b64: str = ""
    latency_ms: dict = {}


@router.post("/speaky/turn-audio")
async def turn_audio(body: TurnAudioIn, user: CurrentUser = Depends(get_current_user),
                     biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    """The turn ended. 409 {missing: true} = send it again with audio_b64 (another worker got the
    pieces). Speaky hears and understands the audio in one Gemini call, then answers."""
    if body.speaker not in ("customer", "owner"):
        raise HTTPException(422, "speaker must be customer or owner")
    key = (f"{biz.id}:{body.session_id}", body.turn_id)
    if body.audio_b64:
        try:
            pcm = base64.b64decode(body.audio_b64, validate=True)
        except ValueError:
            raise HTTPException(422, "Bad audio")
        _AUDIO.pop(key, None)
    else:
        slot = _AUDIO.get(key)
        if slot is None or any(i not in slot["parts"] for i in range(body.total_chunks)):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Audio pieces missing", "missing": True}, status_code=409)
        pcm = b"".join(slot["parts"][i] for i in range(body.total_chunks))
        _AUDIO.pop(key, None)
    if len(pcm) > CHUNK_BYTES * (settings.speaky_max_turn_seconds + 1):
        raise HTTPException(422, "Turn too long")
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, body.session_id)
        wav = tts.pcm_to_wav(pcm[: len(pcm) - len(pcm) % 2], 16000)
        del pcm
        return await speaky.turn_audio(c, sess, body.speaker, wav,
                                       {k: v for k, v in body.latency_ms.items() if isinstance(v, int | float)})
    except speaky.EarsError as e:
        # ai_off → 503 (setup); failed / empty → 422 the phone shows "could not hear, try again"
        raise HTTPException(503 if e.code == "ai_off" else 422,
                            {"code": e.code, "detail": "AI key not set" if e.code == "ai_off" else "Could not hear that"})
    except SheetError as e:
        _err(e)


class AnswerIn(BaseModel):
    session_id: str
    chip: str = ""
    text: str = ""


@router.post("/speaky/owner-answer")
async def owner_answer(body: AnswerIn, user: CurrentUser = Depends(get_current_user),
                       biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    if body.text.strip() and not body.chip:
        return await turn(TurnIn(session_id=body.session_id, speaker="owner", text=body.text), user, biz, db)
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, body.session_id)
        pending = (sess.context_json or {}).get("pending")
        if not pending:
            raise SheetError("No question is waiting")
        label = next((ch["label"] for ch in speaky.owner_question_json(sess, pending)["chips"]
                      if ch["id"] == body.chip), body.chip)
        items = await speaky.catalog(c, sess.id)
        reply = await speaky.owner_answer(c, sess, items, chip=body.chip)
    except SheetError as e:
        _err(e)
    out = speaky.result(sess, reply, {"speaker": "owner", "chip": body.chip})
    speaky.record(c, sess, "owner", label, out)
    await db.commit()
    return out


@router.get("/speaky/{session_id}")
async def get_session(session_id: str, user: CurrentUser = Depends(get_current_user),
                      biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        return {"session": speaky.session_json(await speaky.get_session(c, session_id))}
    except SheetError as e:
        _err(e)


@router.post("/speaky/{session_id}/handover")
async def handover(session_id: str, user: CurrentUser = Depends(get_current_user),
                   biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, session_id)
    except SheetError as e:
        _err(e)
    reply = speaky.Reply(state="HANDOVER", next_mic="owner")
    await speaky.wrap_up(c, sess, reply)
    out = speaky.result(sess, reply)
    await db.commit()
    return out


class ApproveIn(BaseModel):
    payment: str = ""  # cash | upi | credit | split ("" = what was agreed)


@router.post("/speaky/{session_id}/approve")
async def approve(session_id: str, body: ApproveIn, user: CurrentUser = Depends(get_current_user),
                  biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, session_id)
        return await speaky.approve(c, sess, body.payment)
    except SheetError as e:
        _err(e)


@router.post("/speaky/{session_id}/cancel")
async def cancel(session_id: str, user: CurrentUser = Depends(get_current_user),
                 biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, session_id)
        await speaky.cancel(c, sess)
    except SheetError as e:
        _err(e)
    return {"session": speaky.session_json(sess)}


class RemoveIn(BaseModel):
    index: int


@router.post("/speaky/{session_id}/basket/remove")
async def remove_line(session_id: str, body: RemoveIn, user: CurrentUser = Depends(get_current_user),
                      biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, session_id)
        if sess.outcome:
            raise SheetError("This conversation is finished")
        speaky.remove_line(sess, body.index)
    except SheetError as e:
        _err(e)
    await db.commit()
    return {"basket": speaky.basket_json(sess)}


@router.get("/speaky/{session_id}/bill/customer")
async def customer_bill(session_id: str, user: CurrentUser = Depends(get_current_user),
                        biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    from app.services import docflow

    c = await _c(db, biz, user)
    try:
        sess = await speaky.get_session(c, session_id)
        if not sess.document_id:
            raise SheetError("No bill yet")
        doc = await docflow.get(c, sess.document_id)
    except SheetError as e:
        _err(e)
    path = (doc.data_json or {}).get("customer_copy") or doc.storage_path
    try:
        data, mime = await documents.load(path)
    except Exception:  # noqa: BLE001 - storage missing / unreachable
        raise HTTPException(404, "Bill copy not found")
    return Response(data, media_type=mime)


# ── voice out ─────────────────────────────────────────────────────────────────────────────
class PhraseIn(BaseModel):
    lang: str
    key: str


@router.post("/speaky/phrase")
async def phrase(body: PhraseIn, _: CurrentUser = Depends(get_current_user)):
    """A fixed phrase as WAV, for the phone's (lang, phrase_key) cache. Cached on disk here too,
    so the fixed set of phrases costs one TTS call per language, ever."""
    if body.key not in speaky_lang.CACHED:
        raise HTTPException(404, "Unknown phrase")
    try:
        pcm = b"".join([chunk async for chunk in tts.stream_pcm(speaky_lang.say(body.key, body.lang), body.lang)])
    except tts.TtsError as e:
        raise HTTPException(503, str(e))
    return Response(tts.pcm_to_wav(pcm, 24000), media_type="audio/wav")


class StreamIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=600)
    lang: str = "hi"


@router.post("/tts/stream")
async def tts_stream(body: StreamIn, _: CurrentUser = Depends(get_current_user)):
    """Raw PCM (24 kHz, 16-bit, mono) streamed as Gemini makes it. The first chunk is read before
    answering, so a TTS failure is a clean 503 the phone can show ("Awaaz nahi chali")."""
    gen = tts.stream_pcm(body.text, body.lang)
    try:
        first = await gen.__anext__()
    except StopAsyncIteration:
        raise HTTPException(503, "TTS returned no audio")
    except tts.TtsError as e:
        raise HTTPException(503, str(e))

    async def body_iter():
        yield first
        try:
            async for chunk in gen:
                yield chunk
        except tts.TtsError:
            return

    return StreamingResponse(body_iter(), media_type="audio/L16;rate=24000",
                             headers={"X-Sample-Rate": "24000", "Cache-Control": "no-store"})
