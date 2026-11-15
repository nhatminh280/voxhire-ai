"""Synthesise one line to WAV outside a live session (TTS pre-synthesis, task 3.14).

Same server, model, voice and Vietnamese normalisation as the voice worker's
``build_tts``, so a cached question sounds exactly like a live one. The
backend caches the result in S3 keyed by ``voice_tag`` + text (SOW-09 D17).
"""

import httpx

from app.config import Settings
from app.infra.tts import normalize_vietnamese_tts_text


def _is_vi(language: str | None) -> bool:
    return str(language or "").lower().startswith("vi")


def _target(settings: Settings, language: str | None) -> tuple[str, str, str, str]:
    """(base url, api key, model, voice) for the language, as ``build_tts`` picks them."""
    if _is_vi(language):
        return (settings.tts_vi_base_url, settings.tts_vi_api_key or "local",
                settings.tts_vi_model, settings.tts_vi_voice)
    return (settings.tts_base_url, settings.kokoro_api_key or "local",
            settings.tts_model, settings.tts_voice)


def voice_tag(settings: Settings, language: str | None) -> str:
    """Names the voice a cached file was made with; a voice change makes new cache keys."""
    _base, _key, model, voice = _target(settings, language)
    return f"{'vi' if _is_vi(language) else 'en'}:{model}:{voice}"


async def synthesize_wav(settings: Settings, text: str, language: str | None, *,
                         timeout: float = 60.0,
                         transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    """POST ``/audio/speech`` (OpenAI-compatible) and return the WAV bytes; raises on failure."""
    base, key, model, voice = _target(settings, language)
    words = normalize_vietnamese_tts_text(text) if _is_vi(language) else text
    async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
        resp = await client.post(
            f"{base.rstrip('/')}/audio/speech",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "voice": voice, "input": words, "response_format": "wav"},
        )
        resp.raise_for_status()
    data = resp.content
    if not data.startswith(b"RIFF"):
        raise ValueError("the TTS server did not return WAV audio")
    return data
