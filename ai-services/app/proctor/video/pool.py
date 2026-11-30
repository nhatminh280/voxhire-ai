"""The one worker process that runs `analyze_session` for the bridge route.

Why a separate (spawned) process and not a thread: MediaPipe / ffmpeg can abort the whole process (out of memory, a native
assert), and a native abort in a thread would take ai-services down with it. In a child it only breaks the pool: the route
answers 503, the pool is rebuilt, and the API keeps serving.

- `max_workers=1` and a thread lock: two analyses never run at once in one ai-services instance. Later requests wait on the
  lock in their own waiter threads (a waiter that gives up never touches the running child).
- The child pins every one of its threads to at most `cpus` (2) CPUs BEFORE it creates the vision models (threads
  inherit the affinity), and is spawned with OPENBLAS/OMP/MKL_NUM_THREADS = `cpus` (numpy's BLAS threads start at import). The models and the voice embedder are loaded once per child and reused.
- Timeout: one deadline per request covers the wait for the lock too (a waiter that runs out of time answers 503 and never
  touches the running child); the stuck running child is killed and the pool rebuilt. A run that got the lock with at
  least `TOO_SLOW_SHARE` of its budget left and still overran is "too_slow" (a retry would not help), else "timeout".
  Crash (`BrokenProcessPool`): the pool is rebuilt.
- Privacy: only the request (ids, paths, times) goes to the child and the result (events, no frames) comes back.
"""
import asyncio
import contextlib
import logging
import multiprocessing
import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from concurrent.futures.process import BrokenProcessPool
from importlib import import_module
from typing import Any

from app.proctor.video.analyze import AnalyzeRequest, AnalyzeResult

logger = logging.getLogger(__name__)

MAX_CPUS = 2
TOO_SLOW_SHARE = 0.9  # (Claude chọn) budget share left when the lock was taken: an overrun then is the analysis itself


class PoolFailure(Exception):
    """The analysis did not finish (timeout, crash of the child, or an error in it); `reason` is a short token."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _core_of(cpu: int) -> tuple[str, str] | None:
    """(package, core) of a CPU from sysfs, or None when the topology cannot be read (not Linux, a restricted /sys)."""
    base = f"/sys/devices/system/cpu/cpu{cpu}/topology/"
    try:
        with open(base + "physical_package_id") as pkg, open(base + "core_id") as core:
            return pkg.read().strip(), core.read().strip()
    except OSError:
        return None


def pick_cpus(allowed, cpus: int, core_of=_core_of) -> set[int]:
    """`cpus` of the `allowed` CPUs, one per physical core first, then their hyper-threads when cores run out.

    Two hyper-threads of one core share its execution units: on an i5-13500HX CPUs 0 and 1 are one core, and the phone
    model alone took 290 ms a frame there against 180 ms on two cores (30/11). Topology unknown for any CPU: the first
    `cpus`."""
    order = sorted(allowed)
    cores = [core_of(c) for c in order]
    if any(k is None for k in cores):
        return set(order[:cpus])
    seen, first, rest = set(), [], []
    for c, k in zip(order, cores):
        (rest if k in seen else first).append(c)
        seen.add(k)
    return set((first + rest)[:cpus])


def pin_cpus(cpus: int = MAX_CPUS) -> None:
    """Limit this process to `cpus` of the CPUs it is allowed to use (`pick_cpus`), on EVERY thread that exists now.

    On Linux `sched_setaffinity(0, ...)` changes only the calling thread; threads started later inherit it, but the BLAS
    threads numpy starts at import time already exist. So the mask is applied to each tid in /proc/self/task."""
    if not hasattr(os, "sched_setaffinity") or not hasattr(os, "sched_getaffinity"):
        return
    try:
        mask = pick_cpus(os.sched_getaffinity(0), cpus, _core_of)  # looked up at call time (tests replace it)
        try:
            tids = [int(t) for t in os.listdir("/proc/self/task")]
        except (OSError, ValueError):
            tids = [0]
        for tid in tids:
            try:
                os.sched_setaffinity(tid, mask)
            except OSError:  # the thread ended meanwhile
                pass
    except OSError as exc:
        logger.warning("proctor pool: could not pin CPUs (%s)", type(exc).__name__)


_BLAS_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


@contextlib.contextmanager
def _child_env(cpus: int):
    """Set the BLAS thread counts in `os.environ` while the child is spawned (spawn copies the environment), then put
    them back: the parent's own numpy is already loaded and must not change."""
    old = {k: os.environ.get(k) for k in _BLAS_VARS}
    os.environ.update({k: str(cpus) for k in _BLAS_VARS})
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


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
            killer = getattr(pool, "kill_workers", None)  # public on Python 3.14+
            try:
                if killer is not None:
                    killer()
                else:
                    for proc in list((getattr(pool, "_processes", None) or {}).values()):
                        proc.kill()
            except Exception:  # noqa: BLE001 - already gone
                pass
        pool.shutdown(wait=False, cancel_futures=True)

    def close(self) -> None:
        """Stop the child (tests, shutdown)."""
        self._discard(kill=True)
        self._waiters.shutdown(wait=False)

    def _submit(self, request_json: str, media_root: str):
        """Submit to the child (spawned here on first use, with the BLAS thread counts set); once more with a fresh pool
        when the child had died while idle (the break shows at submit, before any work ran)."""
        for attempt in (0, 1):
            try:
                with _child_env(self._args[3]):
                    return self._executor().submit(_run, request_json, media_root)
            except BrokenProcessPool:
                self._discard(kill=True)
                if attempt:
                    raise PoolFailure("worker_crashed") from None

    def _run_blocking(self, req: AnalyzeRequest, media_root: str, deadline: float, budget: float) -> dict:
        """`deadline` (time.monotonic) covers the whole request: the wait for the lock AND the analysis; `budget` is its
        whole length, to tell a queue-caused overrun ("timeout") from a too slow analysis ("too_slow")."""
        if not self._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):  # one analysis at a time
            raise PoolFailure("busy")  # a waiter that gives up never touches the running child
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PoolFailure("busy")
            try:
                return self._submit(req.model_dump_json(), media_root).result(remaining)
            except FuturesTimeout:
                self._discard(kill=True)
                raise PoolFailure("too_slow" if remaining >= TOO_SLOW_SHARE * budget else "timeout") from None
            except BrokenProcessPool:
                self._discard(kill=True)
                raise PoolFailure("worker_crashed") from None
            except PoolFailure:
                raise
            except Exception as exc:  # noqa: BLE001 - an error inside the child; the child itself is still fine
                raise PoolFailure(type(exc).__name__) from None
        finally:
            self._lock.release()

    async def run(self, req: AnalyzeRequest, media_root: str, timeout: float) -> AnalyzeResult:
        """Analyse one phase in the child. `timeout` is the budget of the whole request, queue time included. Raises
        `PoolFailure` on timeout / too_slow, a busy worker, a crash of the child or any error inside it."""
        deadline = time.monotonic() + timeout
        data = await asyncio.get_running_loop().run_in_executor(self._waiters, self._run_blocking, req, media_root, deadline,
                                                                timeout)
        return AnalyzeResult.model_validate(data)
