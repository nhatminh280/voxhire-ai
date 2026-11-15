"""Batch STT called by the backend after a session.

``/ranges`` (task 3.15): answer ranges of an AI-led session's recording.
``/segments`` (SOW-13 §5.4): the timed transcript of one speaker's audio
track of a human-led call.
"""

import asyncio
import json
import logging
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from openai import AsyncOpenAI, BadRequestError, UnprocessableEntityError

from app.agents.hr_assist.agent import _stt_target, transcribe
from app.infra.stt.batch import cut_ranges, transcribe_ranges
from app.infra.stt.segments import transcribe_track
from app.schemas.hr_assist import session_language

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/stt", tags=["stt"])

MAX_RECORDING_BYTES = 1024 * 1024 * 1024  # a long session on camera
SEGMENTS_TIMEOUT_S = 300.0  # one ≤ 10-minute window


async def _whisper(audio: bytes, language: str) -> str:
    return await transcribe(audio, "answer.wav", "audio/wav", language)


@router.post("/ranges")
async def transcribe_answer_ranges(
    file: UploadFile = File(..., description="The session recording (webm / mp4 / wav)"),
    ranges: str = Form(..., description='JSON [{"id", "start", "end"}], seconds from its start'),
    language: str = Form("en"),
) -> dict:
    """``{"texts": {id: text}, "failed": [id]}``; 422 for a bad body or an unreadable recording."""
    try:
        wanted = {str(r["id"]): (float(r["start"]), float(r["end"])) for r in json.loads(ranges)}
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=f"bad ranges: {exc}") from exc
    if any(end <= start or start < 0 for start, end in wanted.values()):
        raise HTTPException(status_code=422, detail="every range needs 0 <= start < end")
    recording = await file.read()
    if not recording or len(recording) > MAX_RECORDING_BYTES:
        raise HTTPException(status_code=422, detail="empty or oversized recording")
    try:
        cuts = await asyncio.to_thread(cut_ranges, recording, wanted)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    texts, failed = await transcribe_ranges(cuts, language, _whisper)
    if failed:
        logger.warning("batch stt: %d of %d ranges failed", len(failed), len(wanted))
    return {"texts": texts, "failed": failed}


def _segment(seg: object) -> dict:
    """An STT segment (SDK object or dict) as a plain dict."""
    if isinstance(seg, dict):
        return seg
    return {key: getattr(seg, key, None)
            for key in ("start", "end", "text", "no_speech_prob", "avg_logprob")}


async def _segments_stt(audio: bytes, language: str) -> dict:
    """One window through the session language's Whisper (the same endpoint
    and model as the HR dictation), with segment times when the server gives
    them: ``{"text", "segments"}``. A server without ``verbose_json`` is asked
    again for the text only (one segment for the window)."""
    lang = session_language(language)
    base_url, api_key, model = _stt_target(lang)
    if not base_url:
        raise RuntimeError("no STT endpoint is configured")
    client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=SEGMENTS_TIMEOUT_S)
    file = ("window.wav", audio, "audio/wav")
    try:
        result = await client.audio.transcriptions.create(
            model=model, file=file, language=lang,
            response_format="verbose_json", timestamp_granularities=["segment"],
        )
    except (BadRequestError, UnprocessableEntityError):
        result = await client.audio.transcriptions.create(model=model, file=file, language=lang)
    segments = getattr(result, "segments", None) or []
    return {"text": getattr(result, "text", "") or "", "segments": [_segment(s) for s in segments]}


@router.post("/segments")
async def transcribe_segments(
    file: Annotated[UploadFile, File(description="One speaker's audio track (webm / ogg / wav)")],
    language: Annotated[str, Form()] = "en",
) -> dict:
    """``{"segments": [{start, end, text}], "failed": [{start, end}]}`` in seconds
    from the track start. 422 for an empty, oversized or unreadable track; 502
    when not one window could be transcribed (the backend retries)."""
    audio = await file.read()
    if not audio or len(audio) > MAX_RECORDING_BYTES:
        raise HTTPException(status_code=422, detail="empty or oversized audio track")
    try:
        segments, failed = await transcribe_track(audio, language, _segments_stt)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if failed and not segments:
        raise HTTPException(status_code=502, detail="speech-to-text failed for the whole track")
    if failed:
        logger.warning("stt segments: %d windows failed", len(failed))
    return {"segments": segments, "failed": failed}
