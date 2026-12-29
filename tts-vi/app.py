"""Vietnamese TTS shim — an OpenAI-compatible ``/v1/audio/speech`` over gTTS.

Kokoro (the English TTS) has no Vietnamese voice, so the interview agent's
``tts_vi_*`` adapter points here instead. This is a temporary stand-in: gTTS
calls Google Translate's unofficial speech endpoint, so it can be rate-limited
or blocked at any time and must be swapped for a real TTS before production.

The LiveKit OpenAI TTS plugin picks its decoder from the response
``Content-Type`` and assumes 24 kHz mono, so every request is transcoded
through ffmpeg to exactly that. ``model`` and ``voice`` are accepted (and
ignored) so the agent's existing adapter works unchanged.
"""

import io
import logging
import os
import subprocess
import threading
import wave
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from gtts import gTTS
from gtts.tts import gTTSError
from pydantic import BaseModel, ConfigDict, Field

from audio import (
    compress_silences,
    join_pcm,
    split_segments,
    trim_pcm,
)

logger = logging.getLogger("tts-vi")

LANG = os.environ.get("TTS_LANG", "vi")
SAMPLE_RATE = 24000  # what the LiveKit OpenAI TTS plugin decodes at
CACHE_SIZE = int(os.environ.get("TTS_CACHE_SIZE", "256"))
# Strip the silence gTTS leaves at chunk edges and commas; TTS_TRIM=0 turns it
# off so the raw output can be A/B compared.
TRIM = os.environ.get("TTS_TRIM", "1").strip().lower() not in ("0", "false", "no", "off", "")
# Per-segment PCM is raw 24 kHz (~48 KB/s), so this cache is kept small.
SEG_CACHE_SIZE = int(os.environ.get("TTS_SEG_CACHE_SIZE", "128"))
# One pool shared by all requests caps concurrent gTTS calls at 4 overall.
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tts-seg")
GAP_MS = 60  # silence between rendered segments (0 when trimming is off)

# Encoded formats: ffmpeg output args + a Content-Type the plugin can decode.
# wav and pcm are produced separately from raw PCM (see _render).
_ENCODED: dict[str, tuple[list[str], str]] = {
    "mp3": (["-f", "mp3"], "audio/mpeg"),
    "opus": (["-f", "ogg", "-acodec", "libopus"], "audio/opus"),
    "aac": (["-f", "adts", "-acodec", "aac"], "audio/aac"),
    "flac": (["-f", "flac"], "audio/flac"),
}
_MEDIA_TYPES = {
    "wav": "audio/wav",
    "pcm": "audio/pcm",
    **{fmt: media for fmt, (_, media) in _ENCODED.items()},
}


class SpeechRequest(BaseModel):
    """The fields of OpenAI's speech request that this shim honours."""

    # The plugin also sends model, voice and stream_format; ignore them.
    model_config = ConfigDict(extra="ignore")

    input: str = Field(min_length=1, max_length=4096)
    response_format: Literal["mp3", "opus", "aac", "flac", "wav", "pcm"] = "mp3"
    speed: float = Field(default=1.0, ge=0.25, le=4.0)


def _ffmpeg(data: bytes, speed: float, out_args: list[str], in_args: list[str] | None = None) -> bytes:
    """Transcode audio to 24 kHz mono, optionally changing tempo."""
    # atempo only accepts 0.5-2.0 per filter; clamp rather than chain filters.
    tempo = [] if abs(speed - 1.0) < 1e-3 else ["-filter:a", f"atempo={min(max(speed, 0.5), 2.0)}"]
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", *(in_args or []), "-i", "pipe:0", *tempo,
         "-ar", str(SAMPLE_RATE), "-ac", "1", *out_args, "pipe:1"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout


_PCM_ARGS = ["-f", "s16le", "-acodec", "pcm_s16le"]


@lru_cache(maxsize=SEG_CACHE_SIZE)
def _segment_pcm(lang: str, chunk: str, speed: float) -> bytes:
    """One segment as 24 kHz mono PCM, trimmed when TTS_TRIM is on.

    Cached per (lang, chunk, speed): the same English term ("Docker") recurs
    across questions. Failures raise and are never cached.
    """
    buf = io.BytesIO()
    gTTS(chunk, lang=lang).write_to_fp(buf)
    pcm = _ffmpeg(buf.getvalue(), speed, _PCM_ARGS)
    if TRIM:
        pcm = trim_pcm(pcm, rate=SAMPLE_RATE)
        pcm = compress_silences(pcm, rate=SAMPLE_RATE)
    return pcm


