"""Load harness of the v2 Orchestrator (plan đợt 3, Task 10; not a test, never run in CI).

It builds the real app (``build_app(store, contract="v2", ...)`` with the sweeper, the webhook delivery loop and the
grading loop on) over a real ``SessionStore`` and drives it through HTTP (``httpx`` + ``ASGITransport``, in this
process), so routing, auth and serialisation are all in the measurement. The ports are fakes that really sleep in pool
threads (the point is to measure blocking): the Interview port takes ``--agent-delay`` per turn, the Inspector takes
``--grade-delay A..B`` per grading. A fake worker per session sends ``tick`` every 5 s and ``candidate_spoke`` now
and then, like the real worker; a fake backend polls ``GET /sessions/{id}``; a fake webhook sink records when
``report.ready`` arrives.

Two kinds of sessions (``screening`` / ``ai``):

* *steady* (``--steady N``): a candidate who keeps talking for ``--duration`` seconds (config a, and the running
  sessions of config c);
* *burst* (``--burst N``): idle but running until the barrier, then every one of them ends at once (the closing
  turn is instant); each then goes through ``evaluating`` -> grading -> ``report.ready``.

Prints (and with ``--out`` saves as JSON) p50/p95/max of ``GET`` and ``events`` per cohort, the worker calls that hit
the real worker's 75 s timeout, the event-loop lag, and the time from the end of a burst session to its
``report.ready`` (p50/p95/max). Only counts, ids and timings are recorded, never any text.

    cd ai-services
    .venv/bin/python -m evaluation.load.orchestrator_load --steady 20 --duration 150 --agent-delay 6           # (a)
    .venv/bin/python -m evaluation.load.orchestrator_load --burst 100 --grade-delay 25..50 --grader-concurrency 10   # (b)
    .venv/bin/python -m evaluation.load.orchestrator_load --steady 20 --burst 100 --agent-delay 6 \\
        --grade-delay 25..50 --grader-concurrency 10                                                              # (c)
    ORCHESTRATOR_TEST_DSN=... .venv/bin/python -m evaluation.load.orchestrator_load --backend postgres ...

``--backend postgres`` reads ``ORCHESTRATOR_TEST_DSN`` and refuses anything but the throwaway container
(127.0.0.1:55432, database ``orchtest``); it ends and deletes its own sessions at the end.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import random
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import AgentReply, ScreeningBlock, SessionCreate, SessionQuestion
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.background.grading import GraderLoop, MemoryGradingQueue, PostgresGradingQueue
from app.orchestrator.background.outbox import MemoryOutbox, PostgresOutbox
from app.orchestrator.background.webhook_sender import WebhookConfig, WebhookSender
from app.orchestrator.config import SAVER_SHARDS, GraderSettings, JobSettings, TimingRules
from app.orchestrator.serve import build_app, postgres_checkpointer
from app.orchestrator.store.registry import MemoryRegistry, PostgresRegistry
from app.orchestrator.store.sessions import SessionStore

KEYS = ServiceKeys(backend="load-be", worker="load-wk")
HB = {"X-Contract-Version": "2.0", "X-Service-Key": "load-be"}
HW = {"X-Contract-Version": "2.0", "X-Service-Key": "load-wk"}
HR = {"kind": "hr", "id": "load", "name": "Load"}
TICK_S = 5.0  # the worker's tick period (spec 3.6)
SPEAK_TICKS = 4  # a steady candidate speaks every 4th beat: 20 s, under the 20 s silence nudge once the reply is played
WORKER_TIMEOUT_S = 75.0  # the real worker's HTTP timeout (orchestrator_path.OrchestratorClient)
WARM_DELAY_S = 1.0  # a burst session's turns before the barrier are quick: only the end of the session is measured
THROWAWAY = ("127.0.0.1", 55432, "orchtest")
ENDED = frozenset({"evaluating", "completed", "failed", "canceled"})
SAY_TEXT = "Ban co the ke them ve cach ban xu ly viec do khong?"  # synthetic
SPEECH = "Toi da lam viec voi Python va SQL ba nam, chu yeu xu ly du lieu lon trong du an noi bo."  # synthetic

logger = logging.getLogger("load")


# ----- fake ports ------------------------------------------------------------------------------------------------


class LoadInterview:
    """Interview port: sleeps ``delay_s`` in the job's pool thread, says a fixed line; a burst session that is told to
    end (the barrier) closes at once."""

    def __init__(self, delay_s: float, control: Control) -> None:
        self.delay_s, self.control = delay_s, control
        self.calls = 0

    def next_turn(self, ctx, trigger: str) -> AgentReply:
        self.calls += 1
        sid = ctx.interview_id
        if trigger == "qa_answer" and (self.control.finishing.is_set()
                                       or (sid in self.control.burst_ids and self.control.ending.is_set())):
            return AgentReply(text="Cam on ban, minh het cau hoi.", end_qa=True)
        if sid in self.control.burst_ids:
            time.sleep(min(self.delay_s, WARM_DELAY_S))
        else:
            time.sleep(self.delay_s)
        return AgentReply(text=SAY_TEXT)


class LoadInspector(MockInspector):
    """Inspector port: ``evaluate_session`` sleeps a random time in ``[lo, hi]`` (a thread of the grader's pool)."""

    def __init__(self, lo: float, hi: float, seed: int) -> None:
        self.lo, self.hi = lo, hi
        self._rng = random.Random(seed)
        self._lock = threading.Lock()
        self.calls = 0

    def evaluate_session(self, evidence):
        with self._lock:
            self.calls += 1
            delay = self._rng.uniform(self.lo, self.hi)
        time.sleep(delay)
        return super().evaluate_session(evidence)


# ----- measurements ----------------------------------------------------------------------------------------------


@dataclass
class Control:
    steady_ids: set[str] = field(default_factory=set)
    burst_ids: set[str] = field(default_factory=set)
    ending: asyncio.Event = field(default_factory=asyncio.Event)  # burst: end now
    stop: asyncio.Event = field(default_factory=asyncio.Event)  # steady: stop talking, everybody: stop
    finishing: asyncio.Event = field(default_factory=asyncio.Event)  # teardown: every session ends at its next answer


@dataclass
class Recorder:
    """Every sample is ``(name, session_id, start, seconds)``; ``start`` is ``perf_counter`` at the call."""

    samples: list[tuple[str, str, float, float]] = field(default_factory=list)
    timeouts: int = 0
    failures: Counter = field(default_factory=Counter)  # HTTP status / exception class -> count (never a body)
    ended_at: dict[str, float] = field(default_factory=dict)  # burst id -> perf_counter when it was seen ended
    ready_at: dict[str, float] = field(default_factory=dict)  # burst id -> perf_counter of its first report.ready
    hooks: Counter = field(default_factory=Counter)  # webhook type -> count at the sink
    lag: list[tuple[float, float]] = field(default_factory=list)  # (perf_counter, seconds late)
    queue: list[tuple[float, int, int]] = field(default_factory=list)  # (perf_counter, queued, running)
    cpu: list[tuple[float, float]] = field(default_factory=list)  # (perf_counter, process CPU seconds, all threads)
    saver: list[tuple[str, float, float]] = field(default_factory=list)  # (checkpointer call, start, seconds incl. waits)
    t0: float = 0.0

    def add(self, name: str, sid: str, start: float, seconds: float) -> None:
        self.samples.append((name, sid, start, seconds))


def percentile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def summary(values: list[float]) -> dict[str, float | int]:
    """p50 / p95 / max in milliseconds-friendly seconds, and the count."""
    return {"n": len(values), "p50": percentile(values, 0.5), "p95": percentile(values, 0.95),
            "max": max(values) if values else float("nan")}


# ----- the sessions ----------------------------------------------------------------------------------------------


def make_body(session_id: str, now: float) -> dict[str, Any]:
    questions = [SessionQuestion(id=f"q{i}", text=f"Cau hoi {i}: ban da xu ly viec nay the nao?",
                                 competency=c, probe="hoi them ve ket qua")
                 for i, c in enumerate(("problem_solving", "communication"), start=1)]
    spec = SessionCreate.model_validate({
        "session_id": session_id, "application_id": "load-app", "session_type": "screening", "mode": "ai",
        "language": "vi", "scheduled_at": now, "duration_minutes": 25,
        "candidate": {"name": "Ung Vien Gia", "cv_text": "3 nam Python, SQL, Docker"},
        "job": {"position": "Backend Developer", "level": "junior", "jd_text": "Python, SQL, Docker"},
        "screening": ScreeningBlock(questions=questions),
    })
    return spec.model_dump(mode="json")


class Client:
    """One HTTP client over the app, timing each call; ``kind`` names the sample (``get``, ``tick``, ``spoke``...)."""

    def __init__(self, http: httpx.AsyncClient, rec: Recorder) -> None:
        self.http, self.rec = http, rec

    async def call(self, kind: str, sid: str, method: str, url: str, headers: dict, body: dict | None = None,
                   timeout: float = WORKER_TIMEOUT_S) -> dict | None:
        start = time.perf_counter()
        try:
            response = await asyncio.wait_for(self.http.request(method, url, headers=headers, json=body), timeout)
        except TimeoutError:
            self.rec.timeouts += 1
            self.rec.failures["timeout"] += 1
            return None
        except Exception as exc:  # the app is in this process: a failure here is the server's
            self.rec.failures[type(exc).__name__] += 1
            return None
        self.rec.add(kind, sid, start, time.perf_counter() - start)
        if response.status_code != 200:
            self.rec.failures[f"{method} {kind} {response.status_code}"] += 1
            return None
        return response.json()


class Session:
    """The fake worker, backend poller and bookkeeping of one session."""

    def __init__(self, sid: str, kind: str, client: Client, ctl: Control, rec: Recorder, args: argparse.Namespace):
        self.sid, self.kind = sid, kind  # kind: "steady" | "burst"
        self.c, self.ctl, self.rec, self.args = client, ctl, rec, args
        self.state = "scheduled"
        self.spoke = 0
        self.said = asyncio.Event()  # the first agent line reached the worker (burst: ready for the barrier)
        self.closed_sent = False
        self._n = 0

    def _eid(self) -> str:
        self._n += 1
        return f"{self.sid}:e{self._n}"

    async def event(self, label: str, body: dict, headers: dict = HW) -> dict | None:
        out = await self.c.call(f"{self.kind}.{label}", self.sid, "POST", f"/sessions/{self.sid}/events", headers,
                                {**body, "event_id": self._eid()} if body["type"] != "tick" else body)
        if out is not None:
            self.seen(out)
        return out

    def seen(self, view: dict) -> None:
        """Take what a response says: the state, a ``say`` (ready), the end (stamp it once)."""
        self.state = view.get("state", self.state)
        if any("say" in a for a in view.get("actions", [])):
            self.said.set()
            asyncio.get_running_loop().create_task(self._played())
        if self.state in ENDED and self.sid not in self.rec.ended_at and self.kind == "burst":
            self.rec.ended_at[self.sid] = time.perf_counter()

    async def _played(self) -> None:
        if self.state == "in_qa":  # playout over: the silence window counts from now (R6)
            await self.event("agent_spoke", {"type": "agent_spoke"})

    async def start(self) -> None:
        await self.c.call("setup.create", self.sid, "POST", "/sessions", HB, make_body(self.sid, time.time()))
        await self.event("joined", {"type": "candidate_joined"})
        await self.event("precheck", {"type": "precheck_result", "passed": True, "consent": True,
                                      "data_use_consent": False}, HB)

    async def ticker(self, offset: float) -> None:
        """Worker beat: a ``tick`` every 5 s until stopped; after the end it says ``worker_closed`` once and leaves."""
        await asyncio.sleep(offset)
        while not self.ctl.stop.is_set():
            await self.event("tick", {"type": "tick"})
            if self.state in ENDED:
                if not self.closed_sent:
                    self.closed_sent = True
                    await self.event("closed", {"type": "worker_closed", "job_id": f"load-{self.sid}"})
                return
            await asyncio.sleep(TICK_S)

    async def speaker(self, offset: float) -> None:
        """A steady candidate: speaks every ``SPEAK_TICKS`` beats and waits for the reply, like the real worker."""
        await asyncio.sleep(offset + TICK_S)
        while not self.ctl.stop.is_set() and self.state not in ENDED:
            if self.state == "in_qa":
                self.spoke += 1
                await self.event("spoke", {"type": "candidate_spoke", "text": SPEECH})
            await asyncio.sleep(TICK_S * SPEAK_TICKS)

    async def ender(self) -> None:
        """A burst session waits for the barrier, then its candidate speaks once and the closing turn ends it."""
        await self.ctl.ending.wait()
        for _ in range(4):  # a real candidate goes on talking: a line the server holds (I1) is applied by the next one
            await self.event("spoke", {"type": "candidate_spoke", "text": SPEECH})
            for _ in range(20):
                if self.state in ENDED or self.sid in self.rec.ended_at:
                    return
                await asyncio.sleep(0.5)

    async def poller(self, offset: float) -> None:
        """The backend's view: ``GET /sessions/{id}`` every ``--get-period`` s."""
        await asyncio.sleep(offset)
        while not self.ctl.stop.is_set():
            cohort = "ended" if self.state in ENDED else "running"
            out = await self.c.call(f"{self.kind}.get.{cohort}", self.sid, "GET", f"/sessions/{self.sid}", HB,
                                    timeout=30.0)
            if out is not None and out["state"] in ENDED and self.kind == "burst" and self.sid not in self.rec.ended_at:
                self.rec.ended_at[self.sid] = time.perf_counter()
            if out is not None:
                self.state = out["state"] if self.state not in ENDED else self.state
            await asyncio.sleep(self.args.get_period)


# ----- the run ---------------------------------------------------------------------------------------------------


def sink_app(rec: Recorder, burst_ids: set[str]) -> FastAPI:
    """The backend's webhook endpoint: stamps the first ``report.ready`` of each burst session."""
    app = FastAPI()

    @app.post("/hook")
    async def hook(request: Request) -> dict[str, bool]:
        body = await request.json()
        rec.hooks[body.get("type", "?")] += 1
        sid = body.get("session_id")
        if body.get("type") == "report.ready" and sid in burst_ids and sid not in rec.ready_at:
            rec.ready_at[sid] = time.perf_counter()
        return {"ok": True}

    return app


async def lag_monitor(rec: Recorder, stop: asyncio.Event) -> None:
    """Event-loop lag: how late a 50 ms sleep wakes up. Blocking code in the loop shows here."""
    while not stop.is_set():
        before = time.perf_counter()
        await asyncio.sleep(0.05)
        rec.lag.append((before, time.perf_counter() - before - 0.05))


async def cpu_monitor(rec: Recorder, stop: asyncio.Event) -> None:
    """Process CPU time (all threads: the app, the harness and the fakes' non-sleeping part) once a second."""
    while not stop.is_set():
        rec.cpu.append((time.perf_counter(), time.process_time()))
        await asyncio.sleep(1.0)


async def queue_monitor(rec: Recorder, queue: Any, stop: asyncio.Event) -> None:
    while not stop.is_set():
        counts = await asyncio.to_thread(queue.counts)
        rec.queue.append((time.perf_counter(), counts["queued"], counts["running"]))
        await asyncio.sleep(5.0)


class LogCounter(logging.Handler):
    """Counts WARNING+ records by logger, level and message template (never the arguments: they can hold ids)."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.counts: Counter = Counter()

    def emit(self, record: logging.LogRecord) -> None:
        self.counts[f"{record.name} {record.levelname}: {str(record.msg)[:80]}"] += 1


def sized_checkpointer(dsn: str, size: int):
    """``postgres_checkpointer`` with a pool of ``size`` connections (the server's own has the library default, 4):
    the same setup otherwise, to see what the pool size alone changes."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE SCHEMA IF NOT EXISTS orchestrator")
    pool = ConnectionPool(dsn, open=True, min_size=size, max_size=size,
                          kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                                  "options": "-c search_path=orchestrator"})
    pool.wait(timeout=10)
    saver = PostgresSaver(pool)
    saver.setup()
    return saver, pool


