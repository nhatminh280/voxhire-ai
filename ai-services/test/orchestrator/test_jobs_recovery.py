"""v2: an AI-turn job nobody runs (the server restarted, or the job was cancelled at shutdown) is issued again once;
lost twice, it is an agent failure as in v1. A job that is still running is never taken for lost.

A "restart" is a second ``SessionStore`` over the same ``MemorySaver`` and ``MemoryRegistry``; the first store's job
stays blocked in its port (a ``threading.Event``), as an LLM call that never comes back would. No real sleeps: the
clock is the test's.
"""

import asyncio

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import JobLost, SlowJob
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.api.errors import BadRequest
from app.orchestrator.config import JobSettings, job_settings
from app.orchestrator.fsm import transition
from app.orchestrator.store.registry import MemoryRegistry
from app.orchestrator.store.sessions import SessionStore, sweep_due_at
from test.orchestrator.factories import RULES, V2_T0, FakeClock, S, make_spec
from test.orchestrator.test_job_runner import BOUND, JOINED, PRECHECK, SID, SPEC, GatedInterview, _ctx
from test.orchestrator.test_jobs_v2 import ANSWER, FakeInterview, _in_qa, _with_job

TIMEOUT_S = 10.0  # ORCH_AGENT_JOB_TIMEOUT_S in these tests: under the 15 s of a silent worker, so no worker_lost
SETTINGS = JobSettings(llm_workers=4, agent_job_timeout_s=TIMEOUT_S)


class Shared:
    """What survives a restart: the checkpoints and the registry; ``boot`` makes a store as a new process would."""

    def __init__(self, clock, tmp_path) -> None:
        self.clock, self.tmp_path = clock, tmp_path
        self.saver, self.registry = MemorySaver(), MemoryRegistry()
        self.gates: list[GatedInterview] = []

    def boot(self, gated: bool = True) -> tuple[SessionStore, GatedInterview | None]:
        gate = GatedInterview() if gated else None
        if gate is not None:
            self.gates.append(gate)

        def ports():
            p = mock_ports()
            if gate is not None:
                p.interview = gate
            return p

        store = SessionStore(ports, self.saver, self.clock, report_dir=self.tmp_path, registry=self.registry,
                             jobs=SETTINGS)
        return store, gate


@pytest.fixture
def clock():
    return FakeClock(V2_T0)


@pytest.fixture
def shared(clock, tmp_path):
    s = Shared(clock, tmp_path)
    yield s
    for gate in s.gates:
        gate.release.set()  # never leave a pool thread blocked


async def _opening_job_in_flight(shared) -> tuple[SessionStore, GatedInterview, SlowJob]:
    """Q&A opened: the opening question's job is out, blocked in the port (the "LLM call that never returns")."""
    store, gate = shared.boot()
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    await store.send(SID, PRECHECK, caller="backend")
    await gate.wait_entered()
    (job,) = (await _ctx(store)).pending_jobs
    assert job.attempt == 1 and job.job_id == f"{SID}:j1" and store.jobs.is_running(SID, job.job_id)
    return store, gate, job


async def _restart(shared, gated: bool = True) -> tuple[SessionStore, GatedInterview | None]:
    """The old process is gone (its jobs cancelled; a call already in the LLM is out of reach), a new one starts."""
    store, gate = shared.boot(gated)
    assert await store.reopen() == 1
    return store, gate


async def test_lost_agent_job_is_reissued_once(shared, clock):
    old, _, job = await _opening_job_in_flight(shared)
    await old.jobs.close()  # shutdown: the job stays pending in the checkpoint
    store, gate = await _restart(shared)
    clock.advance(TIMEOUT_S - 1)
    await store.sweep_due()
    assert (await _ctx(store)).pending_jobs == [job]  # not yet past its timeout: left alone
    assert not store.jobs.is_running(SID, job.job_id)
    clock.advance(1)
    await store.sweep_due()
    await gate.wait_entered()  # the new job went to the port
    (again,) = (await _ctx(store)).pending_jobs
    assert again == SlowJob(job_id=f"{SID}:j2", kind="agent_turn", trigger=job.trigger, evidence_version=None,
                            issued_at=clock(), attempt=2)
    assert store.jobs.is_running(SID, again.job_id) and gate.calls == [job.trigger]
    await store.sweep_due()  # the new job has its own timeout: nothing more happens now
    assert (await _ctx(store)).pending_jobs == [again]
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    ctx = await _ctx(store)
    assert ctx.pending_jobs == [] and ctx.state == S.in_qa and ctx.job_seq == 2
    assert any("say" in a for a in store._outbox[SID])  # the line the lost job should have made
    assert ctx.transcript.turns[-1].role == "agent"


