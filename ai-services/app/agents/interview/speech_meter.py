"""Measures VAD segments and STT answers for one stt_node run; logs lengths and times, never text."""

import logging
import time
from collections.abc import Callable

logger = logging.getLogger("interview-agent")


class SpeechMeter:
    """Each call returns the log line to emit, or None. Lengths and durations only."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 on_empty: Callable[[], None] | None = None) -> None:
        self._clock = clock
        self._on_empty = on_empty  # fired once per segment that ended with no transcript
        self._start: float | None = None
        self._end: float | None = None
        self._segment_s: float | None = None  # last ended segment with no final yet

    def _empty(self) -> str | None:
        if self._segment_s is None:
            return None
        seg, self._segment_s = self._segment_s, None
        if self._on_empty is not None:
            try:
                self._on_empty()
            except Exception as exc:  # noqa: BLE001 - a hook must never break the stt_node
                logger.warning("on_empty hook failed: %s: %s", type(exc).__name__, exc)
        return f"stt empty: no transcript for a {seg:.2f} s segment"

    def start(self) -> str | None:
        line = self._empty()
        self._start = self._clock()
        self._end = None
        return line

    def end(self) -> str | None:
        if self._start is None:
            return None
        now = self._clock()
        seg = now - self._start
        self._start, self._end, self._segment_s = None, now, seg
        return f"vad segment: {seg:.2f} s"

    def final(self, chars: int) -> str:
        self._segment_s = None
        if self._end is None:
            return f"stt final: {chars} chars"
        lat, self._end = self._clock() - self._end, None
        return f"stt final: {chars} chars, {lat:.2f} s after end of speech"

    def close(self) -> str | None:
        return self._empty()
