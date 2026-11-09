"""STT probe: log the start and outcome of every STT recognition request.

The framework wraps a non-streaming STT in ``StreamAdapter``, which awaits
``recognize`` once per VAD end-of-speech and silently drops an empty result.
A lost transcript is therefore invisible: Groq returning nothing, a hung
request, an error and a cancelled request all look the same. ``ProbedSTT``
wraps the inner STT and logs one start line and one end line per request.

Diagnostics only: the result, errors and cancellation pass through unchanged,
and retries and metrics stay with the inner STT. Logs carry numbers and codes
only, never transcript text.
"""

import asyncio
import logging
import time
from typing import Any

from livekit.agents import stt
from livekit.agents.types import (
    DEFAULT_API_CONNECT_OPTIONS,
    NOT_GIVEN,
    APIConnectOptions,
    NotGivenOr,
)
from livekit.agents.utils import AudioBuffer
from livekit.agents.utils.audio import calculate_audio_duration

logger = logging.getLogger("interview-agent")


class ProbedSTT(stt.STT):
    """Delegating proxy around an STT that logs each ``recognize`` request."""

    def __init__(self, inner: stt.STT) -> None:
        super().__init__(capabilities=inner.capabilities)
        self._inner = inner
        self._in_flight = 0  # recognize requests running now (any outcome decrements)
        # keep the inner label so metrics and error events read as before
        self._label = inner.label
        # the inner STT emits its own metrics; emitting again here would double them
        self._recognize_metrics_needed = False
        inner.on("metrics_collected", self._forward_metrics)
        inner.on("error", self._forward_error)

    @property
    def in_flight(self) -> int:
        """G2: how many ``recognize`` requests are running (a candidate segment is being transcribed)."""
        return self._in_flight

    @property
    def wrapped_stt(self) -> stt.STT:
        return self._inner

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def provider(self) -> str:
        return self._inner.provider

    @property
    def capabilities(self) -> stt.STTCapabilities:
        return self._inner.capabilities

    def __getattr__(self, name: str) -> Any:
        # anything not defined here (e.g. the plugin's update_options) is the inner STT's
        if name.startswith("__") or name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)

    def _forward_metrics(self, *args: Any, **kwargs: Any) -> None:
        self.emit("metrics_collected", *args, **kwargs)

    def _forward_error(self, *args: Any, **kwargs: Any) -> None:
        self.emit("error", *args, **kwargs)

    async def recognize(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        audio_s = calculate_audio_duration(buffer)
        logger.info("stt request: start (%.2f s audio)", audio_s)
        t0 = time.perf_counter()
        outcome, chars = "ok", 0
        self._in_flight += 1
        try:
            event = await self._inner.recognize(
                buffer, language=language, conn_options=conn_options
            )
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as exc:
            outcome = f"error {type(exc).__name__}"
            raise
        else:
            # same emptiness test StreamAdapter applies before dropping a result
            text = event.alternatives[0].text if event.alternatives else ""
            chars = len(text or "")
            if not text:
                outcome = "empty"
            return event
        finally:
            self._in_flight -= 1
            logger.info(
                "stt request: %s after %d ms (%.2f s audio, %d chars)",
                outcome,
                round((time.perf_counter() - t0) * 1000),
                audio_s,
                chars,
            )

    async def _recognize_impl(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        return await self._inner._recognize_impl(
            buffer, language=language, conn_options=conn_options
        )

    def stream(
        self,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.RecognizeStream:
        return self._inner.stream(language=language, conn_options=conn_options)

    def _update_session_keyterms(self, keyterms: list[str]) -> None:
        self._inner._update_session_keyterms(keyterms)

    def _push_conversation_item(self, item: Any) -> None:
        self._inner._push_conversation_item(item)

    def prewarm(self) -> None:
        self._inner.prewarm()

    async def aclose(self) -> None:
        self._inner.off("metrics_collected", self._forward_metrics)
        self._inner.off("error", self._forward_error)
        await self._inner.aclose()