async def test_lost_twice_becomes_agent_failed(shared, clock):
    old, _, job = await _opening_job_in_flight(shared)
    await old.jobs.close()
    second, gate2 = await _restart(shared)
    clock.advance(TIMEOUT_S)
    await second.sweep_due()
    await gate2.wait_entered()
    (again,) = (await _ctx(second)).pending_jobs
    assert again.attempt == 2
    await second.jobs.close()  # lost once more
    third, _ = await _restart(shared, gated=False)
    clock.advance(TIMEOUT_S)
    await third.sweep_due()
    ctx = await _ctx(third)
    assert ctx.pending_jobs == [] and ctx.state == S.failed and ctx.end_reason.value == "agent_failed"
    assert ctx.job_seq == 2  # no third job was issued
    assert third.jobs.running(SID) == set()
    # the lost jobs' late results are refused as stale
    late = {"type": "agent_turn", "trigger": again.trigger, "text": "Cau hoi?", "job_id": again.job_id}
    assert (await third.send(SID, late, caller="job")).rejected == ["stale job"]


async def test_running_job_is_not_reissued_by_the_sweep(shared, clock):
    store, gate, job = await _opening_job_in_flight(shared)
    clock.advance(3 * TIMEOUT_S)  # far past the timeout, but the job is running in this process
    await store.sweep_due()
    assert (await _ctx(store)).pending_jobs == [job] and gate.calls == [job.trigger]
    assert store.jobs.is_running(SID, job.job_id)
    # the store refuses job_lost for it too, whoever asks
    view = await store.send(SID, {"type": "job_lost", "job_id": job.job_id}, caller="sweeper")
    assert view.rejected == ["job_lost: not due"] and (await _ctx(store)).pending_jobs == [job]
    gate.release.set()  # it comes back late: still applied
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    ctx = await _ctx(store)
    assert ctx.pending_jobs == [] and ctx.job_seq == 1 and ctx.transcript.turns[-1].role == "agent"


async def test_restart_reloads_pending_jobs(shared, clock):
    old, _, job = await _opening_job_in_flight(shared)
    due = job.issued_at + TIMEOUT_S
    (row,) = shared.registry.open_rows()
    assert row.session_id == SID and row.next_due_at == due  # the job's timeout is in the sweep list
    await old.jobs.close()
    # a row written before this version knew jobs has no due time: the first sweep after the restart rewrites it
    shared.registry.upsert_open(SID, "in_qa", None, "screening")
    store, gate = await _restart(shared)
    assert shared.registry.due(due) == []
    await store.sweep_due()  # not due yet, but the row is back in the list
    assert shared.registry.open_rows()[0].next_due_at == due and shared.registry.due(due) == [SID]
    assert (await _ctx(store)).pending_jobs == [job]
    clock.advance(TIMEOUT_S)
    await store.sweep_due()
    await gate.wait_entered()
    assert [j.job_id for j in (await _ctx(store)).pending_jobs] == [f"{SID}:j2"]
    assert shared.registry.open_rows()[0].next_due_at == clock() + TIMEOUT_S  # the new job's timeout


def test_sweep_due_at_includes_the_job_timeout():
    c, job = _with_job(_in_qa(), FakeInterview())
    assert sweep_due_at(c, RULES) is None  # a tick is not due: AI Q&A is the worker's
    assert sweep_due_at(c, RULES, 60.0) == job.issued_at + 60.0 == ANSWER + 60.0
    c.pending_jobs.clear()
    assert sweep_due_at(c, RULES, 60.0) is None


async def _silent_candidate_in_qa(shared, clock) -> tuple[SessionStore, GatedInterview]:
    """Q&A with the first question delivered and no job pending; the gate is shut for the next job."""
    store, gate, _ = await _opening_job_in_flight(shared)
    gate.release.set()
    await asyncio.wait_for(store.jobs.settle(SID), BOUND)
    await store.send(SID, {"type": "tick"}, caller="worker")
    gate.release.clear()
    return store, gate