def time_saver(saver: Any, rec: Recorder) -> None:
    """Time every checkpoint read / write the sessions make (``get_tuple``, ``put``, ``put_writes``), waits included:
    the harness's own probe, the app is not touched."""
    for name in ("get_tuple", "put", "put_writes"):
        def wrap(*args: Any, _real: Any = getattr(saver, name), _name: str = name, **kwargs: Any) -> Any:
            start = time.perf_counter()
            try:
                return _real(*args, **kwargs)
            finally:
                rec.saver.append((_name, start, time.perf_counter() - start))
        setattr(saver, name, wrap)


def parse_delay(text: str) -> tuple[float, float]:
    lo, _, hi = text.partition("..")
    low = float(lo)
    return low, float(hi) if hi else low


def check_dsn(dsn: str) -> None:
    """Only the throwaway container (never the team's database); the message names no part of the DSN."""
    parts = urlsplit(dsn)
    if (parts.hostname, parts.port, parts.path.lstrip("/")) != THROWAWAY:
        raise SystemExit("--backend postgres only runs against the throwaway test container (127.0.0.1:55432/orchtest)")


async def run(args: argparse.Namespace) -> dict[str, Any]:
    lo, hi = parse_delay(args.grade_delay)
    rec = Recorder()
    ctl = Control()
    interview = LoadInterview(args.agent_delay, ctl)
    inspector = LoadInspector(lo, hi, args.seed)
    ports = mock_ports()
    ports.interview, ports.inspector = interview, inspector  # one shared, thread-safe set of fakes
    run_id = uuid.uuid4().hex[:6]
    steady = [f"ld{run_id}-s{i:03d}" for i in range(args.steady)]
    burst = [f"ld{run_id}-b{i:03d}" for i in range(args.burst)]
    ctl.steady_ids, ctl.burst_ids = set(steady), set(burst)
    grading = GraderSettings(concurrency=args.grader_concurrency)
    jobs = JobSettings(llm_workers=args.llm_workers, reply_wait_s=args.reply_wait)
    pool = None
    if args.backend == "postgres":
        dsn = os.environ.get("ORCHESTRATOR_TEST_DSN", "")
        check_dsn(dsn)
        saver, pool = (postgres_checkpointer(dsn, args.saver_shards) if args.pg_pool_size is None
                       else sized_checkpointer(dsn, args.pg_pool_size))
        registry = PostgresRegistry(pool)
        registry.setup()
        outbox = PostgresOutbox(pool)
        outbox.setup()
        queue = PostgresGradingQueue(pool, lease_s=grading.lease_s)
        queue.setup()
    else:
        saver, registry, outbox, queue = MemorySaver(), MemoryRegistry(), MemoryOutbox(), MemoryGradingQueue(
            lease_s=grading.lease_s)
    time_saver(saver, rec)
    store = SessionStore(lambda: ports, saver, rules=TimingRules(qa_silence_s=args.qa_silence_s), registry=registry, outbox=outbox, jobs=jobs,
                         grading=queue, report_dir=None)
    grader = GraderLoop(queue, store, lambda: inspector, grading)
    sender = WebhookSender(outbox, WebhookConfig(url="http://sink/hook", key="sink"),
                           transport=httpx.ASGITransport(app=sink_app(rec, ctl.burst_ids)))
    app = build_app(store, contract="v2", keys=KEYS, sender=sender, grader=grader)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://orch",
                             limits=httpx.Limits(max_connections=None, max_keepalive_connections=None))
    client = Client(http, rec)
    sessions: dict[str, Session] = {}
    tasks: list[asyncio.Task] = []
    monitors: list[asyncio.Task] = []
    monitor_stop = asyncio.Event()
    result: dict[str, Any] = {}
    async with app.router.lifespan_context(app):
        monitors += [asyncio.create_task(lag_monitor(rec, monitor_stop)),
                     asyncio.create_task(queue_monitor(rec, queue, monitor_stop)),
                     asyncio.create_task(cpu_monitor(rec, monitor_stop))]
        rec.t0 = time.perf_counter()
        for sid, kind in [(s, "steady") for s in steady] + [(b, "burst") for b in burst]:
            sessions[sid] = Session(sid, kind, client, ctl, rec, args)
        # ramp up: sessions start spread over ``--ramp`` seconds, so the first turns do not all land at once
        everyone = list(sessions.values())
        await asyncio.gather(*[_start(s, i * args.ramp / max(1, len(everyone))) for i, s in enumerate(everyone)])
        for i, s in enumerate(everyone):
            offset = TICK_S * i / max(1, len(everyone))
            tasks.append(asyncio.create_task(s.ticker(offset)))
            tasks.append(asyncio.create_task(s.poller(offset)))
            tasks.append(asyncio.create_task(s.speaker(offset * SPEAK_TICKS) if s.kind == "steady" else s.ender()))
        t_run = time.perf_counter()
        t_barrier: float | None = None
        if burst:
            ready = [sessions[b].said.wait() for b in burst]
            try:
                await asyncio.wait_for(asyncio.gather(*ready), args.warmup_timeout)
            except TimeoutError:
                logger.warning("warm-up: %d burst sessions never said a first line",
                               sum(not sessions[b].said.is_set() for b in burst))
            await asyncio.sleep(args.settle)  # let the warm-up turns finish: the barrier meets an idle server
            t_barrier = time.perf_counter()
            ctl.ending.set()
            deadline = t_barrier + args.timeout
            beat = t_barrier
            while time.perf_counter() < deadline and len(rec.ready_at) < len(burst):
                await asyncio.sleep(1.0)
                if time.perf_counter() - beat >= 30:  # a heartbeat on stderr: counts only
                    beat = time.perf_counter()
                    states = Counter(sessions[b].state for b in burst if b not in rec.ended_at)
                    print(f"[{beat - t_barrier:5.0f}s after the barrier] ended {len(rec.ended_at)}/{len(burst)}, "
                          f"report.ready {len(rec.ready_at)}/{len(burst)}, not ended: {dict(states)}",
                          file=sys.stderr, flush=True)
            if steady:  # the steady sessions go on a little longer: the grading window must be fully covered
                await asyncio.sleep(args.tail)
        else:
            await asyncio.sleep(args.duration)
        t_end = time.perf_counter()
        stuck = await stuck_report(store, [b for b in burst if b not in rec.ready_at])
        ctl.stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        monitor_stop.set()
        await asyncio.gather(*monitors, return_exceptions=True)
        result = analyse(args, rec, steady, burst, t_run, t_barrier, t_end, interview, inspector, grading, jobs)
        if pool is not None:  # how often a request had to wait for a connection, and how long (psycopg_pool counters)
            stats = pool.get_stats()
            result["pg_pool"] = {"size": pool.max_size, "requests": stats.get("requests_num"),
                                 "queued": stats.get("requests_queued", 0), "wait_ms_total": stats.get("requests_wait_ms", 0),
                                 "usage_ms_total": stats.get("usage_ms", 0)}
        result["not_ready"] = stuck
        result["teardown"] = await teardown(client, steady + burst, ctl, inspector, args.backend == "postgres")
    await http.aclose()
    if pool is not None:
        pool.close()
    return result


