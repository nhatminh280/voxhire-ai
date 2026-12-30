"""Durable grading queue and the grading loop (plan đợt 3, Task 6; spec 8.1).

A grading job (``SlowJob(kind="evaluation")``) is put in ``GradingQueue`` with its evidence; ``GraderLoop`` claims
jobs under a lease, grades several sessions at once in its own threads (``InspectorPort.evaluate_session``) and
sends the result back as ``evaluation_done`` / ``evaluation_failed`` (``SessionStore.send(caller="job")``).
Fake inspectors hold their answer on a ``threading.Event``; time is a ``FakeClock``. No LLM, no real sleep.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import EvaluationContract, SlowJob
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.background.grading import (
    PROVIDER_DOWN_S, GraderLoop, MemoryGradingQueue, PostgresGradingQueue, backoff_s)
from app.orchestrator.config import GraderSettings, grader_settings
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.ports import ProviderUnavailable, RateLimited
from app.orchestrator.store.registry import MemoryRegistry
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import RULES, V2_T0, FakeClock, make_spec, v2_ctx
from test.orchestrator.test_report import _card

JUDGE_WAIT = RULES.judge_wait_s
WAIT_S = 5.0  # safety net for a thread to reach the fake inspector; never an ordering sleep
SETTINGS = GraderSettings(concurrency=2, attempt_timeout_s=300.0, max_attempts=3, lease_s=360.0)


# ----- helpers --------------------------------------------------------------------------------------------


class GatedInspector:
    """``evaluate_session`` waits on ``release`` and counts how many run at once; ``failures`` raise first, in order."""

    def __init__(self, failures: list[BaseException] | None = None, gated: bool = True) -> None:
        self.release = threading.Event()
        if not gated:
            self.release.set()
        self.failures = list(failures or [])
        self.started = threading.Semaphore(0)
        self._lock = threading.Lock()
        self.running = self.max_running = 0
        self.calls: list[str] = []

    def evaluate(self, inp):  # v1 port, never called here
        raise AssertionError("v1 evaluate called")

    def evaluate_session(self, evidence) -> EvaluationContract:
        with self._lock:
            self.calls.append(evidence.session_id)
            self.running += 1
            self.max_running = max(self.max_running, self.running)
            failure = self.failures.pop(0) if self.failures else None
        self.started.release()
        try:
            if failure is not None:
                raise failure
            assert self.release.wait(WAIT_S), "test never released the inspector"
            return EvaluationContract(interview_id=evidence.session_id, scorecard=_card(), source="fake")
        finally:
            with self._lock:
                self.running -= 1


async def started(inspector: GatedInspector, n: int) -> None:
    """Wait until ``n`` more calls reached the inspector (bounded)."""
    for _ in range(n):
        assert await asyncio.to_thread(inspector.started.acquire, timeout=WAIT_S)


async def oa_store(tmp_path, n: int, clock: FakeClock, **kw) -> tuple[SessionStore, list[str]]:
    """``n`` oa sessions that ended with both problems submitted and no judge result: one sweep after the judge
    window issues each one's first grading job, which the store puts in its queue."""
    store = SessionStore(mock_ports, kw.pop("saver", None) or MemorySaver(), clock, report_dir=tmp_path, **kw)
    ids = []
    for i in range(n):
        spec = make_spec("oa", session_id=f"s-oa-{i}")
        await store.create_v2(spec)
        for event in ({"type": "candidate_joined"}, {"type": "precheck_result", "passed": True, "consent": True},
                      {"type": "part_submitted", "part": "quiz"},
                      {"type": "part_submitted", "part": "coding", "problem_index": 0},
                      {"type": "part_submitted", "part": "coding", "problem_index": 1}):
            await store.send(spec.session_id, event, caller="backend")
        ids.append(spec.session_id)
    clock.advance(JUDGE_WAIT)
    await store.sweep_due()
    return store, ids


async def state_of(store: SessionStore, sid: str) -> str:
    return (await store.get(sid)).state


def grading_job(store_ctx) -> SlowJob:
    return next(j for j in store_ctx.pending_jobs if j.kind == "evaluation")


async def ctx_of(store: SessionStore, sid: str):
    return await store._ctx(await store._open(sid))


def job(sid: str, n: int, version: int, trigger: str = "first") -> SlowJob:
    return SlowJob(job_id=f"{sid}:j{n}", kind="evaluation", trigger=trigger, evidence_version=version,
                   issued_at=V2_T0)