async def test_sweeper_never_ticks_an_ai_part(shared, clock):
    """``tick_due_at`` is ``None`` inside an AI part: a due row there (stale, or for a job that is gone) is rewritten,
    not ticked, though the silence nudge is due. The nudge is the worker's."""
    store, gate = await _silent_candidate_in_qa(shared, clock)
    shared.registry.upsert_open(SID, "in_qa", clock(), "screening")  # a stale row, due
    clock.advance(RULES.qa_silence_s + 1)  # the nudge is due
    assert (await _ctx(store)).pending_jobs == []
    assert (await store.sweep_due()).ticked == 0  # (the silent worker is noticed, as ever)
    assert (await _ctx(store)).pending_jobs == []
    await store.sweep_due()  # the rewrite of the stale row
    assert shared.registry.due(clock()) == []
    ticked = await store.send(SID, {"type": "tick"}, caller="backend")  # any other caller's tick does start it
    assert not ticked.idle
    (nudge,) = (await _ctx(store)).pending_jobs
    assert nudge.trigger == "qa_silence"


async def test_job_landing_between_the_job_check_and_the_tick_is_no_tick(shared, clock, monkeypatch):
    """A job runs past its timeout, so its row is due. The sweep sees it running and leaves it; its result lands
    before the sweeper's tick, which then finds no pending job but a nudge due: still nothing is applied."""
    store, gate = await _silent_candidate_in_qa(shared, clock)
    await store.send(SID, {"type": "candidate_spoke", "text": "em dung index"}, caller="backend")
    await gate.wait_entered()
    (job,) = (await _ctx(store)).pending_jobs
    clock.advance(TIMEOUT_S)  # past the timeout; the job is running in this process
    real = store._sweep_lost_job

    async def check_then_land(session_id):
        ticks = await real(session_id)  # sees the job running: nothing lost
        assert (await _ctx(store)).pending_jobs == [job]
        gate.release.set()
        await asyncio.wait_for(store.jobs.settle(SID), BOUND)  # the result lands now
        clock.advance(RULES.qa_silence_s + 1)  # ... and the nudge it leaves behind is due when the tick comes
        return ticks  # the decision taken under the lock, before the result landed

    monkeypatch.setattr(store, "_sweep_lost_job", check_then_land)
    gate.calls.clear()
    await store.sweep_due()
    ctx = await _ctx(store)
    assert ctx.pending_jobs == [] and gate.calls == []  # no nudge job was asked for
    assert ctx.transcript.turns[-1].role == "agent"


def _lost(c, job, at):
    return transition(c, JobLost(ts=at, job_id=job.job_id), RULES)


def test_job_lost_first_time_issues_the_turn_again():
    c, job = _with_job(_in_qa(), FakeInterview())
    step = _lost(c, job, ANSWER + 90)
    assert step.rejected is None and step.effects == []
    (again,) = step.ctx.pending_jobs
    assert (again.job_id, again.attempt, again.trigger, again.issued_at) == (f"{c.interview_id}:j2", 2, job.trigger,
                                                                           ANSWER + 90)
    assert step.ctx.job_seq == 2 and step.ctx.state == c.state and step.ctx.deadline == c.deadline  # no clock moved


def test_job_lost_second_time_is_the_v1_agent_failure():
    c, job = _with_job(_in_qa(), FakeInterview())
    c = _lost(c, job, ANSWER + 90).ctx
    (again,) = c.pending_jobs
    step = _lost(c, again, ANSWER + 200)
    assert step.rejected is None and step.ctx.pending_jobs == []
    assert step.ctx.state == S.failed and step.ctx.failed_at == ANSWER + 200
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "agent_failed")]
    assert "job_lost" in step.effects[0].message


def test_job_lost_for_a_job_that_is_not_pending_is_stale():
    c, job = _with_job(_in_qa(), FakeInterview())
    gone = c.model_copy(update={"pending_jobs": []})
    step = _lost(gone, job, ANSWER + 90)
    assert step.rejected == "stale job" and step.ctx.pending_jobs == []
    other = _lost(c, job.model_copy(update={"job_id": "nope:j9"}), ANSWER + 90)
    assert other.rejected == "stale job" and other.ctx.pending_jobs == [job]


async def test_job_lost_is_not_an_outside_event(shared):
    store, _, job = await _opening_job_in_flight(shared)
    for caller in ("worker", "backend", "job", None):
        with pytest.raises(BadRequest):
            await store.send(SID, {"type": "job_lost", "job_id": job.job_id}, caller=caller)
    assert (await _ctx(store)).pending_jobs == [job]


def test_job_timeout_setting_reads_the_environment():
    assert job_settings({}).agent_job_timeout_s == 60.0
    assert job_settings({"ORCH_AGENT_JOB_TIMEOUT_S": " 12.5 "}).agent_job_timeout_s == 12.5
    for bad in ("0", "-3", "soon", "inf"):
        with pytest.raises(ValueError, match="ORCH_AGENT_JOB_TIMEOUT_S"):
            job_settings({"ORCH_AGENT_JOB_TIMEOUT_S": bad})
