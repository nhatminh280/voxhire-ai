"""Pure text/PCM helpers for the tts-vi shim (stdlib only, no gTTS).

Kept apart from ``app.py`` so they can be unit-tested without gTTS, ffmpeg or
a network. PCM is 16-bit signed little-endian mono, as produced by ffmpeg's
``-f s16le``; silence is detected on 10 ms windows by RMS level in dBFS.
"""

import array
import math
import re
import sys

_EN_SPAN_RE = re.compile(r"<en>(.*?)</en>", re.DOTALL)
# Defensive: drop any stray/unbalanced tag the span pass did not consume.
_STRAY_TAG_RE = re.compile(r"</?en>")
_WS_RE = re.compile(r"\s+")

_WINDOW_MS = 10
_FULL_SCALE = 32768.0


def _clean(chunk: str) -> str:
    """Remove stray tags and collapse whitespace."""
    return _WS_RE.sub(" ", _STRAY_TAG_RE.sub(" ", chunk)).strip()


def has_speech(chunk: str) -> bool:
    """True when ``chunk`` has at least one letter or digit to speak."""
    return any(ch.isalnum() for ch in chunk)


def split_segments(text: str) -> list[tuple[str, str]]:
    """Split ``text`` on ``<en>...</en>`` into ``("vi"|"en", chunk)`` pairs.

    Untagged text is one ``vi`` segment. Stray or unbalanced tags are dropped,
    empty and speechless chunks (only punctuation) are dropped BEFORE merging,
    and neighbouring chunks of the same language are merged (joined with one
    space), so "Docker, pandas" becomes one English chunk and each gTTS call
    covers as much as possible.
    """
    raw: list[tuple[str, str]] = []
    pos = 0
    for match in _EN_SPAN_RE.finditer(text):
        raw.append(("vi", text[pos:match.start()]))
        raw.append(("en", match.group(1)))
        pos = match.end()
    raw.append(("vi", text[pos:]))

    merged: list[tuple[str, str]] = []
    for lang, chunk in raw:
        chunk = _clean(chunk)
        if not has_speech(chunk):
            continue
        if merged and merged[-1][0] == lang:
            merged[-1] = (lang, f"{merged[-1][1]} {chunk}")
        else:
            merged.append((lang, chunk))
    return merged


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


def trim_pcm(
    pcm: bytes, *, rate: int, threshold_db: float = -40, keep_ms: int = 40
) -> bytes:
    """Strip leading/trailing silence, keeping ``keep_ms`` of it on each side.

    A chunk that is silent throughout becomes ``b""``.
    """
    samples = _samples(pcm)
    win = _win(rate)
    silent = _window_flags(samples, win, threshold_db)
    loud = [i for i, is_silent in enumerate(silent) if not is_silent]
    if not loud:
        return b""
    keep = rate * keep_ms // 1000
    start = max(0, loud[0] * win - keep)
    end = min(len(samples), (loud[-1] + 1) * win + keep)
    return _to_bytes(samples[start:end])


def compress_silences(
    pcm: bytes, *, rate: int, max_ms: int = 220, threshold_db: float = -40
) -> bytes:
    """Shorten every internal silence longer than ``max_ms`` to ``max_ms``.

    gTTS renders each punctuation-split chunk separately and concatenates the
    results, leaving ~0.5 s of silence at every comma. Silence at the very
    start or end is left to ``trim_pcm``.
    """
    samples = _samples(pcm)
    win = _win(rate)
    silent = _window_flags(samples, win, threshold_db)
    max_win = max(1, rate * max_ms // 1000 // win)

    out = array.array("h")
    i = 0
    n_win = len(silent)
    while i < n_win:
        if not silent[i]:
            out.extend(samples[i * win:(i + 1) * win])
            i += 1
            continue
        j = i
        while j < n_win and silent[j]:
            j += 1
        internal = i > 0 and j < n_win
        run_end = j
        if internal and (j - i) > max_win:
            run_end = i + max_win
        out.extend(samples[i * win:min(run_end * win, len(samples))])
        i = j
    return _to_bytes(out)


def join_pcm(parts: list[bytes], *, rate: int, gap_ms: int = 60) -> bytes:
    """Concatenate non-empty PCM parts with ``gap_ms`` of silence between."""
    parts = [p for p in parts if p]
    gap = bytes(2 * (rate * gap_ms // 1000))
    return gap.join(parts)
