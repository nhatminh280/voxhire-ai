"""ElevenLabs Scribe (batch) as the Vietnamese STT: one multipart upload per request, the text of the answer.

Two users share the request code: ``ElevenLabsSTT`` (a LiveKit STT plugin for the segments, wrapped by ``FailoverSTT`` so
the local Whisper answers when Scribe fails) and ``ElevenLabsTurnClient`` (the whole-turn upload, same ``transcribe(ogg)``
and ``set_prompt`` surface as ``WholeTurnClient``). A failure never carries the response body (it can hold the
candidate's words) and the key is only ever sent as the ``xi-api-key`` header.
"""
import asyncio
import logging

import httpx
from livekit import rtc
from livekit.agents import (
    NOT_GIVEN,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    LanguageCode,
    stt,
)

logger = logging.getLogger("interview-agent")

API_URL = "https://api.elevenlabs.io/v1/speech-to-text"
DEFAULT_MODEL = "scribe_v2"
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)  # like the Whisper plugin's: 30 s overall, connect 10 s


class ElevenLabsError(Exception):
    """A Scribe request failed; ``status_code`` is the HTTP status (None for a transport error, a timeout or an answer
    that is not the expected JSON), ``timeout`` tells a timeout apart."""

    def __init__(self, status_code: int | None, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.timeout = timeout


def _log_prompt_ignored(owner: object) -> None:
    """Once per object: the session vocabulary does not reach Scribe (no keyterms are sent), so nobody assumes it does."""
    if not getattr(owner, "_prompt_ignored_logged", False):
        owner._prompt_ignored_logged = True  # type: ignore[attr-defined]
        logger.info("ElevenLabs STT: the session vocabulary prompt is not sent (no keyterms)")


def _form(model: str, language: str) -> dict[str, str]:
    return {"model_id": model, "language_code": language, "tag_audio_events": "false",
            "timestamps_granularity": "none"}


async def _post(client: httpx.AsyncClient, api_key: str, model: str, language: str, filename: str, data: bytes,
                content_type: str, timeout: httpx.Timeout) -> str:
    """The text of ``data`` (empty when nothing was heard)."""
    try:
        r = await client.post(API_URL, headers={"xi-api-key": api_key}, data=_form(model, language),
                              files={"file": (filename, data, content_type)}, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise ElevenLabsError(None, "timeout", timeout=True) from exc
    except httpx.HTTPError as exc:
        raise ElevenLabsError(None, type(exc).__name__) from exc
    if r.status_code != 200:
        raise ElevenLabsError(r.status_code, f"HTTP {r.status_code}")  # never r.text: it can echo request details
    try:
        text = r.json().get("text")
    except (ValueError, AttributeError) as exc:  # not JSON, or not an object
        raise ElevenLabsError(None, "unexpected answer") from exc
    if not isinstance(text, str):  # no "text" (a changed schema, a gateway page, multichannel): never read as silence
        raise ElevenLabsError(None, "unexpected answer")
    return text.strip()


class ElevenLabsSTT(stt.STT):
    """Non-streaming LiveKit STT over Scribe. The segments get no vocabulary (like the Whisper plugin's)."""

    def __init__(self, *, api_key: str, language: str = "vi", model: str = DEFAULT_MODEL,
                 http_client: httpx.AsyncClient | None = None) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._api_key = api_key
        self._language = LanguageCode(language).language if language else "vi"
        self._model = model
        self._http = http_client or httpx.AsyncClient(
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=20, keepalive_expiry=120))

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider(self) -> str:
        return "elevenlabs"

    def update_options(self, **_: object) -> None:
        """Accepted and ignored: the callers that set a prompt on the Whisper plugin must not break on this one."""
        _log_prompt_ignored(self)

    async def _recognize_impl(self, buffer, *, language=NOT_GIVEN, conn_options) -> stt.SpeechEvent:
        wav = rtc.combine_audio_frames(buffer).to_wav_bytes()
        timeout = httpx.Timeout(30.0, connect=conn_options.timeout)
        try:
            # conn_options.timeout is the whole request's budget here (FailoverSTT lowers it for its primary): httpx's
            # own timeouts are per read and would let a slow answer run to 30 s before the failover could act
            text = await asyncio.wait_for(
                _post(self._http, self._api_key, self._model, self._language, "file.wav", wav, "audio/wav", timeout),
                conn_options.timeout)
        except asyncio.TimeoutError:
            raise APITimeoutError() from None
        except ElevenLabsError as exc:
            if exc.timeout:
                raise APITimeoutError() from None
            if exc.status_code is not None:
                raise APIStatusError(str(exc), status_code=exc.status_code, request_id=None, body=None) from None
            raise APIConnectionError() from exc
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(text=text, language=LanguageCode(self._language))],
        )

    async def aclose(self) -> None:
        await self._http.aclose()


class ElevenLabsTurnClient:
    """``transcribe(ogg)`` -> the words, one upload per turn, no retry (like ``WholeTurnClient``)."""

    def __init__(self, *, api_key: str, language: str = "vi", model: str = DEFAULT_MODEL,
                 http_client: httpx.AsyncClient | None = None) -> None:
        self.model = model
        self.language = LanguageCode(language).language if language else "vi"
        self._api_key = api_key
        self._warned = False
        self._http = http_client or httpx.AsyncClient(
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=50, keepalive_expiry=120))

    def set_prompt(self, text: str | None) -> None:
        """Accepted and ignored: Scribe has no free-text prompt (the vocabulary prompt is Whisper's)."""
        if (text or "").strip():
            _log_prompt_ignored(self)

    async def transcribe(self, ogg: bytes) -> str:
        try:
            return await _post(self._http, self._api_key, self.model, self.language, "turn.ogg", ogg, "audio/ogg",
                               _TIMEOUT)
        except ElevenLabsError as exc:
            # the caller logs every failed turn at INFO and falls back to the segment text; a 4xx other than 429 (a bad
            # key, no quota, an upload it refuses) repeats all session, so it is said once at WARNING
            if exc.status_code and 400 <= exc.status_code < 500 and exc.status_code != 429 and not self._warned:
                self._warned = True
                logger.warning("ElevenLabs whole-turn STT: HTTP %s: turns fall back to the segment text until fixed",
                               exc.status_code)
            raise

    async def aclose(self) -> None:
        await self._http.aclose()