async def stuck_report(store: SessionStore, ids: list[str]) -> dict[str, int]:
    """Why burst sessions have no report at the end: a count per (state, pending jobs, qa_end_due set, last turn). Reads the
    stored context; counts only, no text."""
    seen: Counter = Counter()
    for sid in ids:
        try:
            ctx = await store._ctx(await store._open(sid))
        except Exception as exc:
            seen[f"unreadable ({type(exc).__name__})"] += 1
            continue
        turns = ctx.transcript.turns if ctx.transcript is not None else []
        last = f"{turns[-1].role}/{turns[-1].phase.value if turns[-1].phase else None}" if turns else "no turn"
        jobs = ",".join(f"{j.kind}:{j.trigger}" for j in ctx.pending_jobs) or "no job"
        seen[f"{ctx.state.value} | {jobs} | qa_end_due={'set' if ctx.qa_end_due is not None else 'none'} | "
             f"last turn {last} | qa_time_up={ctx.qa_time_up}"] += 1
    return dict(seen)


async def _start(session: Session, delay: float) -> None:
    await asyncio.sleep(delay)
    await session.start()


TERMINAL = frozenset({"completed", "failed", "canceled"})


async def teardown(client: Client, ids: list[str], ctl: Control, inspector: LoadInspector, delete: bool) -> dict[str, int]:
    """Memory: nothing to clean, only count what is still running. Postgres: the rows must not outlive the run, and a
    session can only be deleted once it is finished (an HR cancel is refused during a session), so every session is
    ended the way a session ends (its next answer closes it), graded at once (``inspector`` stops sleeping) and then
    deleted. A bounded loop of beats stands in for the workers, which have stopped."""
    if not delete:
        return {"left_running": sum(1 for sid in ids if await _state(client, sid) not in TERMINAL | {"evaluating"})}
    ctl.finishing.set()
    inspector.lo = inspector.hi = 0.0
    deadline = time.perf_counter() + 300

    async def finish(sid: str) -> bool:
        n = 0
        while time.perf_counter() < deadline:
            state = await _state(client, sid)
            if state in TERMINAL:
                return True
            n += 1
            if state == "awaiting_hr":  # (the workers are gone: the session was lost to HR) HR's cancel ends it
                cancel = {"type": "hr_decision", "event_id": f"{sid}:td{n}", "choice": "cancel", "actor": HR}
                await client.call("teardown.cancel", sid, "POST", f"/sessions/{sid}/events", HB, cancel, timeout=60.0)
                continue
            # one closing line, then beats (a second line would push the end back); again after ~10 s if it did not end
            speak = state == "in_qa" and n % 5 == 1
            body = {"type": "candidate_spoke", "text": SPEECH, "event_id": f"{sid}:td{n}"} if speak else {"type": "tick"}
            await client.call("teardown.beat", sid, "POST", f"/sessions/{sid}/events", HW, body, timeout=60.0)
            await asyncio.sleep(2.0)
        return False

    done = await asyncio.gather(*[finish(sid) for sid in ids])
    deleted = 0
    for sid, ok in zip(ids, done):
        if ok and await client.call("teardown.delete", sid, "DELETE", f"/sessions/{sid}", HB, timeout=30.0) is not None:
            deleted += 1
    return {"finished": sum(done), "deleted": deleted, "left": len(ids) - deleted}


