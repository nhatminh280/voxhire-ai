"""v2 CV analysis in the store: ``create_v2`` starts it in the background and the result comes back through the
``cv_plan_ready`` store event. The analyzer is a plain function, gated by a ``threading.Event`` where a test needs
to decide when it returns; the tests wait for the background task by awaiting ``_cv_tasks``."""

import asyncio
import logging
import threading

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import PlanContract
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.api.errors import BadRequest
from app.orchestrator.config import JobSettings
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import V2_T0, FakeClock, make_plan, make_spec

BOUND = 5.0  # safety net for an await that must finish (seconds)
JOINED = {"type": "candidate_joined", "event_id": "j-1"}


def cv_plan() -> PlanContract:
    return make_plan().model_copy(update={"source": "planning-cv"})


class FakeAnalyzer:
    """Counts its calls; ``outcome`` is the plan to return, ``None``, or an exception to raise; ``gate`` (when
    given) holds the call until the test sets it."""

    def __init__(self, outcome=None, gate: threading.Event | None = None) -> None:
        self.outcome = cv_plan() if outcome is None else outcome
        self.gate = gate
        self.calls: list[tuple[str, str]] = []
        self.threads: list[str] = []
        self.entered = threading.Event()

    def __call__(self, interview_id, request):
        self.calls.append((interview_id, request.cv))
        self.threads.append(threading.current_thread().name)
        self.entered.set()
        if self.gate is not None and not self.gate.wait(BOUND):
            raise TimeoutError("gate never opened")
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return None if self.outcome == "none" else self.outcome


def make_store(analyzer, tmp_path) -> SessionStore:
    return SessionStore(mock_ports, MemorySaver(), FakeClock(V2_T0), report_dir=tmp_path,
                        jobs=JobSettings(llm_workers=2), cv_analyzer=analyzer)


async def finished(store: SessionStore) -> None:
    """Wait until every background CV analysis has ended."""
    tasks = set(store._cv_tasks)
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), BOUND)


async def plan_of(store: SessionStore, sid: str):
    return (await store._ctx(await store._open(sid))).plan


async def test_analysis_runs_once_and_attaches_the_plan(tmp_path):
    analyzer = FakeAnalyzer()
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    await store.create_v2(spec)
    await finished(store)
    assert [c[0] for c in analyzer.calls] == [spec.session_id]
    plan = await plan_of(store, spec.session_id)
    assert plan is not None and plan.source == "planning-cv"
    assert not store._cv_tasks  # the task left the set when it was done
    assert all(name.startswith("orch-cv") for name in analyzer.threads)  # its own pool, not the default executor


async def test_create_returns_before_the_analysis_ends(tmp_path):
    gate = threading.Event()
    analyzer = FakeAnalyzer(gate=gate)
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    try:
        view = await asyncio.wait_for(store.create_v2(spec), BOUND)  # not blocked by the gated analyzer
        assert view.created and view.state == "scheduled"
        assert await asyncio.to_thread(analyzer.entered.wait, BOUND)
        assert await plan_of(store, spec.session_id) is None
        assert len(store._cv_tasks) == 1
    finally:
        gate.set()
    await finished(store)
    assert (await plan_of(store, spec.session_id)).source == "planning-cv"


async def test_same_body_twice_analyzes_once(tmp_path):
    analyzer = FakeAnalyzer()
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    first = await store.create_v2(spec)
    await finished(store)
    second = await store.create_v2(spec)
    await finished(store)
    assert first.created and not second.created
    assert len(analyzer.calls) == 1


@pytest.mark.parametrize("session_type, mode, cv", [
    ("oa", None, "3 nam Python"),
    ("human", "quan_sat", "3 nam Python"),
    ("screening", "quan_sat", "3 nam Python"),
    ("screening", "ai", ""),
    ("screening", "ai", "   \n"),
])
async def test_no_analysis_for_oa_quan_sat_or_empty_cv(tmp_path, session_type, mode, cv):
    analyzer = FakeAnalyzer()
    store = make_store(analyzer, tmp_path)
    spec = make_spec(session_type, mode)
    spec = spec.model_copy(update={"candidate": spec.candidate.model_copy(update={"cv_text": cv})})
    await store.create_v2(spec)
    assert not store._cv_tasks
    assert analyzer.calls == []
    assert await plan_of(store, spec.session_id) is None


