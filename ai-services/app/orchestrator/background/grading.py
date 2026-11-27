"""Durable grading queue and the loop that grades several sessions at once (plan đợt 3, Task 6; spec 8.1).

A v2 session in ``evaluating`` (or a regrade in ``completed``) records one ``SlowJob(kind="evaluation")``.
``SessionStore`` packs its evidence and puts it here (``enqueue``, idempotent per ``(session_id, evidence_version)``),
under the session's lock. ``GraderLoop`` claims jobs under a lease, runs ``InspectorPort.evaluate_session`` in its own
threads (never in the event loop, never under a lock) and sends the result back with
``SessionStore.send(caller="job")``: ``evaluation_done``, or ``evaluation_failed`` once the attempts are spent. The FSM
refuses a result whose job was replaced (stale), so a job graded twice still gives one report.

Row states: ``queued`` (``lease_until`` = not before, or null), ``running`` (``lease_until`` = lease end; an expired
lease is claimed again and the lost run counts as a failed attempt, ``lease_expired``), ``done``, ``failed`` (attempts
spent, or too old), ``superseded`` (a newer evidence version of the session was queued before this one ran).
``attempts`` counts failed attempts; a rate limit (``RateLimited``) waits without counting one, but a job still not
graded ``GRADER_MAX_AGE_S`` after its first try ended without a result (``first_tried_at``: a failed or rate-limited
attempt, or a lost lease) fails (``max_age``). A provider that refuses every call (``ProviderUnavailable``: no credit,
a bad key) pauses the whole queue and counts neither an attempt nor age (it resets ``first_tried_at`` to null, so the
age clock restarts at the next failed try after recovery; ``attempts`` still bound the job): the sessions are graded by
themselves once it is fixed. A provider that alternates 429 and refusals therefore keeps a job waiting with no bound
(chosen: wait until the provider is fixed). Time spent waiting in the queue, or a hand-back at shutdown
(``release``), does not start that clock. Times are epoch seconds on the app's clock (never the database clock).
Queue methods are synchronous; callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from pydantic import ValidationError

from app.contracts import EvaluationContract, SessionEvidence, SlowJob
from app.contracts.evidence import EvidenceIntegrity
from app.orchestrator.background.sweeper import log_failure_count
from app.orchestrator.config import GraderSettings
from app.orchestrator.ports import InspectorPort, ProviderUnavailable, RateLimited
from app.orchestrator.report_v2 import column_check
from app.orchestrator.store.jsonb import jsonb_dumps, jsonb_safe

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

    from app.orchestrator.store.sessions import SessionStore

logger = logging.getLogger("app.orchestrator.grading")

_SCHEMA = "orchestrator"
BACKOFF_S = 30.0  # after the 1st failed attempt; x4 after each next one: 30 s, 2', 8'... (spec 8.1)
RATE_LIMIT_S = 30.0  # a rate limit that names no wait (Claude chọn)
PROVIDER_DOWN_S = 300.0  # the provider refuses every call and names no wait: look again in 5 minutes (Claude chọn)
POLL_S = 2.0  # the loop looks at the queue at least this often; an enqueue in this process wakes it sooner
SUMMARY_S = 60.0  # one summary line per minute (counts and timings only)
_GRADABLE = frozenset({"evaluating", "completed", "failed"})  # a session in another state is not graded (canceled)


class GradingJob(NamedTuple):
    """A claimed job: what the grader needs to grade it and to answer it."""

    job_id: str
    session_id: str
    evidence_version: int
    priority: int
    attempts: int  # failed attempts so far
    evidence: SessionEvidence | None  # None: the stored evidence no longer reads (the contract changed), bad_evidence
    created_at: float
    last_error_code: str | None = None
    first_tried_at: float | None = None  # when its first try ended without a result; None: never tried


class GradingRow(NamedTuple):
    """A whole row (``MemoryGradingQueue.rows``, tests)."""

    job_id: str
    session_id: str
    evidence_version: int
    priority: int
    status: str
    attempts: int
    lease_until: float | None
    evidence: SessionEvidence | None  # as in ``GradingJob``
    created_at: float
    updated_at: float
    last_error_code: str | None
    first_tried_at: float | None


class GradingQueue(Protocol):
    def enqueue(self, job: SlowJob, evidence: SessionEvidence, priority: int) -> bool:
        """Queue ``job`` with its evidence; ``False`` when the job, or another one over the same
        ``(session_id, evidence_version)``, is already there (any state). A queued job of the session over an older
        version is superseded: its result would be stale."""
        ...

    def claim(self, n: int, now: float) -> list[GradingJob]:
        """Up to ``n`` jobs ready at ``now`` (queued and due, or running with an expired lease), by ``priority`` then
        age; each is ``running`` until ``now + lease_s``. Two claims never get the same job while its lease holds. An
        expired lease counts as a failed attempt (``lease_expired``, and sets ``first_tried_at`` if unset): its run
        was lost, maybe because it kills its process. Each row is read on its own: one whose evidence no longer reads
        comes back with ``evidence=None`` (the loop fails it, ``bad_evidence``), and the rest of the batch as ever."""
        ...

    def finish(self, job_id: str) -> None:
        """A running job is answered (or needs no answer): ``done``."""
        ...

    def fail(self, job_id: str, error_code: str, retry_at: float | None, *, counts: bool = True,
             restart_age: bool = False) -> None:
        """A running job's attempt failed: back to ``queued`` until ``retry_at``, or ``failed`` with ``None``.
        ``counts=False`` (a rate limit) leaves ``attempts`` as it is. Sets ``first_tried_at`` if unset, unless
        ``restart_age=True`` (the provider refuses every call): it is reset to null, the outage is not the job's age and
        the clock starts again at the next failed try."""
        ...

    def release(self, job_id: str) -> None:
        """Hand a running job back untried (shutdown): ``queued`` and claimable at once; nothing is counted or
        recorded."""
        ...

    def counts(self) -> dict[str, int]:
        """How many jobs are ``queued`` and ``running``."""
        ...

    def purge(self, session_id: str) -> int:
        """Delete every job of the session in any state, evidence included (``DELETE`` and retention, Task 9); how many
        went. A grader holding one of them finds it gone: its ``finish`` / ``fail`` / ``release`` do nothing."""
        ...


class MemoryGradingQueue:
    """In-process queue (tests, dev without a DSN). Lost on restart."""

    def __init__(self, lease_s: float = GraderSettings().lease_s, clock: Callable[[], float] = time.time) -> None:
        self._lease_s = lease_s
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, Any]] = {}

    def enqueue(self, job: SlowJob, evidence: SessionEvidence, priority: int) -> bool:
        sid, version = evidence.session_id, job.evidence_version
        now = self._clock()
        with self._lock:
            if job.job_id in self._rows or any(r["session_id"] == sid and r["evidence_version"] == version
                                               for r in self._rows.values()):
                return False
            for row in self._rows.values():
                if row["session_id"] == sid and row["evidence_version"] < version and row["status"] == "queued":
                    row.update(status="superseded", lease_until=None, updated_at=now)
            self._rows[job.job_id] = {
                "job_id": job.job_id, "session_id": sid, "evidence_version": version, "priority": priority,
                "status": "queued", "attempts": 0, "lease_until": None,
                "evidence": jsonb_safe(evidence.model_dump(mode="json")), "created_at": now, "updated_at": now,
                "last_error_code": None, "first_tried_at": None}
        return True

    def claim(self, n: int, now: float) -> list[GradingJob]:
        with self._lock:
            ready = sorted((r for r in self._rows.values() if _ready(r["status"], r["lease_until"], now)),
                           key=lambda r: (r["priority"], r["created_at"], r["job_id"]))[:max(n, 0)]
            for row in ready:
                if row["status"] == "running":  # its lease ran out
                    row.update(attempts=row["attempts"] + 1, last_error_code="lease_expired",
                               first_tried_at=row["first_tried_at"] if row["first_tried_at"] is not None else now)
                row.update(status="running", lease_until=now + self._lease_s, updated_at=now)
            rows = [copy.deepcopy(r) for r in ready]
        return [_job(r) for r in rows]

    def finish(self, job_id: str) -> None:
        with self._lock:
            row = self._rows.get(job_id)
            if row is not None and row["status"] == "running":
                row.update(status="done", lease_until=None, updated_at=self._clock())

    def fail(self, job_id: str, error_code: str, retry_at: float | None, *, counts: bool = True,
             restart_age: bool = False) -> None:
        with self._lock:
            row = self._rows.get(job_id)
            if row is None or row["status"] != "running":
                return
            now = self._clock()
            row.update(status="failed" if retry_at is None else "queued", lease_until=retry_at,
                       attempts=row["attempts"] + (1 if counts else 0), last_error_code=error_code, updated_at=now,
                       first_tried_at=None if restart_age else
                       row["first_tried_at"] if row["first_tried_at"] is not None else now)

    def release(self, job_id: str) -> None:
        with self._lock:
            row = self._rows.get(job_id)
            if row is not None and row["status"] == "running":
                row.update(status="queued", lease_until=None, updated_at=self._clock())

    def counts(self) -> dict[str, int]:
        with self._lock:
            found = Counter(r["status"] for r in self._rows.values())
        return {"queued": found["queued"], "running": found["running"]}

    def purge(self, session_id: str) -> int:
        with self._lock:
            ids = [job_id for job_id, r in self._rows.items() if r["session_id"] == session_id]
            for job_id in ids:
                del self._rows[job_id]
        return len(ids)

    def rows(self) -> list[GradingRow]:
        """Every row, oldest first (tests)."""
        with self._lock:
            rows = sorted((copy.deepcopy(r) for r in self._rows.values()), key=lambda r: (r["created_at"], r["job_id"]))
        return [GradingRow(**{**r, "evidence": _evidence(r["evidence"])}) for r in rows]


class PostgresGradingQueue:
    """Queue in schema ``orchestrator``; ``pool`` comes from ``postgres_checkpointer`` (autocommit, dict rows).
    ``schema`` is for tests only (a throwaway schema per run)."""

    def __init__(self, pool: "ConnectionPool", lease_s: float = GraderSettings().lease_s,
                 clock: Callable[[], float] = time.time, schema: str = _SCHEMA) -> None:
        self._pool = pool
        self._lease_s = lease_s
        self._clock = clock
        self._t = f"{schema}.grading_jobs"
        self._schema = schema

    def setup(self) -> None:
        """Create the table if missing; safe to call repeatedly."""
        with self._pool.connection() as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {self._schema}")
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {self._t} ("
                "job_id text PRIMARY KEY, session_id text NOT NULL, evidence_version integer NOT NULL, "
                "priority smallint NOT NULL, status text NOT NULL, attempts integer NOT NULL DEFAULT 0, "
                "lease_until timestamptz, evidence jsonb NOT NULL, created_at timestamptz NOT NULL, "
                "updated_at timestamptz NOT NULL, last_error_code text, UNIQUE (session_id, evidence_version))"
            )
            conn.execute(f"ALTER TABLE {self._t} ADD COLUMN IF NOT EXISTS first_tried_at timestamptz")
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS grading_jobs_ready ON {self._t} (priority, created_at) "
                "WHERE status IN ('queued', 'running')"
            )

    def enqueue(self, job: SlowJob, evidence: SessionEvidence, priority: int) -> bool:
        now = self._clock()
        with self._pool.connection() as conn, conn.transaction():
            cur = conn.execute(
                f"INSERT INTO {self._t} (job_id, session_id, evidence_version, priority, status, attempts, evidence, "
                "created_at, updated_at) VALUES (%s, %s, %s, %s, 'queued', 0, %s::jsonb, to_timestamp(%s), "
                "to_timestamp(%s)) ON CONFLICT DO NOTHING",
                (job.job_id, evidence.session_id, job.evidence_version, priority,
                 jsonb_dumps(evidence.model_dump(mode="json")), now, now),
            )
            if cur.rowcount != 1:
                return False
            conn.execute(
                f"UPDATE {self._t} SET status = 'superseded', lease_until = NULL, updated_at = to_timestamp(%s) "
                "WHERE session_id = %s AND evidence_version < %s AND status = 'queued'",
                (now, evidence.session_id, job.evidence_version),
            )
        return True

    def claim(self, n: int, now: float) -> list[GradingJob]:
        if n <= 0:
            return []
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"WITH picked AS (SELECT job_id FROM {self._t} "
                "WHERE (status = 'queued' AND (lease_until IS NULL OR lease_until <= to_timestamp(%s))) "
                "OR (status = 'running' AND lease_until <= to_timestamp(%s)) "
                "ORDER BY priority, created_at, job_id LIMIT %s FOR UPDATE SKIP LOCKED) "
                f"UPDATE {self._t} AS g SET status = 'running', lease_until = to_timestamp(%s), "
                "updated_at = to_timestamp(%s), "  # SET reads the old row: an expired lease counts as an attempt
                "attempts = g.attempts + CASE WHEN g.status = 'running' THEN 1 ELSE 0 END, "
                "last_error_code = CASE WHEN g.status = 'running' THEN 'lease_expired' ELSE g.last_error_code END, "
                "first_tried_at = CASE WHEN g.status = 'running' THEN COALESCE(g.first_tried_at, to_timestamp(%s)) "
                "ELSE g.first_tried_at END "
                "FROM picked WHERE g.job_id = picked.job_id "
                "RETURNING g.job_id, g.session_id, g.evidence_version, g.priority, g.attempts, g.evidence, "
                "extract(epoch FROM g.created_at)::float8 AS created_at, g.last_error_code, "
                "extract(epoch FROM g.first_tried_at)::float8 AS first_tried_at",
                (now, now, n, now + self._lease_s, now, now),
            ).fetchall()
        jobs = [_job(r) for r in rows]
        return sorted(jobs, key=lambda j: (j.priority, j.created_at, j.job_id))

    def finish(self, job_id: str) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"UPDATE {self._t} SET status = 'done', lease_until = NULL, updated_at = to_timestamp(%s) "
                "WHERE job_id = %s AND status = 'running'",
                (self._clock(), job_id),
            )

    def fail(self, job_id: str, error_code: str, retry_at: float | None, *, counts: bool = True,
             restart_age: bool = False) -> None:
        now = self._clock()
        with self._pool.connection() as conn:
            conn.execute(
                f"UPDATE {self._t} SET status = %s, lease_until = to_timestamp(%s), attempts = attempts + %s, "
                "last_error_code = %s, updated_at = to_timestamp(%s), "
                "first_tried_at = CASE WHEN %s THEN NULL ELSE COALESCE(first_tried_at, to_timestamp(%s)) END "
                "WHERE job_id = %s AND status = 'running'",
                ("failed" if retry_at is None else "queued", retry_at, 1 if counts else 0, error_code, now,
                 restart_age, now, job_id),
            )

    def release(self, job_id: str) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                f"UPDATE {self._t} SET status = 'queued', lease_until = NULL, updated_at = to_timestamp(%s) "
                "WHERE job_id = %s AND status = 'running'",
                (self._clock(), job_id),
            )

    def counts(self) -> dict[str, int]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT status, COUNT(*) AS n FROM {self._t} WHERE status IN ('queued', 'running') GROUP BY status"
            ).fetchall()
        found = {r["status"]: int(r["n"]) for r in rows}
        return {"queued": found.get("queued", 0), "running": found.get("running", 0)}

    def purge(self, session_id: str) -> int:
        with self._pool.connection() as conn:
            return conn.execute(f"DELETE FROM {self._t} WHERE session_id = %s", (session_id,)).rowcount


def _ready(status: str, lease_until: float | None, now: float) -> bool:
    if status == "queued":
        return lease_until is None or lease_until <= now
    return status == "running" and lease_until is not None and lease_until <= now


def _evidence(stored: Any) -> SessionEvidence | None:
    """The stored evidence, or ``None`` when it no longer reads as ``SessionEvidence`` (it was queued under an older
    contract): one such row must not break the claim of its batch (final review I1)."""
    try:
        return SessionEvidence.model_validate(stored)
    except ValidationError:
        return None


def _job(r: dict[str, Any]) -> GradingJob:
    return GradingJob(r["job_id"], r["session_id"], r["evidence_version"], r["priority"], r["attempts"],
                      _evidence(r["evidence"]), float(r["created_at"]), r["last_error_code"],
                      None if r["first_tried_at"] is None else float(r["first_tried_at"]))


def backoff_s(failed: int) -> float:
    """The wait before the next attempt after ``failed`` failed attempts (>= 1): 30 s, 2', 8'..."""
    return BACKOFF_S * 4 ** (failed - 1)


class InspectorNotReady(Exception):
    """The configured Inspector has no ``evaluate_session`` yet (the live one lands with the Task 10 handoff)."""


def _percentiles(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    ordered = sorted(values)
    pick = lambda q: ordered[min(len(ordered) - 1, int(q * len(ordered)))]  # noqa: E731 (nearest rank)
    return pick(0.5), pick(0.95)


class GraderLoop:
    """Claim grading jobs and grade at most ``GRADER_CONCURRENCY`` at once, each attempt bounded by
    ``GRADER_ATTEMPT_TIMEOUT_S``; one per process, next to the sweeper (``serve``).

    Everything but the Inspector call runs in the event loop. A call runs in the loop's own thread pool. A slot is
    held from the claim until the job's task ends, and an attempt that timed out holds it on until its thread ends
    (the thread cannot be stopped), so no second LLM call starts beside it. ``inspector`` makes the port for one job,
    in that thread.
    """

    def __init__(self, queue: GradingQueue, store: "SessionStore", inspector: Callable[[], InspectorPort],
                 settings: GraderSettings | None = None, *, clock: Callable[[], float] = time.time,
                 poll_s: float = POLL_S, summary_s: float = SUMMARY_S) -> None:
        self._queue = queue
        self._store = store
        self._inspector = inspector
        self._settings = settings or GraderSettings()
        self._clock = clock
        self._poll_s = poll_s
        self._summary_s = summary_s
        self._pool = ThreadPoolExecutor(max_workers=self._settings.concurrency, thread_name_prefix="orch-grader")
        self._calls: set[Future] = set()  # Inspector calls whose thread has not ended
        self._lingering: set[Future] = set()  # ... of them, the ones whose attempt timed out (their task is over)
        self._tasks: dict[str, asyncio.Task[None]] = {}  # job_id -> the task that grades and answers it
        self._paused_until = 0.0  # a rate limit or a provider outage holds every new claim until then
        self._closed = False
        self._failures = {"claim": 0, "summary": 0, "round": 0}  # consecutive failures per step (log rate only)
        # what the summary line reports, since the last one
        self._next_summary = clock() + summary_s
        self._waits: list[float] = []
        self._durations: list[float] = []
        self._errors: Counter[str] = Counter()
        self._done = self._failed = 0

    async def run(self) -> None:
        """Until cancelled: claim and start what fits, log the summary when due, then wait for an enqueue in this
        process (``store.grading_wake``), a job to end, or ``poll_s``.
        No failure ends it: a failing step (the queue is down, a bug) is logged with the class name only, 1st / 10th /
        100th... in a row, and the round goes on after ``poll_s``."""
        wake = self._store.grading_wake = asyncio.Event()  # made here: an Event binds to the loop that runs it
        while True:
            try:
                wake.clear()
                await self._step("claim", self.run_once)
                await self._step("summary", self.log_summary_if_due)
                waits = [asyncio.ensure_future(wake.wait()), *self._tasks.values()]
                try:
                    await asyncio.wait(waits, timeout=self._poll_s, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    waits[0].cancel()
                self._failures["round"] = 0
            except Exception as exc:  # never seen; still, the loop must outlive it
                self._log_failure("round", exc)
                await asyncio.sleep(self._poll_s)

    async def _step(self, name: str, step: Callable[[], Any]) -> None:
        """One step of a round; a failure is logged and the round goes on."""
        try:
            await step()
            self._failures[name] = 0
        except Exception as exc:
            self._log_failure(name, exc)

    def _log_failure(self, name: str, exc: Exception) -> None:
        self._failures[name] += 1
        if log_failure_count(self._failures[name]):
            logger.error("grading: %s failed (%s), %d in a row", name, type(exc).__name__, self._failures[name])

    async def run_once(self) -> int:
        """Claim as many jobs as there are free slots and start them; how many started."""
        free = self._settings.concurrency - len(self._tasks) - len(self._lingering)
        now = self._clock()
        if self._closed or free <= 0 or now < self._paused_until:
            return 0
        jobs = await asyncio.to_thread(self._queue.claim, free, now)
        started = 0
        for job in jobs:
            if job.job_id in self._tasks:  # its lease ran out while this loop still answers it: the lease is renewed
                continue
            self._waits.append(max(0.0, now - job.created_at))
            task = asyncio.get_running_loop().create_task(self._run(job))
            self._tasks[job.job_id] = task
            task.add_done_callback(lambda t, job_id=job.job_id: self._tasks.pop(job_id, None)
                                   if self._tasks.get(job_id) is t else None)
            started += 1
        return started

    async def settle(self) -> None:
        """Wait until no job task is left (tests, shutdown)."""
        while self._tasks:
            await asyncio.wait(list(self._tasks.values()))

    async def drain_threads(self) -> None:
        """Wait until every Inspector call's thread has ended (tests)."""
        while calls := list(self._calls):
            await asyncio.wait([asyncio.wrap_future(f) for f in calls])

    async def close(self) -> None:
        """At shutdown: claim nothing more, cancel the job tasks and hand their jobs back at once (``release``: not
        counted, no error recorded, the age clock not started), so the next process need not wait out the lease. A call
        already inside the LLM cannot be stopped; its thread ends on its own and its result is dropped."""
        self._closed = True
        tasks = dict(self._tasks)
        for task in tasks.values():
            task.cancel()
        if tasks:
            await asyncio.wait(list(tasks.values()))
        for job_id in tasks:
            try:
                await asyncio.to_thread(self._queue.release, job_id)
            except Exception as exc:  # its lease runs out instead
                logger.warning("grading: job %s not handed back at shutdown (%s)", job_id, type(exc).__name__)
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def log_summary_if_due(self) -> bool:
        """Once per ``summary_s``: one line of counts and timings (never an id or a text), when there was anything."""
        now = self._clock()
        if now < self._next_summary:
            return False
        self._next_summary = now + self._summary_s
        counts = await asyncio.to_thread(self._queue.counts)
        busy = counts["queued"] or counts["running"] or self._waits or self._durations or self._errors
        if busy:
            wait50, wait95 = _percentiles(self._waits)
            run50, run95 = _percentiles(self._durations)
            errors = " ".join(f"{code}={n}" for code, n in sorted(self._errors.items())) or "none"
            logger.info("grading: %d queued, %d running, %d done, %d failed; wait p50 %.1fs p95 %.1fs; "
                        "grading p50 %.1fs p95 %.1fs; errors %s", counts["queued"], counts["running"], self._done,
                        self._failed, wait50, wait95, run50, run95, errors)
        self._waits, self._durations, self._errors = [], [], Counter()
        self._done = self._failed = 0
        return bool(busy)

    # ----- one job ---------------------------------------------------------------------------------------------

    async def _run(self, job: GradingJob) -> None:
        try:
            await self._grade(job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a bug or the queue went down: its lease runs out and it is claimed again
            logger.error("grading: job %s of session %s broke (%s)", job.job_id, job.session_id, type(exc).__name__)

    async def _grade(self, job: GradingJob) -> None:
        if await self._session_state(job.session_id) not in _GRADABLE:  # canceled, gone: nobody waits for it
            await asyncio.to_thread(self._queue.finish, job.job_id)
            return
        if job.evidence is None:  # queued under an older contract: never gradable, so fail it now; HR rescores it,
            # which packs the evidence again from the ctx under the new contract
            logger.warning("grading: job %s of session %s has evidence that no longer reads (bad_evidence)",
                           job.job_id, job.session_id)
            self._errors["bad_evidence"] += 1
            await self._give_up(job, "bad_evidence")
            return
        if job.attempts >= self._settings.max_attempts:  # spent: lost leases, or a crash before it could answer
            await self._give_up(job, job.last_error_code or "max_attempts", counts=False)
            return
        # Still not graded long after its first try ended without a result (rate limits count no attempt): give up.
        # Waiting in a long queue, or a hand-back at shutdown, does not start this clock.
        if job.first_tried_at is not None and self._clock() - job.first_tried_at >= self._settings.max_age_s:
            logger.warning("grading: job %s of session %s too old, last error %s (max_age)", job.job_id,
                           job.session_id, job.last_error_code)
            self._errors["max_age"] += 1
            await self._give_up(job, "max_age", counts=False)
            return
        started = self._clock()
        call = self._pool.submit(self._evaluate, job.evidence)
        self._calls.add(call)
        call.add_done_callback(self._calls.discard)
        try:
            evaluation = await asyncio.wait_for(asyncio.wrap_future(call), self._settings.attempt_timeout_s)
        except TimeoutError:
            self._lingering.add(call)  # its thread still runs: it keeps the slot until it ends
            call.add_done_callback(self._lingering.discard)
            code = "timeout"
        except InspectorNotReady:
            logger.warning("grading: job %s of session %s not graded: the inspector has no evaluate_session "
                           "(inspector_not_ready)", job.job_id, job.session_id)
            self._errors["inspector_not_ready"] += 1
            await self._give_up(job, "inspector_not_ready")
            return
        except RateLimited as exc:
            retry_at = self._clock() + (exc.retry_after_s if exc.retry_after_s is not None else RATE_LIMIT_S)
            self._paused_until = max(self._paused_until, retry_at)
            self._errors["rate_limited"] += 1
            await asyncio.to_thread(self._queue.fail, job.job_id, "rate_limited", retry_at, counts=False)
            return
        except ProviderUnavailable as exc:
            wait = exc.retry_after_s if exc.retry_after_s is not None else PROVIDER_DOWN_S  # as ``RateLimited``
            retry_at = self._clock() + wait
            self._paused_until = max(self._paused_until, retry_at)  # every session is refused the same
            self._errors["provider_unavailable"] += 1
            logger.warning("grading: job %s of session %s not graded: the provider refuses every call, queue paused "
                           "%.0f s (provider_unavailable)", job.job_id, job.session_id, wait)
            await asyncio.to_thread(self._queue.fail, job.job_id, "provider_unavailable", retry_at,
                                    counts=False, restart_age=True)
            return
        except Exception as exc:
            logger.warning("grading: job %s of session %s attempt %d failed (%s)", job.job_id, job.session_id,
                           job.attempts + 1, type(exc).__name__)
            code = "inspector_error"
        else:
            self._durations.append(max(0.0, self._clock() - started))
            unknown, assessed = column_check(evaluation, job.evidence)
            if unknown or not assessed:  # it would read as a confident strong_no_hire: an attempt that failed
                logger.warning("grading: job %s of session %s: result refused, %d unknown competency name(s), %d "
                               "column(s) assessed (bad_result)", job.job_id, job.session_id, unknown, assessed)
                code = "bad_result"
            else:
                code = await self._answer(job, {"type": "evaluation_done", "job_id": job.job_id,
                                                "evidence_version": job.evidence_version,
                                                "evaluation": evaluation.model_dump(mode="json")})
            if code is None:
                self._done += 1
                await asyncio.to_thread(self._queue.finish, job.job_id)
                return
        self._errors[code] += 1
        failed = job.attempts + 1
        if failed >= self._settings.max_attempts:
            await self._give_up(job, code)
        else:
            await asyncio.to_thread(self._queue.fail, job.job_id, code, self._clock() + backoff_s(failed))

    def _evaluate(self, evidence: SessionEvidence) -> EvaluationContract:
        """In the loop's thread: make the port and grade (``InspectorNotReady`` when it cannot grade sessions). The port
        gets the evidence without its proctoring marks (rule #12: they never reach the grader, M3); the report builds
        its integrity part from the ctx."""
        evaluate = getattr(self._inspector(), "evaluate_session", None)
        if not callable(evaluate):
            raise InspectorNotReady
        return evaluate(evidence.model_copy(update={"integrity": EvidenceIntegrity()}))

    async def _give_up(self, job: GradingJob, code: str, *, counts: bool = True) -> None:
        """Tell the session the grading failed (``evaluation_failed``), then mark the job ``failed``. A result that
        could not be applied leaves the job for a retry, its attempts spent, so the next claim only sends this."""
        failed = await self._answer(job, {"type": "evaluation_failed", "job_id": job.job_id,
                                          "evidence_version": job.evidence_version, "error": code})
        if failed is not None:
            await asyncio.to_thread(self._queue.fail, job.job_id, code, self._clock() + backoff_s(1), counts=counts)
            return
        self._failed += 1
        await asyncio.to_thread(self._queue.fail, job.job_id, code, None, counts=counts)

    async def _answer(self, job: GradingJob, event: dict[str, Any]) -> str | None:
        """Send a result to the session; ``None`` when it was applied, refused (stale: a newer job or none is
        pending) or has nobody to go to, else the error code of a result that did not get through."""
        try:
            await self._store.send(job.session_id, event, caller="job")
        except KeyError:  # the session is gone
            return None
        except ValueError:  # the Inspector's output is not a valid result (``BadRequest``)
            logger.warning("grading: job %s of session %s: result refused as invalid", job.job_id, job.session_id)
            return "bad_result"
        except Exception as exc:
            cause = exc.__cause__ if exc.__cause__ is not None else exc
            logger.error("grading: job %s of session %s: result not applied (%s)", job.job_id, job.session_id,
                         type(cause).__name__)
            return "result_not_applied"
        return None

    async def _session_state(self, session_id: str) -> str | None:
        """The session's state from the view the last call built (no lock); ``None`` when there is no session."""
        try:
            return (await self._store.get(session_id)).state
        except KeyError:
            return None