async def _state(client: Client, sid: str) -> str | None:
    view = await client.call("teardown.get", sid, "GET", f"/sessions/{sid}", HB, timeout=30.0)
    return None if view is None else view["state"]


# ----- numbers ---------------------------------------------------------------------------------------------------


def analyse(args, rec: Recorder, steady, burst, t_run, t_barrier, t_end, interview, inspector, grading, jobs) -> dict:
    last_ready = max(rec.ready_at.values(), default=t_end)
    window = (t_barrier, max(last_ready, t_barrier)) if t_barrier is not None else None

    def pick(prefix: str, lo: float | None = None, hi: float | None = None) -> list[tuple[str, float, float]]:
        return [(sid, start, sec) for name, sid, start, sec in rec.samples
                if name.startswith(prefix) and (lo is None or lo <= start <= hi)]

    def block(prefix: str, lo: float | None = None, hi: float | None = None) -> dict:
        rows = pick(prefix, lo, hi)
        per: dict[str, list[float]] = {}
        for sid, _, sec in rows:
            per.setdefault(sid, []).append(sec)
        worst = max((percentile(v, 0.95) for v in per.values() if len(v) >= 5), default=float("nan"))
        return {**summary([sec for _, _, sec in rows]), "worst_session_p95": worst}

    out: dict[str, Any] = {"calls": {}, "window": None}
    for cohort in ("steady", "burst"):
        for what in ("get.running", "get.ended", "tick", "spoke", "agent_spoke"):
            key = f"{cohort}.{what}"
            if any(name.startswith(key) for name, *_ in rec.samples):
                out["calls"][key] = block(key)
                if window is not None:
                    out["calls"][key + "@grading"] = block(key, *window)
    slow = [(name, start - t_barrier, sec) for name, _, start, sec in rec.samples
            if t_barrier is not None and sec >= 0.2 and not name.startswith("teardown")]
    out["slow_calls"] = {  # calls over 200 ms, by kind, and when (seconds after the barrier) they began / ended
        "n": len(slow), "by_kind": dict(Counter(name for name, _, _ in slow)),
        "first_start_s": min((t for _, t, _ in slow), default=None),
        "last_end_s": max((t + sec for _, t, sec in slow), default=None)}
    ends = [rec.ended_at[b] for b in burst if b in rec.ended_at]
    delays = [rec.ready_at[b] - rec.ended_at[b] for b in burst if b in rec.ready_at and b in rec.ended_at]
    lag_all = [s for _, s in rec.lag]
    lag_win = [s for t, s in rec.lag if window is not None and window[0] <= t <= window[1]]
    def cores(lo: float, hi: float) -> float | None:
        """CPU cores the process kept busy between two moments (CPU time / wall time)."""
        rows = [(t, c) for t, c in rec.cpu if lo <= t <= hi]
        return (rows[-1][1] - rows[0][1]) / (rows[-1][0] - rows[0][0]) if len(rows) >= 2 else None

    if t_barrier is not None:  # second by second around the barrier: is the process out of CPU while calls are slow?
        out["cpu_timeline"] = [(round(t0 - t_barrier), round((c1 - c0) / (t1 - t0), 2))
                               for (t0, c0), (t1, c1) in zip(rec.cpu, rec.cpu[1:])
                               if -3 <= t0 - t_barrier <= 15 and t1 > t0]
    out["cpu_cores"] = {"whole_run": cores(rec.t0, t_end),
                        "first_30s_after_barrier": cores(t_barrier, t_barrier + 30) if t_barrier is not None else None,
                        "grading_window": cores(*window) if window is not None else None}
    per_call: dict[str, Any] = {}
    for call in ("get_tuple", "put", "put_writes"):
        secs = [sec for name, _, sec in rec.saver if name == call]
        per_call[call] = summary(secs)
    peak = 0
    if t_barrier is not None:  # most checkpoint calls begun in one second, over the 60 s around the barrier
        bins = Counter(int(start - t_barrier) for _, start, _ in rec.saver if -10 <= start - t_barrier <= 50)
        peak = max(bins.values(), default=0)
    out["checkpointer"] = {"calls": per_call, "total": len(rec.saver), "peak_started_per_s": peak}
    out.update({
        "args": {k: v for k, v in vars(args).items()},
        "wall_s": t_end - rec.t0,
        "window": None if window is None else {"start_after_barrier_s": 0.0, "length_s": window[1] - window[0]},
        "timeouts": rec.timeouts,
        "failures": dict(rec.failures),
        "burst": {"sessions": len(burst), "ended": len(ends), "ready": len(rec.ready_at),
                  "end_spread_s": (max(ends) - min(ends)) if ends else None,
                  "end_to_ready": summary(delays),
                  "barrier_to_last_ready_s": (last_ready - t_barrier) if t_barrier is not None and rec.ready_at else None},
        "event_loop_lag_s": {"all": summary(lag_all), "grading_window": summary(lag_win) if window else None},
        "queue_max": {"queued": max((q for _, q, _ in rec.queue), default=0),
                      "running": max((r for _, _, r in rec.queue), default=0)},
        "webhooks": dict(rec.hooks),
        "interview_calls": interview.calls,
        "inspector_calls": inspector.calls,
        "settings": {"grader": grading.model_dump(), "jobs": jobs.model_dump()},
        "steady_spoke": None,
    })
    return out