def evidence(sid: str, version: int):
    return build_evidence(v2_ctx(make_spec("oa", session_id=sid)), version)


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
def queue_env(request):
    """(queue factory, clock, prefix): ids are ``prefix + name``, so a shared database never mixes rows of runs."""
    clock = FakeClock(V2_T0)
    if request.param == "memory":
        queue = MemoryGradingQueue(lease_s=SETTINGS.lease_s, clock=clock)  # one per process: "new" is the same
        yield (lambda: queue), clock, ""
        return
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    schema = f"orchtest_{uuid.uuid4().hex[:12]}"  # a schema per run: claims never meet another run's rows

    def make():
        queue = PostgresGradingQueue(pool, lease_s=SETTINGS.lease_s, clock=clock, schema=schema)
        queue.setup()
        return queue

    try:
        yield make, clock, ""
    finally:
        try:
            with pool.connection() as conn:
                conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        finally:
            pool.close()


# ----- the queue ------------------------------------------------------------------------------------------


def test_enqueue_is_idempotent_per_evidence_version(queue_env):
    make, clock, p = queue_env
    queue = make()
    assert queue.enqueue(job(p + "s1", 1, 1), evidence(p + "s1", 1), 0) is True
    assert queue.enqueue(job(p + "s1", 1, 1), evidence(p + "s1", 1), 0) is False  # the same job again (a restart)
    assert queue.enqueue(job(p + "s1", 7, 1), evidence(p + "s1", 1), 0) is False  # same session and version
    assert make().enqueue(job(p + "s1", 1, 1), evidence(p + "s1", 1), 0) is False  # also through a new instance
    (claimed,) = queue.claim(10, clock())
    assert (claimed.job_id, claimed.session_id, claimed.evidence_version, claimed.attempts) == (p + "s1:j1",
                                                                                             p + "s1", 1, 0)
    assert claimed.evidence == evidence(p + "s1", 1)
    # a newer version of the same session is a new job; the older one, still queued, is never graded
    assert queue.enqueue(job(p + "s2", 1, 1), evidence(p + "s2", 1), 0) is True
    assert queue.enqueue(job(p + "s2", 2, 2), evidence(p + "s2", 2), 1) is True
    assert [(j.job_id, j.evidence_version) for j in queue.claim(10, clock())] == [(p + "s2:j2", 2)]


def test_priority_first_report_before_regrade(queue_env):
    make, clock, p = queue_env
    queue = make()
    queue.enqueue(job(p + "a", 3, 2, "rescore"), evidence(p + "a", 2), 1)
    clock.advance(1)
    queue.enqueue(job(p + "b", 1, 1), evidence(p + "b", 1), 0)
    clock.advance(1)
    queue.enqueue(job(p + "c", 1, 1), evidence(p + "c", 1), 0)
    # first reports (priority 0) by age, then the regrade, though it was queued first
    assert [j.session_id for j in queue.claim(1, clock())] == [p + "b"]
    assert [j.session_id for j in queue.claim(5, clock())] == [p + "c", p + "a"]


