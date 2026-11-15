"""Batch STT from a session recording (SOW-08 §3, SOW-09, task 3.15).

When live STT lost an answer (``transcript_status=pending_offline``), the
backend sends the recording and each such answer's time range (seconds from
the recording start); every range is cut out, turned into 16 kHz mono WAV
and transcribed by the same Whisper the interview uses.

Decoding counts samples instead of trusting container timestamps: a browser
MediaRecorder webm has no cues and only coarse pts, but its audio is
continuous. Only the samples inside a range are kept, so a long recording
is never held in memory as PCM.
"""

import io
import wave
from collections.abc import Awaitable, Callable

import av

RATE = 16_000

Transcribe = Callable[[bytes, str], Awaitable[str]]  # (wav, language) -> text


def cut_ranges(recording: bytes, ranges: dict[str, tuple[float, float]],
               rate: int = RATE) -> dict[str, bytes]:
    """16-bit mono WAV of each ``{id: (start_s, end_s)}`` range of the recording's audio.

    A range past the end of the audio is cut short (empty when it starts after the end).
    Raises ``ValueError`` when the recording has no decodable audio."""
    buffers = {rid: bytearray() for rid in ranges}
    try:
        container = av.open(io.BytesIO(recording))
    except av.FFmpegError as exc:
        raise ValueError(f"unreadable recording: {exc}") from exc
    with container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError("the recording has no audio")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        done = 0  # samples emitted so far = the recording clock
        last = max((end for _s, end in ranges.values()), default=0.0)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                done = _keep(out.to_ndarray().tobytes(), done, ranges, buffers, rate)
            if done / rate > last:
                break
        for out in resampler.resample(None):  # flush
            done = _keep(out.to_ndarray().tobytes(), done, ranges, buffers, rate)
    return {rid: _wav(bytes(buf), rate) for rid, buf in buffers.items()}


def _keep(pcm: bytes, done: int, ranges: dict[str, tuple[float, float]],
          buffers: dict[str, bytearray], rate: int) -> int:
    n = len(pcm) // 2
    for rid, (start, end) in ranges.items():
        a = max(done, int(start * rate))
        b = min(done + n, int(end * rate))
        if a < b:
            buffers[rid] += pcm[(a - done) * 2:(b - done) * 2]
    return done + n


def _wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


MIN_SECONDS = 0.3  # shorter than this holds no word: not sent to STT


async def transcribe_ranges(cuts: dict[str, bytes], language: str,
                            transcribe: Transcribe) -> tuple[dict[str, str], list[str]]:
    """(texts by id, ids that failed). An almost empty cut is an empty text, not a failure."""
    texts: dict[str, str] = {}
    failed: list[str] = []
    for rid, audio in cuts.items():
        if (len(audio) - 44) / (2 * RATE) < MIN_SECONDS:
            texts[rid] = ""
            continue
        try:
            texts[rid] = (await transcribe(audio, language)).strip()
        except Exception:  # noqa: BLE001 - reported per answer; the backend retries later
            failed.append(rid)
    return texts, failed