def render(result: dict) -> str:
    a = result["args"]
    lines = [f"backend={a['backend']} steady={a['steady']} burst={a['burst']} agent_delay={a['agent_delay']}s "
             f"grade_delay={a['grade_delay']}s C={a['grader_concurrency']} wall={result['wall_s']:.0f}s",
             f"worker timeouts (>{WORKER_TIMEOUT_S:.0f}s): {result['timeouts']}   failures: {result['failures'] or 'none'}",
             f"{'call':34} {'n':>6} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>9} {'worst-session p95':>18}"]
    for key, row in sorted(result["calls"].items()):
        lines.append(f"{key:34} {row['n']:6d} {row['p50'] * 1000:8.1f} {row['p95'] * 1000:8.1f} "
                     f"{row['max'] * 1000:9.1f} {row['worst_session_p95'] * 1000:15.1f} ms")
    lag = result["event_loop_lag_s"]
    lines.append(f"event-loop lag all: p95 {lag['all']['p95'] * 1000:.1f} ms, max {lag['all']['max'] * 1000:.1f} ms"
                 + (f"; in the grading window: p95 {lag['grading_window']['p95'] * 1000:.1f} ms, "
                    f"max {lag['grading_window']['max'] * 1000:.1f} ms" if lag["grading_window"] and lag["grading_window"]["n"] else ""))
    b = result["burst"]
    if b["sessions"]:
        e = b["end_to_ready"]
        lines.append(f"burst: {b['ended']}/{b['sessions']} ended (spread {b['end_spread_s'] or 0:.1f}s), "
                     f"{b['ready']}/{b['sessions']} report.ready; end->ready p50 {e['p50']:.1f}s p95 {e['p95']:.1f}s "
                     f"max {e['max']:.1f}s; barrier->last ready {b['barrier_to_last_ready_s'] or float('nan'):.1f}s; "
                     f"queue max queued {result['queue_max']['queued']} running {result['queue_max']['running']}")
    cp = result.get("checkpointer")
    if cp and cp["total"]:
        lines.append("checkpointer calls (waits included): " + "; ".join(
            f"{n} x{v['n']} p50 {v['p50'] * 1000:.1f} ms p95 {v['p95'] * 1000:.1f} ms max {v['max'] * 1000:.0f} ms"
            for n, v in cp["calls"].items()) + f"; peak {cp['peak_started_per_s']} started in one second near the barrier")
    if result.get("cpu_timeline"):
        lines.append("CPU cores busy, second by second from -3 s to +15 s around the barrier: "
                     + " ".join(f"{t:+d}s:{c:.2f}" for t, c in result["cpu_timeline"]))
    cpu = result.get("cpu_cores", {})
    lines.append("CPU cores busy: " + ", ".join(f"{k.replace('_', ' ')} {v:.2f}" for k, v in cpu.items() if v is not None))
    if result.get("pg_pool"):
        g = result["pg_pool"]
        lines.append(f"pg pool: {g['size']} connections, {g['requests']} requests, {g['queued']} had to wait "
                     f"(total {(g['wait_ms_total'] or 0) / 1000:.0f}s waiting, {(g['usage_ms_total'] or 0) / 1000:.0f}s in use)")
    slow = result.get("slow_calls")
    if slow and slow["n"]:
        lines.append(f"calls over 200 ms: {slow['n']} ({slow['by_kind']}), between {slow['first_start_s']:.1f}s and "
                     f"{slow['last_end_s']:.1f}s after the barrier")
    if result.get("not_ready"):
        lines.append("sessions without a report at the end: " + "; ".join(f"{n}x {k}" for k, n in result["not_ready"].items()))
    lines.append(f"webhooks at the sink: {result['webhooks']}; interview calls {result['interview_calls']}; "
                 f"inspector calls {result['inspector_calls']}; teardown {result['teardown']}")
    if result.get("logs"):
        lines.append("WARNING+ log records: " + "; ".join(f"{n}x {k}" for k, n in sorted(result["logs"].items())))
    return "\n".join(lines)


