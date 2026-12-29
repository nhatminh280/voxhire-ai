"""Vietnamese TTS service: an OpenAI-compatible ``/v1/audio/speech`` over VieNeu-TTS.

The interview worker's ``tts_vi_*`` adapter (LiveKit's OpenAI TTS plugin)
points here. Audio is STREAMED: the first bytes leave as soon as VieNeu
produces its first frame, as 24 kHz mono s16le (``pcm``), or ``wav`` with an
unknown-length header first. The text arrives already normalized by the
worker and is used as-is.

Concurrency: one synthesis at a time. A single worker thread runs the model
(a CPU core budget serves one real-time stream; see the README), so requests
queue behind each other and a dropped client stops its synthesis between two
audio chunks. Text is never logged, only its length.

Hangs: no first audio in ``first_audio_timeout`` -> 503; no next chunk in
``chunk_timeout`` mid-stream -> the response is aborted with an error (the
client sees a failure, not a clean end); a synthesis silent for ``stall_after``
-> ``/health`` is 503 (the model thread cannot be interrupted).
"""

import asyncio
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from audio import StreamTrimmer, float_to_pcm16, wav_header

logger = logging.getLogger("tts-vieneu")

OUT_RATE = 24000  # what the LiveKit OpenAI TTS plugin decodes at
DEFAULT_MODEL_ID = "pnnbao-ump/VieNeu-TTS-v3-Turbo"
MAX_INPUT_CHARS = 4096
_FORMATS = {"pcm": "audio/pcm", "wav": "audio/wav"}
# Voice names the worker may send that mean "use this service's default voice"
# (tts_vi_voice is "main" for the gTTS shim).
_DEFAULT_VOICE_ALIASES = {"", "main", "default"}


class SpeechRequest(BaseModel):
    """The fields of OpenAI's speech request that this service reads.

    ``model``, ``speed``, ``stream_format`` and anything else are accepted and
    ignored (VieNeu has no speed control), so the plugin's request never fails.
    """

    model_config = ConfigDict(extra="ignore")

    input: str
    voice: str | None = None
    response_format: str = "wav"


def _env_seconds(name: str, default: float) -> Callable[[], float]:
    """Default factory reading a seconds value from the environment at creation."""
    return lambda: float(os.environ.get(name, default))


@dataclass
class AppState:
    """What the endpoints share: the loaded engine and the single model thread."""

    engine: object | None = None
    model: str = DEFAULT_MODEL_ID
    load_error: str | None = None
    # Longest wait for the first audio (queue + model), and for each next chunk.
    # A stalled engine then fails the request instead of leaving the worker
    # waiting on its own (longer) timeout; both stay below the worker's 4 s
    # read timeout on this service.
    first_audio_timeout: float = field(
        default_factory=_env_seconds("FIRST_AUDIO_TIMEOUT_S", 3.0)
    )
    chunk_timeout: float = field(default_factory=_env_seconds("CHUNK_TIMEOUT_S", 3.0))
    # A synthesis that has produced nothing for this long means the model
    # thread is wedged: /health turns 503 (the thread cannot be interrupted).
    stall_after: float = field(default_factory=_env_seconds("STALL_AFTER_S", 15.0))
    # Monotonic time of the last sign of life of the running synthesis
    # (start, or an engine chunk); None while idle.
    last_progress: float | None = None
    executor: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="vieneu"
        )
    )

    def stalled(self) -> bool:
        started = self.last_progress
        return started is not None and time.monotonic() - started > self.stall_after


class SynthesisFailed(RuntimeError):
    """The engine failed after the response had started (no text in the message)."""


class SynthesisStalled(RuntimeError):
    """The engine produced no chunk for ``chunk_timeout`` seconds mid-stream."""


class _Resampler:
    """Engine rate -> 24 kHz, chunk by chunk with carried filter state (soxr)."""

    def __init__(self, rate: int) -> None:
        self._stream = None
        if rate != OUT_RATE:
            import soxr  # only needed when the engine is not already 24 kHz

            self._stream = soxr.ResampleStream(
                rate, OUT_RATE, 1, dtype="float32", quality="HQ"
            )

    def __call__(self, chunk: np.ndarray, last: bool = False) -> np.ndarray:
        if self._stream is None:
            return chunk
        return self._stream.resample_chunk(
            np.asarray(chunk, dtype=np.float32), last=last
        )