async def test_no_analyzer_no_task(tmp_path):
    store = make_store(None, tmp_path)
    await store.create_v2(make_spec())
    assert not store._cv_tasks


@pytest.mark.parametrize("outcome", ["none", RuntimeError("boom")])
async def test_analyzer_none_or_error_leaves_the_session_as_before(tmp_path, outcome, caplog):
    analyzer = FakeAnalyzer(outcome)
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    with caplog.at_level(logging.INFO):
        await store.create_v2(spec)
        await finished(store)
    assert len(analyzer.calls) == 1
    assert await plan_of(store, spec.session_id) is None
    assert "boom" not in caplog.text  # the log keeps the error type, never its text
    want = "no_plan" if outcome == "none" else "failed:RuntimeError"
    records = [r for r in caplog.records if "cv analysis" in r.getMessage()]
    assert len(records) == 1 and want in records[0].getMessage()
    assert records[0].levelno == (logging.INFO if outcome == "none" else logging.WARNING)
    view = await store.send(spec.session_id, JOINED, caller="backend")
    assert view.rejected == []


async def test_session_deleted_before_the_analysis_ends_is_quiet(tmp_path, caplog):
    gate = threading.Event()
    analyzer = FakeAnalyzer(gate=gate)
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    sid = spec.session_id
    try:
        await store.create_v2(spec)
        assert await asyncio.to_thread(analyzer.entered.wait, BOUND)
        await store.send(sid, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"}, caller="backend")
        await store.delete(sid)
    finally:
        gate.set()
    with caplog.at_level(logging.INFO):
        await finished(store)  # gather raises if the task leaked an exception
    assert "cv analysis: stale" in caplog.text  # the plan came after the delete: dropped, never sent
    assert [r.levelno for r in caplog.records if "cv analysis" in r.getMessage()] == [logging.WARNING]
    with pytest.raises(KeyError):
        await store.get(sid)


async def test_cv_plan_ready_from_backend_is_refused(tmp_path):
    store = make_store(None, tmp_path)
    spec = make_spec()
    await store.create_v2(spec)
    event = {"type": "cv_plan_ready", "plan": cv_plan().model_dump(mode="json"), "body_hash": "h"}
    for caller in ("backend", "worker"):
        with pytest.raises(BadRequest):
            await store.send(spec.session_id, event, caller=caller)
    assert await plan_of(store, spec.session_id) is None


async def test_session_recreated_during_the_analysis_does_not_get_the_old_plan(tmp_path, caplog):
    gate = threading.Event()
    analyzer = FakeAnalyzer(gate=gate)
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    sid = spec.session_id
    try:
        await store.create_v2(spec)
        assert await asyncio.to_thread(analyzer.entered.wait, BOUND)
        await store.send(sid, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"}, caller="backend")
        await store.delete(sid)
        await store.create_v2(spec)  # the same id again: a new session with its own analysis
        assert len(store._cv_tasks) == 2
    finally:
        gate.set()
    with caplog.at_level(logging.INFO):
        await finished(store)
    messages = [r.getMessage() for r in caplog.records if "cv analysis" in r.getMessage()]
    assert sum("stale" in m for m in messages) == 1 and sum("attached" in m for m in messages) == 1
    assert (await plan_of(store, sid)).source == "planning-cv"  # the plan of the new session's own analysis
    assert len(analyzer.calls) == 2


async def test_close_cv_cancels_pending_analyses(tmp_path, caplog):
    gate = threading.Event()
    analyzer = FakeAnalyzer(gate=gate)
    store = make_store(analyzer, tmp_path)
    spec = make_spec()
    try:
        await store.create_v2(spec)
        assert await asyncio.to_thread(analyzer.entered.wait, BOUND)
        with caplog.at_level(logging.INFO):
            await asyncio.wait_for(store.close_cv(), BOUND)
        assert not store._cv_tasks
        assert any("cancelled" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)
        assert await plan_of(store, spec.session_id) is None
        with pytest.raises(RuntimeError):  # the pool is shut down: nothing more can be queued
            store._cv_pool.submit(lambda: None)
    finally:
        gate.set()


async def test_plan_is_sent_with_the_body_hash_of_the_session(tmp_path):
    store = make_store(FakeAnalyzer(), tmp_path)
    spec = make_spec()
    await store.create_v2(spec)
    await finished(store)
    ctx = await store._ctx(await store._open(spec.session_id))
    assert ctx.plan is not None and ctx.create_hash  # the hash the task sent is the one the FSM compared