def _synth_segment(segment: tuple[str, str], speed: float) -> tuple[bytes, bool]:
    """Render one ``(lang, chunk)`` -> ``(pcm, degraded)``.

    A failing English chunk retries as Vietnamese and is flagged ``degraded``
    so the caller does not cache the utterance with the wrong voice.
    """
    lang, chunk = segment
    if lang == "en":
        try:
            return _segment_pcm("en", chunk, speed), False
        except gTTSError as exc:
            # The failure itself is never cached (lru_cache skips exceptions).
            logger.warning("gTTS en failed, retrying chunk with vi voice: %s", exc)
            return _segment_pcm(LANG, chunk, speed), True
    return _segment_pcm(LANG, chunk, speed), False


_render_cache: "OrderedDict[tuple[str, str, float], bytes]" = OrderedDict()
_render_lock = threading.Lock()


def _render(text: str, fmt: str, speed: float) -> bytes:
    """Synthesize ``text`` in ``fmt``.

    Cached because the agent speaks the same intro and proctoring-reminder
    lines in every session — each cache hit is one less call to Google, which
    is this shim's main failure mode. Failures raise and are never cached, and
    neither is an utterance that needed the English->Vietnamese fallback.
    """
    key = (text, fmt, speed)
    with _render_lock:
        hit = _render_cache.get(key)
        if hit is not None:
            _render_cache.move_to_end(key)
            return hit
    audio, degraded = _render_uncached(text, fmt, speed)
    if not degraded:
        with _render_lock:
            _render_cache[key] = audio
            while len(_render_cache) > CACHE_SIZE:
                _render_cache.popitem(last=False)
    return audio


def _render_uncached(text: str, fmt: str, speed: float) -> tuple[bytes, bool]:
    """Render without the whole-text cache; ``degraded`` marks a fallback."""
    segments = split_segments(text)
    if not segments:
        segments = [("vi", text)]  # nothing speakable: let gTTS decide, as before
    if len(segments) == 1:
        results = [_synth_segment(segments[0], speed)]
    else:
        results = list(_POOL.map(lambda seg: _synth_segment(seg, speed), segments))
    parts = [pcm for pcm, _ in results]
    degraded = any(flag for _, flag in results)
    pcm = join_pcm(parts, rate=SAMPLE_RATE, gap_ms=GAP_MS if TRIM else 0)
    return _wrap(pcm, fmt), degraded


def _wrap(pcm: bytes, fmt: str) -> bytes:
    """Wrap joined 24 kHz mono PCM in the requested container."""
    if fmt in _ENCODED:
        # Speed is already applied per segment, so encode the joined PCM as-is.
        in_args = ["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1"]
        return _ffmpeg(pcm, 1.0, _ENCODED[fmt][0], in_args)
    if fmt == "pcm":
        return pcm
    # Wrap PCM ourselves: ffmpeg writing WAV to a pipe cannot seek back to
    # fill in the header sizes, and some decoders reject that.
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)
    return out.getvalue()


app = FastAPI(title="VoxHire Vietnamese TTS (gTTS shim)")


@app.get("/health")
def health() -> dict:
    """Liveness probe. Does not call Google, so it stays up when gTTS is blocked."""
    return {
        "status": "ok",
        "service": "tts-vi",
        "engine": "gtts",
        "lang": LANG,
        "en_voice": True,
        "trim": TRIM,
    }


@app.get("/v1/models")
def models() -> dict:
    """OpenAI-style model listing, for clients that probe it."""
    return {"object": "list", "data": [{"id": "tts-1", "object": "model", "owned_by": "gtts"}]}


@app.post("/v1/audio/speech")
def speech(req: SpeechRequest) -> Response:
    """Synthesize speech. A plain ``def`` so blocking gTTS runs in the threadpool."""
    text = req.input.strip()
    if not text:
        raise HTTPException(status_code=400, detail="input is empty")
    try:
        audio = _render(text, req.response_format, req.speed)
    except gTTSError as exc:
        logger.warning("gTTS upstream error: %s", exc)
        raise HTTPException(status_code=502, detail=f"gTTS upstream error: {exc}") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors="ignore")[:200]
        logger.warning("ffmpeg transcode failed: %s", detail)
        raise HTTPException(status_code=500, detail=f"transcode failed: {detail}") from exc
    # OpenAI sends x-request-id; without it the plugin logs a warning per utterance.
    return Response(
        content=audio,
        media_type=_MEDIA_TYPES[req.response_format],
        headers={"x-request-id": uuid4().hex},
    )
