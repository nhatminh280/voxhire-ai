from typing import NamedTuple

from livekit.plugins import openai

from app.config import Settings


class SttEndpoint(NamedTuple):
    """Where a session's STT requests go, and their language."""

    language: str
    base_url: str
    api_key: str
    model: str


def stt_endpoint(settings: Settings, language: str | None = None) -> SttEndpoint:
    """The STT endpoint for the session language (falls back to settings).

    Vietnamese sessions use a dedicated model/endpoint (stt_vi_*); all other
    languages use the default English STT config (stt_*).
    """
    lang = (language or settings.language or "en").lower()
    if lang == "vi":
        return SttEndpoint(lang, settings.stt_vi_base_url, settings.stt_vi_api_key or "local", settings.stt_vi_model)
    return SttEndpoint(lang, settings.stt_base_url, settings.stt_api_key or "local", settings.stt_model)


def build_stt(settings: Settings, language: str | None = None) -> openai.STT:
    """Build the STT plugin for the session language (see ``stt_endpoint``)."""
    endpoint = stt_endpoint(settings, language)
    return openai.STT(
        language=endpoint.language,
        model=endpoint.model,
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
    )
