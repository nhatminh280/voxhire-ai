"""TTS for pre-synthesis, called by the backend's audio job (task 3.14; never by the browser)."""

import logging

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.config import settings
from app.infra.tts.speech import synthesize_wav, voice_tag

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/tts", tags=["tts"])


class SpeechRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=5000)
    language: str = "en"


@router.get("/voice")
async def get_voice(language: str = Query("en")) -> dict:
    """The voice a language is spoken with (part of the backend's cache key)."""
    return {"voice": voice_tag(settings, language)}


@router.post("/speech", response_class=Response,
             responses={200: {"content": {"audio/wav": {}}}})
async def speech(req: SpeechRequest) -> Response:
    """One line → WAV, with the worker's voice; 502 when the TTS server fails."""
    try:
        audio = await synthesize_wav(settings, req.text, req.language)
    except Exception as exc:  # noqa: BLE001 - the backend job retries
        logger.warning("tts pre-synthesis failed (%d chars): %s", len(req.text), str(exc)[:160])
        raise HTTPException(status_code=502, detail="Text-to-speech is unavailable")
    return Response(content=audio, media_type="audio/wav",
                    headers={"X-TTS-Voice": voice_tag(settings, req.language)})
