"""Batch STT of answer ranges, called by the backend after a session (task 3.15)."""

import asyncio
import json
import logging

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.agents.hr_assist.agent import transcribe
from app.infra.stt.batch import cut_ranges, transcribe_ranges

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/stt", tags=["stt"])

MAX_RECORDING_BYTES = 1024 * 1024 * 1024  # a long session on camera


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