async def test_store_queues_first_report_at_0_and_regrade_at_1(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    first = grading_job(await ctx_of(store, sid))
    (row,) = store.grading.rows()
    assert (row.job_id, row.priority, row.evidence_version) == (first.job_id, 0, 1)
    assert row.evidence == build_evidence(await ctx_of(store, sid), 1)
    await store.send(sid, {"type": "evaluation_done", "job_id": first.job_id, "evidence_version": 1,
                           "evaluation": MockInspector().evaluate_session(row.evidence).model_dump(mode="json")},
                     caller="job")
    await store.send(sid, {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    regrade = grading_job(await ctx_of(store, sid))
    assert await state_of(store, sid) == "completed"
    assert {(r.job_id, r.priority) for r in store.grading.rows()} == {(first.job_id, 0), (regrade.job_id, 1)}


def test_expired_lease_is_claimed_again(queue_env):
    make, clock, p = queue_env
    queue = make()
    queue.enqueue(job(p + "s1", 1, 1), evidence(p + "s1", 1), 0)
    (first,) = queue.claim(5, clock())
    assert queue.claim(5, clock() + SETTINGS.lease_s - 1) == []  # leased: nobody else takes it
    assert first.first_tried_at is None  # a claim alone starts no age clock
    (again,) = queue.claim(5, clock() + SETTINGS.lease_s)  # its grader died: the lease ran out
    # a lost lease counts as a failed attempt: a job that kills its process is not retried forever
    assert (again.job_id, again.attempts, again.last_error_code) == (first.job_id, 1, "lease_expired")
    assert again.first_tried_at == clock() + SETTINGS.lease_s
    queue.finish(first.job_id)
    assert queue.claim(5, clock() + 10 * SETTINGS.lease_s) == []
    # a failed attempt waits for its retry time, and counts
    queue.enqueue(job(p + "s2", 1, 1), evidence(p + "s2", 1), 0)
    (j,) = queue.claim(5, clock())
    queue.fail(j.job_id, "timeout", clock() + 30)
    assert queue.claim(5, clock() + 29) == []
    (retry,) = queue.claim(5, clock() + 30)
    assert (retry.attempts, retry.last_error_code, retry.first_tried_at) == (1, "timeout", clock())
    queue.fail(retry.job_id, "rate_limited", clock() + 40, counts=False)
    (retry,) = queue.claim(5, clock() + 40)
    assert retry.attempts == 1
    queue.release(retry.job_id)  # handed back at shutdown: claimable at once, nothing counted or recorded
    (retry,) = queue.claim(5, clock() + 40)
    assert (retry.attempts, retry.last_error_code, retry.first_tried_at) == (1, "rate_limited", clock())
    queue.enqueue(job(p + "s3", 1, 1), evidence(p + "s3", 1), 0)
    (fresh,) = queue.claim(5, clock() + 50)
    queue.release(fresh.job_id)
    (fresh,) = queue.claim(5, clock() + 50)
    assert (fresh.job_id, fresh.attempts, fresh.last_error_code, fresh.first_tried_at) == (p + "s3:j1", 0, None, None)
    queue.finish(fresh.job_id)
    queue.fail(retry.job_id, "timeout", None)  # given up
    assert queue.claim(5, clock() + 10 * SETTINGS.lease_s) == []
    assert queue.counts() == {"queued": 0, "running": 0}


@pytest.mark.postgres
def test_postgres_queue_claim_skip_locked():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    clock = FakeClock(V2_T0)
    p, schema = "", f"orchtest_{uuid.uuid4().hex[:12]}"
    try:
        queue = PostgresGradingQueue(pool, lease_s=SETTINGS.lease_s, clock=clock, schema=schema)
        queue.setup()
        queue.setup()  # idempotent
        for i in range(6):
            queue.enqueue(job(f"{p}s{i}", 1, 1), evidence(f"{p}s{i}", 1), 0)
            clock.advance(1)
        # another grader holds the oldest row inside its claim: this claim skips it instead of waiting
        with pool.connection() as conn, conn.transaction():
            conn.execute(f"SELECT job_id FROM {schema}.grading_jobs WHERE job_id = %s FOR UPDATE",
                         (f"{p}s0:j1",))
            got = [j.session_id for j in queue.claim(2, clock())]
        assert got == [f"{p}s1", f"{p}s2"]
        # claims from many threads at once never hand out a row twice
        results: list[list[str]] = []
        barrier = threading.Barrier(4)

        def claim() -> None:
            barrier.wait(WAIT_S)
            results.append([j.job_id for j in queue.claim(1, clock())])

        threads = [threading.Thread(target=claim) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(WAIT_S)
        ids = [i for r in results for i in r]
        assert sorted(ids) == sorted({f"{p}s0:j1", f"{p}s3:j1", f"{p}s4:j1", f"{p}s5:j1"})
    finally:
        try:
            with pool.connection() as conn:
                conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        finally:
            pool.close()


def test_grader_settings_come_from_env():
    assert grader_settings({}) == GraderSettings()
    assert GraderSettings() == GraderSettings(concurrency=4, attempt_timeout_s=300, max_attempts=3, lease_s=360,
                                              max_age_s=3600)
    got = grader_settings({"GRADER_CONCURRENCY": "8", "GRADER_ATTEMPT_TIMEOUT_S": "60", "GRADER_MAX_ATTEMPTS": "2",
                           "GRADER_LEASE_S": "90", "GRADER_MAX_AGE_S": "600"})
    assert got == GraderSettings(concurrency=8, attempt_timeout_s=60, max_attempts=2, lease_s=90, max_age_s=600)
    for name, bad in (("GRADER_CONCURRENCY", "0"), ("GRADER_MAX_ATTEMPTS", "1.5"), ("GRADER_ATTEMPT_TIMEOUT_S", "-1"),
                      ("GRADER_LEASE_S", "x"), ("GRADER_MAX_AGE_S", "0")):
        with pytest.raises(ValueError, match=name):
            grader_settings({name: bad})
    with pytest.raises(ValueError, match="GRADER_LEASE_S"):
        grader_settings({"GRADER_LEASE_S": "300"})  # no longer than an attempt


# ----- the loop -------------------------------------------------------------------------------------------


async def test_concurrency_cap_is_respected(tmp_path):
    clock = FakeClock(V2_T0)
    store, ids = await oa_store(tmp_path, 5, clock)
    inspector = GatedInspector()
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 2
    await started(inspector, 2)
    assert await loop.run_once() == 0  # both slots are busy
    assert store.grading.counts() == {"queued": 3, "running": 2}
    inspector.release.set()
    await asyncio.wait_for(loop.settle(), WAIT_S)
    while await loop.run_once():
        await asyncio.wait_for(loop.settle(), WAIT_S)
    assert inspector.max_running == 2 and sorted(inspector.calls) == sorted(ids)
    assert [await state_of(store, sid) for sid in ids] == ["completed"] * 5
    assert store.grading.counts() == {"queued": 0, "running": 0}


async def test_timed_out_attempt_keeps_its_slot_until_its_thread_ends(tmp_path):
    clock = FakeClock(V2_T0)
    store, ids = await oa_store(tmp_path, 2, clock)
    inspector = GatedInspector()
    loop = GraderLoop(store.grading, store, lambda: inspector,
                      SETTINGS.model_copy(update={"concurrency": 1, "attempt_timeout_s": 0.05}), clock=clock)
    assert await loop.run_once() == 1
    await started(inspector, 1)
    await asyncio.wait_for(loop.settle(), WAIT_S)  # the attempt timed out; its thread still waits in the inspector
    assert await loop.run_once() == 0  # so no second LLM call starts beside it
    inspector.release.set()
    await asyncio.wait_for(loop.drain_threads(), WAIT_S)
    clock.advance(30)
    assert await loop.run_once() == 1


async def test_retry_then_evaluation_failed(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector(failures=[RuntimeError("boom")] * 3)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    for wait in (30, 120):  # 30 s, then 2' between attempts
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        assert await state_of(store, sid) == "evaluating"
        clock.advance(wait - 1)
        assert await loop.run_once() == 0
        clock.advance(1)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    view = await store.get(sid)
    assert view.state == "failed" and view.hr_decision["options"] == ["rescore", "cancel"]
    assert len(inspector.calls) == 3
    ctx = await ctx_of(store, sid)
    assert ctx.end_reason.value == "evaluation_failed" and ctx.pending_jobs == []
    (row,) = store.grading.rows()
    assert (row.status, row.attempts, row.last_error_code) == ("failed", 3, "inspector_error")
    clock.advance(10_000)
    assert await loop.run_once() == 0


async def test_rate_limit_backs_off_without_burning_attempts(tmp_path):
    clock = FakeClock(V2_T0)
    store, ids = await oa_store(tmp_path, 2, clock)
    inspector = GatedInspector(failures=[RateLimited(retry_after_s=5), RateLimited()], gated=False)
    one_try = SETTINGS.model_copy(update={"max_attempts": 1, "concurrency": 1})  # any counted failure would fail it
    loop = GraderLoop(store.grading, store, lambda: inspector, one_try, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    clock.advance(4)
    assert await loop.run_once() == 0  # the provider asked for 5 s: no job of any session starts meanwhile
    clock.advance(1)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)  # rate limited again, no retry-after: 30 s
    clock.advance(29)
    assert await loop.run_once() == 0
    clock.advance(1)
    while await loop.run_once():
        await asyncio.wait_for(loop.settle(), WAIT_S)
    assert [await state_of(store, sid) for sid in ids] == ["completed"] * 2
    assert all(r.attempts == 0 for r in store.grading.rows())


async def test_endless_rate_limits_end_at_the_job_age_limit(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector(failures=[RateLimited(retry_after_s=600)] * 100, gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    for _ in range(6):  # every 10' the provider still says "later"; none of it counts as an attempt
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        assert await state_of(store, sid) == "evaluating"
        clock.advance(600)
    assert await loop.run_once() == 1  # an hour after it was queued: no more tries
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert len(inspector.calls) == 6
    assert await state_of(store, sid) == "failed"
    (row,) = store.grading.rows()
    assert (row.status, row.last_error_code) == ("failed", "max_age")


async def test_provider_unavailable_waits_without_an_attempt(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid, other) = await oa_store(tmp_path, 2, clock)
    inspector = GatedInspector(failures=[ProviderUnavailable()], gated=False)
    one_try = SETTINGS.model_copy(update={"max_attempts": 1, "concurrency": 1})  # any counted failure would fail it
    loop = GraderLoop(store.grading, store, lambda: inspector, one_try, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    first, second = store.grading.rows()
    assert first.session_id == sid and second.session_id == other
    assert (first.status, first.attempts, first.last_error_code, first.first_tried_at) == (
        "queued", 0, "provider_unavailable", None)
    assert first.lease_until == pytest.approx(clock() + PROVIDER_DOWN_S)  # 300 s: no retry-after given
    assert (second.status, second.lease_until, second.last_error_code) == ("queued", None, None)  # untouched
    assert loop._errors["provider_unavailable"] == 1
    assert await state_of(store, sid) == "evaluating"
    assert (await ctx_of(store, sid)).end_reason is None  # no evaluation_failed was sent
    clock.advance(PROVIDER_DOWN_S - 1)
    assert await loop.run_once() == 0  # the loop pause: the second session, due and free, is not claimed either
    assert len(inspector.calls) == 1
    clock.advance(1)
    while await loop.run_once():
        await asyncio.wait_for(loop.settle(), WAIT_S)
    assert [await state_of(store, s) for s in (sid, other)] == ["completed"] * 2
    assert len(inspector.calls) == 3
    assert all(r.attempts == 0 for r in store.grading.rows())


async def test_bad_config_while_building_the_port_pauses_the_queue_without_an_attempt(tmp_path):
    # Review I-1: ``live_session_ports()`` calls ``load_settings()``; a broken config there is the same for every session.
    from app.llm.errors import LlmConfigError
    from app.orchestrator.adapters.live.inspector import inspector_for_grading

    def broken_factory():
        raise LlmConfigError("configs/llm.toml is missing")

    clock = FakeClock(V2_T0)
    store, (sid, _other) = await oa_store(tmp_path, 2, clock)
    one_try = SETTINGS.model_copy(update={"max_attempts": 1, "concurrency": 1})  # a counted failure would fail the job
    loop = GraderLoop(store.grading, store, inspector_for_grading(broken_factory), one_try, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    first = store.grading.rows()[0]
    assert (first.status, first.attempts, first.last_error_code) == ("queued", 0, "provider_unavailable")
    assert loop._errors["provider_unavailable"] == 1 and loop._errors["inspector_error"] == 0
    assert await state_of(store, sid) == "evaluating"
    assert await loop.run_once() == 0  # paused


def test_inspector_for_grading_maps_only_config_errors_and_returns_the_inspector():
    from app.llm.errors import LlmConfigError
    from app.orchestrator.adapters.live.inspector import inspector_for_grading

    sentinel = object()
    assert inspector_for_grading(lambda: SimpleNamespace(inspector=sentinel))() is sentinel
    original = LlmConfigError("bad config")

    def config_error():
        raise original

    with pytest.raises(ProviderUnavailable) as info:
        inspector_for_grading(config_error)()
    assert info.value.__cause__ is original

    def other_error():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        inspector_for_grading(other_error)()


async def test_provider_unavailable_with_retry_after_zero_retries_at_once(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector(failures=[ProviderUnavailable(retry_after_s=0)], gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)  # read as ``RateLimited`` does
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "completed"


async def test_provider_unavailable_pauses_every_session_and_uses_retry_after(tmp_path, caplog):
    clock = FakeClock(V2_T0)
    store, ids = await oa_store(tmp_path, 2, clock)
    inspector = GatedInspector(failures=[ProviderUnavailable(retry_after_s=45)], gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS.model_copy(update={"concurrency": 1}),
                      clock=clock)
    with caplog.at_level(logging.WARNING, logger="app.orchestrator.grading"):
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
    (line,) = [r.getMessage() for r in caplog.records if "provider_unavailable" in r.getMessage()]
    assert "45 s" in line and ids[0] in line  # job id, session id and the pause: nothing else
    clock.advance(44)
    assert await loop.run_once() == 0  # no job of any session starts meanwhile
    clock.advance(1)
    while await loop.run_once():
        await asyncio.wait_for(loop.settle(), WAIT_S)
    assert [await state_of(store, sid) for sid in ids] == ["completed"] * 2
    assert all(r.attempts == 0 for r in store.grading.rows())


@pytest.mark.parametrize("earlier_failure", [False, True], ids=["fresh", "after-an-ordinary-failure"])
async def test_provider_outage_longer_than_max_age_does_not_fail_the_job(tmp_path, earlier_failure):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    outage = [ProviderUnavailable(retry_after_s=600)] * 8  # 80 minutes of "no credit": past max_age_s (1 h)
    inspector = GatedInspector(failures=[RuntimeError("x"), *outage] if earlier_failure else outage, gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    if earlier_failure:  # first_tried_at is set by it, long before the outage ends
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        clock.advance(30)
    for _ in range(8):
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        assert await state_of(store, sid) == "evaluating"
        clock.advance(600)
    assert clock() - V2_T0 > SETTINGS.max_age_s
    assert await loop.run_once() == 1  # the provider is back
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "completed"
    (row,) = store.grading.rows()
    assert (row.status, row.last_error_code) == ("done", "provider_unavailable")
    assert row.attempts == (1 if earlier_failure else 0)


async def test_ordinary_failure_after_an_outage_restarts_the_age_clock(tmp_path):
    """One ordinary failure (age clock started), an outage past max_age_s, then another ordinary failure after
    recovery: the job is not given up as ``max_age``; it gets its remaining attempts."""
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector(failures=[RuntimeError("x"), ProviderUnavailable(retry_after_s=4000), RuntimeError("y")],
                               gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1  # attempt 1 fails: first_tried_at is set
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert store.grading.rows()[0].first_tried_at is not None
    clock.advance(30)
    assert await loop.run_once() == 1  # the outage begins
    await asyncio.wait_for(loop.settle(), WAIT_S)
    (row,) = store.grading.rows()
    assert (row.attempts, row.first_tried_at, row.last_error_code) == (1, None, "provider_unavailable")
    clock.advance(4000)  # past max_age_s since the first failure
    assert await loop.run_once() == 1  # the provider is back, an ordinary failure
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "evaluating"
    (row,) = store.grading.rows()
    assert (row.status, row.attempts, row.last_error_code) == ("queued", 2, "inspector_error")
    assert row.first_tried_at == clock()  # the clock restarted here
    clock.advance(backoff_s(2))
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "completed"
    assert loop._errors["max_age"] == 0


def test_provider_unavailable_resets_first_tried_at(queue_env):
    make, clock, p = queue_env
    queue = make()
    queue.enqueue(job(p + "s1", 1, 1), evidence(p + "s1", 1), 0)
    (j,) = queue.claim(5, clock())
    queue.fail(j.job_id, "provider_unavailable", clock() + 300, counts=False, restart_age=True)
    (again,) = queue.claim(5, clock() + 300)  # never set: stays unset
    assert (again.attempts, again.last_error_code, again.first_tried_at) == (0, "provider_unavailable", None)
    queue.fail(again.job_id, "timeout", clock() + 330)  # an ordinary failure starts the age clock as ever
    (third,) = queue.claim(5, clock() + 330)
    assert (third.attempts, third.first_tried_at) == (1, clock())
    queue.fail(third.job_id, "provider_unavailable", clock() + 700, counts=False, restart_age=True)
    (fourth,) = queue.claim(5, clock() + 700)  # one already set is reset
    assert (fourth.attempts, fourth.first_tried_at) == (1, None)


async def test_backlog_alone_does_not_fail_a_job_by_age(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    clock.advance(2 * SETTINGS.max_age_s)  # waited in a long queue, never tried
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "completed"


async def test_old_backlog_job_handed_back_at_shutdown_keeps_its_retries(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    clock.advance(2 * SETTINGS.max_age_s)  # waited 2 h in a long queue
    stopped = GatedInspector()
    deploy = GraderLoop(store.grading, store, lambda: stopped, SETTINGS, clock=clock)
    assert await deploy.run_once() == 1
    await started(stopped, 1)
    await asyncio.wait_for(deploy.close(), WAIT_S)  # a deploy: the job goes back, untried
    stopped.release.set()
    inspector = GatedInspector(failures=[RuntimeError("x"), RuntimeError("y")], gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    for wait in (30, 120, 0):  # all three attempts, as for any job
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        clock.advance(wait)
    assert len(inspector.calls) == 3 and await state_of(store, sid) == "completed"


async def test_old_backlog_job_with_one_transient_error_keeps_its_retries(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    clock.advance(2 * SETTINGS.max_age_s)
    inspector = GatedInspector(failures=[RuntimeError("x")], gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    clock.advance(30)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert len(inspector.calls) == 2 and await state_of(store, sid) == "completed"


async def test_spent_budget_is_a_counted_failure(tmp_path):
    from app.llm.errors import LlmBudgetExceeded

    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector(failures=[LlmBudgetExceeded("budget spent")] * 3)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    for wait in (30, 120, 0):
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        clock.advance(wait)
    assert len(inspector.calls) == 3 and await state_of(store, sid) == "failed"
    (row,) = store.grading.rows()
    assert (row.status, row.attempts, row.last_error_code) == ("failed", 3, "inspector_error")


async def test_jobs_lost_with_their_process_end_after_the_attempts(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    for _ in range(SETTINGS.max_attempts):  # three processes died inside this job
        assert len(store.grading.claim(5, clock())) == 1
        clock.advance(SETTINGS.lease_s)
    inspector = GatedInspector(gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert inspector.calls == [] and await state_of(store, sid) == "failed"


async def test_a_failing_queue_never_stops_the_loop(tmp_path, caplog):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock, grading=_FlakyQueue(clock=clock))
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS, clock=clock, poll_s=0.01, summary_s=0)
    with caplog.at_level(logging.ERROR, logger="app.orchestrator.grading"):
        task = asyncio.create_task(loop.run())
        try:
            async def completed() -> None:
                while await state_of(store, sid) != "completed":
                    await asyncio.sleep(0)

            await asyncio.wait_for(completed(), WAIT_S)  # the first claim and every summary failed meanwhile
            assert not task.done()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    lines = [r.getMessage() for r in caplog.records]
    assert any("claim failed (ConnectionError)" in line for line in lines)
    assert any("summary failed (ConnectionError)" in line for line in lines)
    assert all(sid not in line for line in lines if "failed (" in line)


async def test_double_delivery_gives_one_report_ready(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector()
    a = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    b = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await a.run_once() == 1
    await started(inspector, 1)
    clock.advance(SETTINGS.lease_s)  # a looks dead: b takes the same job
    assert await b.run_once() == 1
    await started(inspector, 1)
    inspector.release.set()
    await asyncio.wait_for(asyncio.gather(a.settle(), b.settle()), WAIT_S)
    assert await state_of(store, sid) == "completed"
    to_completed = [r for r in store.webhook_outbox._rows.values()
                    if r.type == "session.state_changed" and r.body["data"]["to"] == "completed"]
    assert len(to_completed) == 1  # the second result was refused as stale
    (row,) = store.grading.rows()
    assert row.status == "done"


async def test_job_of_a_canceled_session_is_skipped(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    job_id = grading_job(await ctx_of(store, sid)).job_id
    await agent_failed(store, sid, clock)
    await store.send(sid, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"}, caller="backend")
    assert await state_of(store, sid) == "canceled"
    inspector = GatedInspector(gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert inspector.calls == []  # not graded, nothing sent
    (row,) = store.grading.rows()
    assert (row.job_id, row.status) == (job_id, "done")


async def test_pending_job_left_after_a_failure_is_not_queued(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock, grading=_FailingQueue())  # the job never reaches the queue
    assert grading_job(await ctx_of(store, sid)) is not None
    await agent_failed(store, sid, clock)
    assert grading_job(await ctx_of(store, sid)) is not None  # left in ctx (Task 5): never to be graded
    store.grading = MemoryGradingQueue(clock=clock)
    await store.sweep_due()
    await store.send(sid, {"type": "tick"}, caller="sweeper")
    assert store.grading.rows() == []


async def test_restart_resumes_queued_jobs(tmp_path):
    clock = FakeClock(V2_T0)
    saver, registry, queue = MemorySaver(), MemoryRegistry(), MemoryGradingQueue(lease_s=SETTINGS.lease_s, clock=clock)
    claimed, unqueued = "s-oa-0", "s-oa-1"
    # the old process: the enqueue of one job was lost; it claimed the other and died inside the Inspector
    old, _ = await oa_store(tmp_path, 2, clock, saver=saver, registry=registry,
                            grading=_LosingQueue(queue, {unqueued}))
    assert {r.session_id for r in queue.rows()} == {claimed}
    dead = GatedInspector()
    dying = GraderLoop(queue, old, lambda: dead, SETTINGS, clock=clock)
    assert await dying.run_once() == 1
    await started(dead, 1)
    # a new process on the same database
    clock.advance(SETTINGS.lease_s)
    new = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry, grading=queue)
    assert await new.reopen() == 2
    await new.sweep_due()  # the rows are rewritten from the checkpoints: the job that never reached the queue is put
    assert {r.session_id for r in queue.rows()} == {claimed, unqueued}
    inspector = GatedInspector(gated=False)
    loop = GraderLoop(queue, new, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 2
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert sorted(inspector.calls) == sorted([claimed, unqueued])
    assert [await state_of(new, sid) for sid in (claimed, unqueued)] == ["completed", "completed"]
    dead.release.set()
    await asyncio.wait_for(dying.settle(), WAIT_S)  # the old grader's late result is refused (stale job)
    assert await state_of(new, claimed) == "completed"


async def test_regrade_that_missed_the_queue_keeps_the_session_row(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector(gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    await loop.run_once()
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "completed" and sid not in {r.session_id for r in store.registry.open_rows()}
    good, store.grading = store.grading, _FailingQueue()
    await store.send(sid, {"type": "hr_decision", "choice": "rescore", "actor": "hr:u1"}, caller="backend")
    # completed, but its regrade is only in the checkpoint: the row stays so a sweep (or a restart) queues it
    assert sid in {r.session_id for r in store.registry.open_rows()}
    store.grading = good
    await store.sweep_due()
    assert sid not in {r.session_id for r in store.registry.open_rows()}
    assert sorted(r.priority for r in good.rows()) == [0, 1]


async def test_summary_line_has_counts_and_timings_only(tmp_path, caplog):
    clock = FakeClock(V2_T0)
    store, ids = await oa_store(tmp_path, 2, clock)
    inspector = GatedInspector(failures=[RuntimeError("Nguyen Van A said something")], gated=False)
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock, summary_s=60)
    with caplog.at_level(logging.INFO, logger="app.orchestrator.grading"):
        await loop.run_once()
        await asyncio.wait_for(loop.settle(), WAIT_S)
        assert await loop.log_summary_if_due() is False  # not a minute yet
        clock.advance(60)
        assert await loop.log_summary_if_due() is True
    (line,) = [r.getMessage() for r in caplog.records if " queued, " in r.getMessage()]
    assert "1 queued" in line and "0 running" in line and "inspector_error=1" in line and "p95" in line
    assert all(sid not in line for sid in ids) and "Nguyen" not in line
    assert all("Nguyen" not in r.getMessage() for r in caplog.records)


async def test_run_grades_what_the_store_queues(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS, clock=clock, poll_s=WAIT_S)
    task = asyncio.create_task(loop.run())
    try:
        async def completed() -> None:
            while await state_of(store, sid) != "completed":
                await asyncio.sleep(0)  # yields to the loop; the wake event drives it

        await asyncio.wait_for(completed(), WAIT_S)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await loop.close()
    ctx = await ctx_of(store, sid)
    assert ctx.evaluation.source == "mock-inspector" and ctx.evaluated_version == 1


async def test_close_hands_running_jobs_back_at_once(tmp_path):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    inspector = GatedInspector()
    loop = GraderLoop(store.grading, store, lambda: inspector, SETTINGS, clock=clock)
    assert await loop.run_once() == 1
    await started(inspector, 1)
    await asyncio.wait_for(loop.close(), WAIT_S)
    inspector.release.set()
    (again,) = store.grading.claim(5, clock())  # no wait for the lease: the next process takes it now
    assert again.session_id == sid and again.attempts == 0


async def agent_failed(store: SessionStore, sid: str, clock: FakeClock) -> None:
    """Fail the ``evaluating`` session the v1 way (``agent_failed``), which leaves its grading job in ctx (Task 5)."""
    await store.send(sid, {"type": "agent_failed", "agent": "inspector", "error": "x"}, caller="backend")
    assert await state_of(store, sid) == "failed"


def test_app_runs_the_grader_and_closes_it_at_shutdown(tmp_path):
    from fastapi.testclient import TestClient

    from app.orchestrator.api.auth import ServiceKeys
    from app.orchestrator.serve import build_app

    store = SessionStore(mock_ports, MemorySaver(), report_dir=tmp_path)
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS)
    with TestClient(build_app(store, keys=ServiceKeys(backend="b", worker="w"), sweep=False, grader=loop)) as client:
        assert client.get("/health").status_code == 200
    assert store.grading_wake is not None and loop._closed  # it ran in the app's loop and was stopped with it


class _FlakyQueue(MemoryGradingQueue):
    """The first claim fails, and every ``counts`` (the summary's query)."""

    claims = 0

    def claim(self, n, now):
        self.claims += 1
        if self.claims == 1:
            raise ConnectionError("db down")
        return super().claim(n, now)

    def counts(self):
        raise ConnectionError("db down")


class _FailingQueue(MemoryGradingQueue):
    def enqueue(self, job, evidence, priority):
        raise ConnectionError("db down")


class _LosingQueue:
    """``queue``, but the enqueue of the sessions in ``lost`` fails."""

    def __init__(self, queue: MemoryGradingQueue, lost: set[str]) -> None:
        self._queue, self._lost = queue, lost

    def enqueue(self, job, evidence, priority):
        if evidence.session_id in self._lost:
            raise ConnectionError("db down")
        return self._queue.enqueue(job, evidence, priority)

    def __getattr__(self, name):
        return getattr(self._queue, name)


class _InspectorWithoutSessions:
    """An Inspector that cannot grade v2 sessions (no ``evaluate_session``): the ``InspectorNotReady`` path."""


async def test_an_inspector_without_evaluate_session_fails_the_job_clearly(tmp_path, caplog):
    clock = FakeClock(V2_T0)
    store, (sid,) = await oa_store(tmp_path, 1, clock)
    loop = GraderLoop(store.grading, store, _InspectorWithoutSessions, SETTINGS, clock=clock)
    with caplog.at_level(logging.INFO, logger="app.orchestrator.grading"):
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        clock.advance(10_000)
        assert await loop.run_once() == 0  # once per job, no retries
    view = await store.get(sid)
    assert view.state == "failed"
    lines = [r.getMessage() for r in caplog.records if "inspector_not_ready" in r.getMessage()]
    assert len(lines) == 1 and sid in lines[0]
    hooks = [r.body for r in store.webhook_outbox._rows.values() if r.type == "session.state_changed"]
    assert hooks[-1]["data"]["to"] == "failed"
    (row,) = store.grading.rows()
    assert (row.status, row.last_error_code) == ("failed", "inspector_not_ready")
