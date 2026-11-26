"""The one worker process that runs `analyze_session` for the bridge route.

Why a separate (spawned) process and not a thread: MediaPipe / ffmpeg can abort the whole process (out of memory, a native
assert), and a native abort in a thread would take ai-services down with it. In a child it only breaks the pool: the route
answers 503, the pool is rebuilt, and the API keeps serving.

- `max_workers=1` and a thread lock: two analyses never run at once in one ai-services instance. Later requests wait on the
  lock in their own waiter threads (outside the timeout, so a queued request can never kill the running one).
- The child pins itself to at most `cpus` (2) CPUs BEFORE it creates the MediaPipe models, because the native threads
  inherit the affinity. The models and the voice embedder are loaded once per child and reused.
- Timeout: the stuck child is killed and the pool rebuilt. Crash (`BrokenProcessPool`): the pool is rebuilt.
- Privacy: only the request (ids, paths, times) goes to the child and the result (events, no frames) comes back.
"""
import asyncio
import logging
import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from concurrent.futures.process import BrokenProcessPool
from importlib import import_module
from typing import Any

from app.proctor.video.analyze import AnalyzeRequest, AnalyzeResult

logger = logging.getLogger(__name__)

MAX_CPUS = 2


class PoolFailure(Exception):
    """The analysis did not finish (timeout, crash of the child, or an error in it); `reason` is a short token."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def pin_cpus(cpus: int = MAX_CPUS) -> None:
    """Limit this process (and the threads it starts later) to the first `cpus` CPUs it is allowed to use."""
    if not hasattr(os, "sched_setaffinity") or not hasattr(os, "sched_getaffinity"):
        return
    try:
        allowed = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, set(allowed[:cpus]))
    except OSError as exc:
        logger.warning("proctor pool: could not pin CPUs (%s)", type(exc).__name__)


_WORKER: dict[str, Any] = {}


def _init_worker(model_dir: str, voice_model: str, analyze_ref: str | None, cpus: int) -> None:
    """Runs once in the child: pin CPUs first, then load the models (or, in tests, the named stand-in)."""
    pin_cpus(cpus)
    if analyze_ref:  # test hook: "package.module:function" replaces analyze_session, no models are loaded
        module, _, name = analyze_ref.partition(":")
        _WORKER.update(analyze=getattr(import_module(module), name), models=None, embedder=None)
        return
    from app.proctor.video.analyze import analyze_session
    from app.proctor.video.features import VisionModels
    from app.proctor.voice_embed import VoiceEmbedder

    _WORKER.update(analyze=analyze_session, models=VisionModels.load(model_dir),
                   embedder=VoiceEmbedder.load(voice_model) if voice_model else None)


def _run(request_json: str, media_root: str) -> dict:
    req = AnalyzeRequest.model_validate_json(request_json)
    return _WORKER["analyze"](req, media_root, _WORKER["models"], _WORKER["embedder"]).model_dump()


class AnalyzePool:
    """One spawned worker process, created on first use and rebuilt after a crash or a timeout."""

    def __init__(self, model_dir: str = "", voice_model: str = "", analyze_ref: str | None = None,
                 cpus: int = MAX_CPUS) -> None:
        self._args = (model_dir, voice_model, analyze_ref, cpus)
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()  # a thread lock, so it holds across event loops too
        # Own threads for the waiting requests: they must never use up the default executor (the 4.5 s follow-up needs it)
        self._waiters = ThreadPoolExecutor(max_workers=4, thread_name_prefix="proctor-analyze-wait")

    def _executor(self) -> ProcessPoolExecutor:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                                             initializer=_init_worker, initargs=self._args)
        return self._pool

    def _discard(self, kill: bool) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        if kill:
            for proc in list(getattr(pool, "_processes", {}).values()):  # no public API to stop a running task
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001 - already gone
                    pass
        pool.shutdown(wait=False, cancel_futures=True)

    def close(self) -> None:
        """Stop the child (tests, shutdown)."""
        self._discard(kill=True)
        self._waiters.shutdown(wait=False)

    def _run_blocking(self, req: AnalyzeRequest, media_root: str, timeout: float) -> dict:
        with self._lock:  # one analysis at a time; waiting here is outside the timeout
            try:
                return self._executor().submit(_run, req.model_dump_json(), media_root).result(timeout)
            except FuturesTimeout:
                self._discard(kill=True)
                raise PoolFailure("timeout") from None
            except BrokenProcessPool:
                self._discard(kill=True)
                raise PoolFailure("worker_crashed") from None
            except Exception as exc:  # noqa: BLE001 - an error inside the child; the child itself is still fine
                raise PoolFailure(type(exc).__name__) from None

    async def run(self, req: AnalyzeRequest, media_root: str, timeout: float) -> AnalyzeResult:
        """Analyse one phase in the child. Raises `PoolFailure` on timeout, crash or any error inside the child."""
        data = await asyncio.get_running_loop().run_in_executor(self._waiters, self._run_blocking, req, media_root, timeout)
        return AnalyzeResult.model_validate(data)
