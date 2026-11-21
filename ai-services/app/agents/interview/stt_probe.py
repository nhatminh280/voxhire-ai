"""STT probe: log the start and outcome of every STT recognition request.

The framework wraps a non-streaming STT in ``StreamAdapter``, which awaits
``recognize`` once per VAD end-of-speech and silently drops an empty result.
A lost transcript is therefore invisible: Groq returning nothing, a hung
request, an error and a cancelled request all look the same. ``ProbedSTT``
wraps the inner STT and logs one start line and one end line per request.

Diagnostics only: the result, errors and cancellation pass through unchanged,
and retries and metrics stay with the inner STT. Logs carry numbers and codes
only, never transcript text.

Dev only, off by default: with ``dump_dir`` (``STT_AUDIO_DUMP_DIR``) each request
also saves the exact audio segment STT got as a wav, plus one line in
``segments.jsonl`` with the outcome and the returned text, so a live session can
be replayed offline (to the same STT or another one). The files hold the
speaker's voice and words: the dir is 0700, the files 0600, never for real runs.

Report STT (``keep_audio``, AI-mode Vietnamese sessions): each result with words also keeps its segment's audio, in
memory, until the voice agent's FINAL for it takes it (``pop_audio``): a committed turn is re-transcribed from the audio
of its own segments.
"""

import asyncio
import itertools
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from livekit import rtc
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
_DUMP_SEQ = itertools.count(1)  # one sequence per process: two probes never write the same file name
KEEP_AUDIO_MAX = 32  # segments' audio kept at most (oldest dropped first): usually 1-2 wait for their FINAL


def _write_dump(folder: Path, buffer: AudioBuffer, row: dict[str, Any]) -> None:
    """Save one segment (wav, 0600) and append its row to ``segments.jsonl``."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{next(_DUMP_SEQ):04d}.wav"
    data = rtc.combine_audio_frames(buffer).to_wav_bytes()
    fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    fd = os.open(folder / "segments.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(json.dumps({"file": name, **row}, ensure_ascii=False) + "\n")


class ProbedSTT(stt.STT):
    """Delegating proxy around an STT that logs each ``recognize`` request."""

    def __init__(self, inner: stt.STT, dump_dir: str | Path | None = None, *, keep_audio: bool = False) -> None:
        super().__init__(capabilities=inner.capabilities)
        self._inner = inner
        self._dump_dir = Path(dump_dir) if dump_dir else None  # dev only, see the module docstring
        self._in_flight = 0  # recognize requests running now (any outcome decrements, once the call returns)
        self._finals_out = 0  # results with words returned so far (StreamAdapter turns each into one FINAL)
        self._keep_audio = keep_audio
        # report STT: a result's ``finals_out`` number -> its audio and the length of the text it returned
        self._audio: dict[int, tuple[rtc.AudioFrame, int]] = {}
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
    def finals_out(self) -> int:
        """How many results with words have been returned (counted before the call returns): the voice agent compares
        it with the FINALs it has seen to know a segment's words are still on their way (whole-turn STT)."""
        return self._finals_out

    @property
    def keep_audio(self) -> bool:
        """Report STT: each result with words keeps its segment's audio for ``pop_audio``. Settable once the probe
        exists (the session builds it before the voice agent turns this on); off drops what is kept."""
        return self._keep_audio

    @keep_audio.setter
    def keep_audio(self, on: bool) -> None:
        self._keep_audio = on
        if not on:
            self._audio.clear()

    def pop_audio(self, n: int) -> tuple[rtc.AudioFrame, int] | None:
        """The audio of result ``n`` (its ``finals_out`` number) and the length of the text it returned (the caller
        checks it against its FINAL), once; every older one goes with it (its FINAL has been seen or never comes).
        None when not kept."""
        kept = self._audio.pop(n, None)
        for k in [k for k in self._audio if k < n]:
            del self._audio[k]
        return kept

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
        outcome, chars, text = "ok", 0, ""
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
            else:
                self._finals_out += 1
                if self._keep_audio:  # before StreamAdapter gets the result: its FINAL finds it
                    self._keep(self._finals_out, buffer, chars)
            return event
        finally:
            ms = round((time.perf_counter() - t0) * 1000)
            logger.info(
                "stt request: %s after %d ms (%.2f s audio, %d chars)",
                outcome,
                ms,
                audio_s,
                chars,
            )
            if self._dump_dir is not None and outcome != "cancelled":
                row = {"ts": time.time(), "audio_s": round(audio_s, 3), "ms": ms, "outcome": outcome, "text": text or ""}
                try:
                    await asyncio.to_thread(_write_dump, self._dump_dir, buffer, row)
                except Exception as exc:  # noqa: BLE001 - a debug dump must never break STT
                    logger.warning("stt audio dump failed: %s", type(exc).__name__)
                finally:
                    self._in_flight -= 1  # only now does StreamAdapter get the result (and send the next START)
            else:
                self._in_flight -= 1

    def _keep(self, n: int, buffer: AudioBuffer, chars: int) -> None:
        try:
            self._audio[n] = (rtc.combine_audio_frames(buffer), chars)
        except Exception as exc:  # noqa: BLE001 - the report's audio must never break STT (the turn is then no_audio)
            logger.warning("stt audio keep failed: %s", type(exc).__name__)
            return
        while len(self._audio) > KEEP_AUDIO_MAX:
            del self._audio[next(iter(self._audio))]  # numbers only grow: the first is the oldest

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
