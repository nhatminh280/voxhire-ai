"""Pure PCM helpers for the tts-vieneu service (stdlib + numpy only).

PCM is 16-bit signed little-endian mono; silence is detected on 10 ms windows
by RMS level in dBFS. ``_samples``, ``_to_bytes``, ``_window_db``,
``_window_flags`` and ``_win`` are copied from ``tts-vi/audio.py`` on purpose:
services never import each other. ``StreamTrimmer`` is the streaming form of
that module's ``trim_pcm``: it works chunk by chunk, so audio is never held
back, only silence.
"""

import array
import math
import struct
import sys

import numpy as np

_WINDOW_MS = 10
_FULL_SCALE = 32768.0


def _samples(pcm: bytes) -> array.array:
    """Decode little-endian 16-bit PCM (an odd trailing byte is ignored)."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _to_bytes(samples: array.array) -> bytes:
    if sys.byteorder == "big":
        samples = array.array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def _window_db(samples: array.array, start: int, end: int) -> float:
    """RMS level of ``samples[start:end]`` in dBFS (-inf for pure silence)."""
    n = end - start
    if n <= 0:
        return -math.inf
    energy = sum(s * s for s in samples[start:end]) / n
    if energy <= 0:
        return -math.inf
    return 20 * math.log10(math.sqrt(energy) / _FULL_SCALE)


def _window_flags(
    samples: array.array, win: int, threshold_db: float
) -> list[bool]:
    """One flag per ``win``-sample window: True when it is silent."""
    return [
        _window_db(samples, i, min(i + win, len(samples))) < threshold_db
        for i in range(0, len(samples), win)
    ]


def _win(rate: int) -> int:
    return max(1, rate * _WINDOW_MS // 1000)


class StreamTrimmer:
    """Trim the leading silence and cap the trailing silence of a PCM stream.

    * Leading: everything before the first audible window is dropped, except
      ``lead_keep_ms`` of it (this also spans several silent chunks).
    * Internal: silence between audible parts is passed through untouched
      (VieNeu inserts deliberate pauses between sentences).
    * Trailing: silence after the last audible sample is held back until more
      speech follows (then it is flushed whole) or the stream ends (then at
      most ``tail_max_ms`` of it is emitted).

    ``feed`` returns the bytes that can be sent now; ``finish`` the rest.
    """

    def __init__(
        self,
        *,
        rate: int,
        threshold_db: float = -40,
        lead_keep_ms: int = 40,
        tail_max_ms: int = 120,
    ) -> None:
        self._win = _win(rate)
        self._threshold_db = threshold_db
        self._lead_keep = rate * lead_keep_ms // 1000
        self._tail_max = rate * tail_max_ms // 1000
        self._started = False
        self._lead = array.array("h")  # last silence before the first speech
        self._pending = array.array("h")  # trailing silence held back

    def feed(self, pcm: bytes) -> bytes:
        samples = _samples(pcm)
        flags = _window_flags(samples, self._win, self._threshold_db)
        loud = [i for i, silent in enumerate(flags) if not silent]
        if not loud:
            if self._started:
                self._pending.extend(samples)
            else:
                self._lead.extend(samples)
                del self._lead[: max(0, len(self._lead) - self._lead_keep)]
            return b""
        out = array.array("h", self._pending)
        begin = loud[0] * self._win
        if not self._started:
            # Keep at most lead_keep of the silence before the first speech,
            # even when it began in an earlier, fully silent chunk.
            lead = array.array("h", self._lead)
            lead.extend(samples[:begin])
            out.extend(lead[max(0, len(lead) - self._lead_keep):])
            self._started = True
            self._lead = array.array("h")
        else:
            out.extend(samples[:begin])
        end = min(len(samples), (loud[-1] + 1) * self._win)
        out.extend(samples[begin:end])
        self._pending = array.array("h", samples[end:])
        return _to_bytes(out)

    def finish(self) -> bytes:
        tail = self._pending[: self._tail_max]
        self._pending = array.array("h")
        return _to_bytes(tail)


def float_to_pcm16(x: np.ndarray) -> bytes:
    """float32 in [-1, 1] -> s16le bytes, clipped."""
    scaled = np.asarray(x, dtype=np.float32) * 32767
    return scaled.clip(-32768, 32767).astype("<i2").tobytes()


def wav_header(rate: int) -> bytes:
    """44-byte mono 16-bit WAV header with unknown length (0xFFFFFFFF sizes).

    Lets a client start decoding at once; the data then follows as raw PCM.
    """
    byte_rate = rate * 2
    return (
        b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, byte_rate, 2, 16)
        + b"data" + struct.pack("<I", 0xFFFFFFFF)
    )
