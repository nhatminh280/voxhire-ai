"""HR live-question helpers, called by the backend (never by the browser)."""

import logging

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.agents.hr_assist.agent import polish_question, transcribe
from app.schemas.hr_assist import (
    PolishRequest,
    PolishResponse,
    TranscribeResponse,
    session_language,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/hr-assist", tags=["hr-assist"])

MAX_AUDIO_BYTES = 10 * 1024 * 1024  # ~10 min of opus; a question is seconds


@router.post("/transcribe", response_model=TranscribeResponse)
async def transcribe_question(
    file: UploadFile = File(...),
    language: str = Form("en"),
) -> TranscribeResponse:
    """The observer's dictated question -> text (session language hint)."""
    audio = await file.read()
    if not audio:
        raise HTTPException(status_code=422, detail="The recording is empty")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too long")
    lang = session_language(language)
    try:
        text = await transcribe(audio, file.filename or "", file.content_type or "", lang)
    except Exception as exc:  # noqa: BLE001 - surfaced to HR, who can type instead
        logger.warning("hr question transcription failed: %s", str(exc)[:160])
        raise HTTPException(status_code=502, detail="Speech-to-text is unavailable")
    return TranscribeResponse(text=text, language=lang)


@router.post("/polish", response_model=PolishResponse)
async def polish(req: PolishRequest) -> PolishResponse:
    """One clean question in the session language + a duplicate check."""
    return await polish_question(req)
