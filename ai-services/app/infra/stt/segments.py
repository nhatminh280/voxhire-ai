"""Timed transcript of one speaker's audio track (SOW-13 §5.4).

A human-led call records every participant's microphone on its own; after
the call the backend sends each track here and merges the results by
speaker. The track is decoded to 16 kHz mono as in ``batch`` (samples are
counted, not container timestamps: a browser webm has no cues), cut into
consecutive windows of at most ``WINDOW_S`` — one STT request each, so a
long track never exceeds what the STT server accepts — and every window's
segments are moved onto the track's clock. Decoding runs one window at a
time, so a long track is never held in memory as PCM.
"""

import asyncio
import io
import logging
from collections.abc import Awaitable, Callable, Iterator

import av

from app.infra.stt.batch import MIN_SECONDS, RATE, _wav

logger = logging.getLogger(__name__)

WINDOW_S = 600.0  # ≤ 10 minutes per STT request

# Whisper's own "this was silence" rule: a segment it is unsure holds speech
# AND whose words it is unsure of is dropped (a mic track is mostly silence
# while the other side talks, and Whisper invents text for silence).
NO_SPEECH_PROB = 0.6
LOW_AVG_LOGPROB = -1.0

Window = tuple[float, float, bytes]  # (offset_s, duration_s, 16 kHz mono WAV)
# (wav, language) -> {"text": str, "segments": [{start, end, text, ...}] | None}
Transcribe = Callable[[bytes, str], Awaitable[dict]]


def windows(recording: bytes, window_s: float | None = None, rate: int = RATE) -> Iterator[Window]:
    """Each consecutive ``≤ window_s`` window of the recording's audio.

    A corrupt tail (the tab closed mid-write) ends the audio where it breaks.
    Raises ``ValueError`` (on the first step) when the recording cannot be
    opened or has no audio stream.
    """
    window_s = window_s or WINDOW_S
    try:
        container = av.open(io.BytesIO(recording))
    except av.FFmpegError as exc:
        raise ValueError(f"unreadable recording: {exc}") from exc
    size = int(window_s * rate) * 2  # bytes of s16 mono per window
    with container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError("the recording has no audio")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        pending = bytearray()
        offset = 0.0
        for pcm in _pcm(container, stream, resampler):
            pending += pcm
            while len(pending) >= size:
                yield offset, size / 2 / rate, _wav(bytes(pending[:size]), rate)
                del pending[:size]
                offset += size / 2 / rate
        if pending:
            yield offset, len(pending) / 2 / rate, _wav(bytes(pending), rate)


def _pcm(container, stream, resampler) -> Iterator[bytes]:
    try:
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                yield out.to_ndarray().tobytes()
    except av.FFmpegError as exc:  # keep what was decoded before the break
        logger.warning("audio track decode stopped early: %s", exc)
    for out in resampler.resample(None):  # flush
        yield out.to_ndarray().tobytes()


def _silent(seg: dict) -> bool:
    try:
        return (float(seg.get("no_speech_prob") or 0.0) > NO_SPEECH_PROB
                and float(seg.get("avg_logprob") or 0.0) < LOW_AVG_LOGPROB)
    except (TypeError, ValueError):
        return False


def place(result: dict, offset: float, duration: float) -> list[dict]:
    """One window's STT result on the track clock.

    Its segments shifted by ``offset`` (clamped to the window, silence and
    empty texts dropped) or — when the STT gave no segments — one segment
    spanning the whole window with its text.
    """
    out = []
    for seg in result.get("segments") or []:
        text = str(seg.get("text") or "").strip()
        if not text or _silent(seg):
            continue
        start = min(max(0.0, float(seg.get("start") or 0.0)), duration)
        end = min(max(start, float(seg.get("end") or start)), duration)
        out.append({"start": round(offset + start, 2), "end": round(offset + end, 2), "text": text})
    if out or result.get("segments"):
        return out
    text = str(result.get("text") or "").strip()
    if not text:
        return []
    return [{"start": round(offset, 2), "end": round(offset + duration, 2), "text": text}]


async def transcribe_track(recording: bytes, language: str, transcribe: Transcribe,
                           window_s: float | None = None) -> tuple[list[dict], list[dict]]:
    """(segments, failed windows) of a whole track, in seconds from its start.

    A window shorter than ``MIN_SECONDS`` holds no word and is not sent; a
    window whose STT call fails is reported as ``{start, end}`` and skipped.
    Raises ``ValueError`` for a track that cannot be decoded at all.
    """
    source = windows(recording, window_s)
    segments: list[dict] = []
    failed: list[dict] = []
    while True:
        # One decode step per window in a worker thread: the loop stays free.
        window = await asyncio.to_thread(next, source, None)
        if window is None:
            break
        offset, duration, wav = window
        if duration < MIN_SECONDS:
            continue
        try:
            result = await transcribe(wav, language)
        except Exception as exc:  # noqa: BLE001 - reported per window; the backend retries
            logger.warning("stt window at %.0f s failed: %s", offset, str(exc)[:160])
            failed.append({"start": round(offset, 2), "end": round(offset + duration, 2)})
            continue
        segments.extend(place(result, offset, duration))
    return segments, failed