def git_head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:  # not a git checkout: the number just has no hash
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--steady", type=int, default=0, help="sessions whose candidate keeps talking (config a, c)")
    p.add_argument("--burst", type=int, default=0, help="sessions that all end at the barrier (config b, c)")
    p.add_argument("--sessions", type=int, default=None,
                   help="shorthand: N steady sessions when no burst is given, else ignored")
    p.add_argument("--agent-delay", type=float, default=6.0, help="seconds an AI turn takes (a real sleep)")
    p.add_argument("--grade-delay", default="25..50", help="seconds a grading takes: A..B (uniform) or A")
    p.add_argument("--grader-concurrency", type=int, default=4, help="GRADER_CONCURRENCY")
    p.add_argument("--llm-workers", type=int, default=JobSettings().llm_workers, help="ORCH_LLM_WORKERS")
    p.add_argument("--reply-wait", type=float, default=JobSettings().reply_wait_s, help="ORCH_REPLY_WAIT_S")
    p.add_argument("--backend", choices=("memory", "postgres"), default="memory")
    p.add_argument("--pg-pool-size", type=int, default=None,
                   help="postgres: connections in the pool (default: the server's own, the library's 4)")
    p.add_argument("--saver-shards", type=int, default=SAVER_SHARDS,
                   help="postgres: ORCH_SAVER_SHARDS (default: the server's own; 1 = one saver, as before the fix)")
    p.add_argument("--duration", type=float, default=150.0, help="steady-only run: seconds to keep talking")
    p.add_argument("--tail", type=float, default=30.0, help="with steady + burst: seconds the steady ones go on after")
    p.add_argument("--get-period", type=float, default=5.0, help="seconds between the backend's GETs of a session")
    p.add_argument("--ramp", type=float, default=10.0, help="seconds over which the sessions are created")
    p.add_argument("--settle", type=float, default=10.0, help="seconds of quiet between the warm-up and the barrier")
    p.add_argument("--warmup-timeout", type=float, default=300.0)
    p.add_argument("--timeout", type=float, default=1500.0, help="seconds after the barrier to wait for the reports")
    p.add_argument("--qa-silence-s", type=int, default=3600,
                   help="seconds of silence before the AI nudges the candidate (default: never during a run; a quiet "
                        "burst session would be nudged every 20 s and the nudges, not the end, would be measured)")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--out", default=None, help="write the result as JSON to this path")
    args = p.parse_args(argv)
    if args.sessions is not None and not args.burst and not args.steady:
        args.steady = args.sessions
    if not (args.steady or args.burst):
        p.error("give --steady and/or --burst (or --sessions)")
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.ERROR)
    counter = LogCounter()
    logging.getLogger().addHandler(counter)
    result = asyncio.run(run(args))
    result["logs"] = dict(counter.counts)
    result["meta"] = {"commit": git_head(), "date": time.strftime("%Y-%m-%d %H:%M"), "cpus": os.cpu_count(),
                      "python": platform.python_version(), "machine": platform.platform()}
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=2, default=str))
    print(render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
