"""The quiet check's one STT request: a wav region the VAD missed, sent to the session's OpenAI-compatible endpoint as
``verbose_json`` so each segment's confidence comes back with the words.

Why verbose_json (Claude chọn): replay of the m-ngan2 recording with Groq: real whispers scored avg_logprob -0.19 ... -0.57,
noise turned into words -0.93 ... -1.02. The caller drops a result that fails the accept rule below (outcome ``unsure``).
Never retried: a retry would land after the candidate was already waiting on the AI.
"""
from dataclasses import dataclass

import httpx
import openai
from livekit import rtc
from livekit.agents import LanguageCode

from app.config import Settings
from app.infra.stt import stt_endpoint

MIN_AVG_LOGPROB = -0.8  # a result whose worst segment is below this is not trusted
MAX_NO_SPEECH_PROB = 0.5  # ... nor one whose most silent segment is above this
# (Claude chọn) a later answer misses the 1.5-2 s goal anyway, and the AI waits meanwhile
_TIMEOUT = httpx.Timeout(4.0, connect=3.0)


@dataclass(frozen=True)
class QuietResult:
    """The words of a quiet region and its worst confidence (``avg_logprob`` min, ``no_speech_prob`` max over segments)."""

    text: str
    avg_logprob: float
    no_speech_prob: float

    @property
    def trusted(self) -> bool:
        """True when both confidence numbers pass the accept rule."""
        return self.avg_logprob >= MIN_AVG_LOGPROB and self.no_speech_prob <= MAX_NO_SPEECH_PROB


class QuietTranscriber:
    """``transcribe(frames)`` -> ``QuietResult``; errors are raised as the openai SDK's (the caller counts them)."""

    def __init__(self, settings: Settings, language: str | None, *,
                 client: openai.AsyncOpenAI | None = None) -> None:
        endpoint = stt_endpoint(settings, language)
        self.model = endpoint.model
        self.language = LanguageCode(endpoint.language).language if endpoint.language else ""
        self._client = client or openai.AsyncOpenAI(base_url=endpoint.base_url, api_key=endpoint.api_key,
                                                    max_retries=0)

    async def transcribe(self, frames: list[rtc.AudioFrame]) -> QuietResult:
        wav = rtc.combine_audio_frames(frames).to_wav_bytes()
        resp = await self._client.audio.transcriptions.create(
            file=("quiet.wav", wav, "audio/wav"),
            model=self.model,
            language=self.language or openai.omit,
            response_format="verbose_json",
            timeout=_TIMEOUT,
        )
        segments = getattr(resp, "segments", None) or []
        if not segments:
            return QuietResult("", 0.0, 1.0)
        text = " ".join(t for t in ((getattr(s, "text", "") or "").strip() for s in segments) if t)
        return QuietResult(text,
                           min(float(s.avg_logprob) for s in segments),
                           max(float(s.no_speech_prob) for s in segments))

    async def aclose(self) -> None:
        await self._client.close()