class _Job:
    """One synthesis: the producer thread fills ``queue``, the response drains it."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.queue: "asyncio.Queue[tuple[str, object]]" = asyncio.Queue()
        self.cancel = threading.Event()

    def put(self, kind: str, value: object = None) -> None:
        try:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, (kind, value))
        except RuntimeError:  # the event loop is gone: stop producing
            self.cancel.set()


def _synthesize(
    state: AppState,
    job: _Job,
    text: str,
    voice: str,
    rid: str,
    submitted: float,
) -> None:
    """Producer thread body: engine audio -> 24 kHz s16 -> trimmed -> queue."""
    started = time.perf_counter()
    first_at = None
    samples_out = 0
    failed = None
    stream = None
    try:
        if job.cancel.is_set():
            return
        state.last_progress = time.monotonic()
        engine = state.engine
        trimmer = StreamTrimmer(rate=OUT_RATE)
        resampler = _Resampler(engine.sample_rate)
        stream = engine.stream(text, voice)

        def emit(pcm: bytes) -> None:
            nonlocal first_at, samples_out
            if pcm:
                if first_at is None:
                    first_at = time.perf_counter()
                samples_out += len(pcm) // 2
                job.put("data", pcm)

        for chunk in stream:
            state.last_progress = time.monotonic()
            if job.cancel.is_set():
                return
            emit(trimmer.feed(float_to_pcm16(resampler(chunk))))
        tail = resampler(np.zeros(0, dtype=np.float32), last=True)
        if len(tail):
            emit(trimmer.feed(float_to_pcm16(tail)))
        emit(trimmer.finish())
    except Exception as exc:  # the message may contain text: log the type only
        failed = type(exc).__name__
        job.put("error", failed)
    finally:
        if stream is not None and hasattr(stream, "close"):
            stream.close()
        state.last_progress = None
        job.put("end")
        done = time.perf_counter()
        seconds = samples_out / OUT_RATE
        logger.info(
            "%s done: len=%d voice=%s wait=%.0fms ttfa=%s audio=%.2fs rtf=%s%s",
            rid,
            len(text),
            voice,
            (started - submitted) * 1000,
            f"{(first_at - started) * 1000:.0f}ms" if first_at else "-",
            seconds,
            f"{(done - started) / seconds:.2f}" if seconds else "-",
            f" error={failed}" if failed else "",
        )


async def open_stream(
    state: AppState, text: str, voice: str, fmt: str, rid: str
) -> AsyncIterator[bytes]:
    """Start a synthesis; return the body once the FIRST audio is ready.

    Failing here (engine error, or nothing audible) gives the caller a real
    error status instead of a 200 with an empty body, which is what lets the
    worker's fallback adapter react quickly. The first yielded item holds the
    WAV header (when asked for) plus the first audio chunk.
    """
    job = _Job(asyncio.get_running_loop())
    logger.info("%s start: len=%d fmt=%s voice=%s", rid, len(text), fmt, voice)
    state.executor.submit(
        _synthesize, state, job, text, voice, rid, time.perf_counter()
    )
    try:
        kind, value = await asyncio.wait_for(
            job.queue.get(), state.first_audio_timeout
        )
    except asyncio.TimeoutError:
        job.cancel.set()
        logger.error("%s no audio within %.1fs", rid, state.first_audio_timeout)
        raise HTTPException(503, "no audio in time") from None
    if kind != "data":
        job.cancel.set()
        if kind == "error":
            raise HTTPException(500, "synthesis failed")
        raise HTTPException(500, "synthesis produced no audio")
    prefix = wav_header(OUT_RATE) if fmt == "wav" else b""

    async def body() -> AsyncIterator[bytes]:
        try:
            yield prefix + value
            while True:
                try:
                    kind, item = await asyncio.wait_for(
                        job.queue.get(), state.chunk_timeout
                    )
                except asyncio.TimeoutError:
                    logger.error(
                        "%s no chunk for %.1fs, aborting", rid, state.chunk_timeout
                    )
                    raise SynthesisStalled("no audio chunk in time") from None
                if kind == "data":
                    yield item
                elif kind == "error":
                    # Raise, do not end cleanly: the client must see a failed
                    # response, not a sentence that silently stops.
                    raise SynthesisFailed("synthesis failed")
                else:
                    return
        finally:
            job.cancel.set()  # the client left or we are done: stop the engine

    return body()


def create_app(
    loader: Callable[[], object],
    *,
    model: str | None = None,
    first_audio_timeout: float | None = None,
    chunk_timeout: float | None = None,
    stall_after: float | None = None,
) -> FastAPI:
    """Build the app; ``loader`` returns the engine and runs in the background."""
    state = AppState(model=model or os.environ.get("VIENEU_MODEL_ID", DEFAULT_MODEL_ID))
    if first_audio_timeout is not None:
        state.first_audio_timeout = first_audio_timeout
    if chunk_timeout is not None:
        state.chunk_timeout = chunk_timeout
    if stall_after is not None:
        state.stall_after = stall_after

    async def load() -> None:
        try:
            state.engine = await asyncio.get_running_loop().run_in_executor(
                None, loader
            )
            logger.info("engine ready: model=%s", state.model)
        except Exception as exc:
            state.load_error = type(exc).__name__
            logger.error("engine failed to load: %s", state.load_error)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not logging.getLogger().handlers:  # uvicorn only configures its own
            logging.basicConfig(
                level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            )
        task = asyncio.create_task(load())  # health answers while this runs
        try:
            yield
        finally:
            task.cancel()
            state.executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="VoxHire Vietnamese TTS (VieNeu)", lifespan=lifespan)
    app.state.tts = state

    @app.exception_handler(RequestValidationError)
    async def _bad_request(_request: Request, _exc: RequestValidationError):
        return JSONResponse({"error": "invalid request body"}, status_code=400)

    @app.get("/health")
    def health() -> JSONResponse:
        """200 once the model is loaded and the engine thread is alive, else 503.

        A 503 (still loading, failed to load, or wedged in a synthesis that
        produced nothing for ``stall_after`` seconds) makes the compose
        healthcheck report unhealthy. ``error`` is a type name or "stalled",
        never a message.
        """
        body = {
            "status": "ok",
            "service": "tts-vieneu",
            "engine": "vieneu",
            "model": state.model,
            "ready": state.engine is not None,
        }
        error = state.load_error
        if state.engine is not None and state.stalled():
            error = "stalled"
        if state.engine is None or error == "stalled":
            body.update(status="unavailable", ready=False, error=error)
            return JSONResponse(body, status_code=503)
        return JSONResponse(body)

    @app.post("/v1/audio/speech")
    async def speech(req: SpeechRequest) -> StreamingResponse:
        fmt = req.response_format.strip().lower()
        if fmt not in _FORMATS:
            raise HTTPException(400, "response_format must be 'pcm' or 'wav'")
        if not req.input.strip():
            raise HTTPException(400, "input is empty")
        if len(req.input) > MAX_INPUT_CHARS:
            raise HTTPException(400, f"input is longer than {MAX_INPUT_CHARS} characters")
        engine = state.engine
        if engine is None:
            raise HTTPException(503, "model is still loading")
        wanted = (req.voice or "").strip()
        if wanted.lower() in _DEFAULT_VOICE_ALIASES:
            voice = engine.default_voice
        else:
            voice = engine.resolve_voice(wanted)
            if voice is None:
                raise HTTPException(400, "unknown voice")
        rid = uuid.uuid4().hex[:12]
        body = await open_stream(state, req.input, voice, fmt, rid)
        # x-request-id: the LiveKit plugin warns on every response without it.
        return StreamingResponse(
            body,
            media_type=_FORMATS[fmt],
            headers={"x-request-id": rid, "cache-control": "no-store"},
        )

    return app


def _load_engine_from_env() -> object:
    from engine import VieneuEngine  # heavy import, kept out of module import

    return VieneuEngine.from_env()


app = create_app(_load_engine_from_env)
