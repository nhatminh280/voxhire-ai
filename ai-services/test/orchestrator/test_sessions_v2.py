"""SessionStore v2: create without any port, idempotent by body hash, the v2 view."""

import asyncio
import logging
import os
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import Variant, session_body_hash
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.api.errors import BadRequest, Conflict
from app.orchestrator.store.registry import MemoryRegistry, PostgresRegistry
from app.orchestrator.store.graph import Session
from app.orchestrator.store.runner import Runner
from app.orchestrator.store.sessions import SessionStore
from test.orchestrator.factories import RULES, V2_T0, FakeClock, make_request, make_spec
from test.orchestrator.test_sessions import _candidate_lines, _state

JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
QUIZ_SUBMIT = {"type": "part_submitted", "part": "quiz"}


def code_submit(index: int) -> dict:
    return {"type": "part_submitted", "part": "coding", "problem_index": index}


TICK = {"type": "tick"}
SPEC = make_spec()  # screening / ai, session_id "s-screening"
SID = SPEC.session_id


@pytest.fixture
def clock():
    return FakeClock(V2_T0)  # at the scheduled time: a join is not early (F9)


@pytest.fixture
def saver():
    return MemorySaver()


@pytest.fixture
def store(saver, clock, tmp_path):
    return SessionStore(mock_ports, saver, clock, report_dir=tmp_path)


def _explode(*_a, **_k):
    raise AssertionError("a v2 create must not call any port")


class _Boom:
    """Every method call raises."""

    def __getattr__(self, name):
        return _explode


def exploding_ports():
    ports = mock_ports()
    ports.planning = ports.assignment = ports.rooms = ports.inspector = ports.interview = _Boom()
    return ports


async def test_create_v2_returns_scheduled_without_any_port(saver, clock, tmp_path):
    store = SessionStore(exploding_ports, saver, clock, report_dir=tmp_path)
    view = await store.create_v2(SPEC)
    assert (view.state, view.created, view.actions) == ("scheduled", True, [])
    ctx = await _state(store, SID)
    assert ctx.plan is None and ctx.link is None and ctx.create_hash == session_body_hash(SPEC)


async def test_create_v2_keeps_scheduled_at_from_body(saver, tmp_path):
    clock = FakeClock(V2_T0 - 7200)  # server time differs from the body's time (F10)
    store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    await store.create_v2(SPEC)
    ctx = await _state(store, SID)
    assert clock() != V2_T0
    assert ctx.request.scheduled_at == V2_T0


async def test_create_v2_same_body_is_idempotent(store):
    first = await store.create_v2(SPEC)
    await store.send(SID, JOINED)
    second = await store.create_v2(SPEC)
    assert first.created and not second.created
    assert second.state == "precheck"  # not reset to "scheduled"


async def test_create_v2_different_body_conflict(store):
    await store.create_v2(SPEC)
    other = make_spec(duration_minutes=20)
    with pytest.raises(Conflict):
        await store.create_v2(other)
    assert (await store.get(SID)).state == "scheduled"


def _seed_v1(saver, sid):
    """An old v1 checkpoint (no session body): nothing creates one now, but the store must still read it."""
    Session.create(sid, make_request(), Variant.V3, mock_ports(), RULES, saver)


async def test_create_v2_over_v1_session_conflict(store, saver):
    _seed_v1(saver, SID)
    with pytest.raises(Conflict):
        await store.create_v2(SPEC)


async def test_concurrent_create_same_body(store, saver):
    a, b = await asyncio.gather(store.create_v2(SPEC), store.create_v2(SPEC))
    assert sorted([a.created, b.created]) == [False, True]
    assert len({c.config["configurable"]["thread_id"] for c in saver.list(None)}) == 1


async def test_view_v2_fields(store):
    view = await store.create_v2(SPEC)
    assert (view.session_type, view.mode) == ("screening", "ai")
    assert (view.duplicate, view.last_seq, view.hr_decision) == (False, 0, None)
    assert view.progress["phase"] is None
    assert [p["phase"] for p in view.progress["parts"]] == ["qa"]
    assert view.progress["deadline"] is None


async def test_view_of_oa_has_no_mode(store):
    view = await store.create_v2(make_spec("oa"))
    assert (view.session_type, view.mode) == ("oa", None)


async def test_v1_view_has_no_v2_fields(store, saver):
    _seed_v1(saver, "i1")
    view = await store.get("i1")
    assert (view.session_type, view.mode, view.hr_decision) == (None, None, None)


async def test_v2_silent_session_never_returns_say(store):
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    views = [await store.send(sid, e) for e in (JOINED, PRECHECK, QUIZ_SUBMIT, code_submit(0), code_submit(1), TICK)]
    assert [v.state for v in views] == ["precheck", "in_quiz", "in_coding", "in_coding", "evaluating", "evaluating"]
    kinds = {k for v in views for a in v.actions for k in a}
    assert kinds <= {"end"}  # no say / ui / switch_mode


async def test_vocabulary_v2_without_plan(store):
    await store.create_v2(SPEC)
    ctx = await _state(store, SID)
    assert ctx.plan is None
    vocab = await store.vocabulary(SID)
    assert vocab.phase == "qa"
    assert {"Python", "SQL", "Docker"} <= set(vocab.terms)


LEFT = {"type": "candidate_left"}


async def _to_awaiting_hr(store, clock, reason):
    """Walk the default screening/ai session to ``awaiting_hr`` for ``reason``; return the last view."""
    await store.create_v2(SPEC)
    if reason == "no_show":
        clock.advance(RULES.late_window_s + 1)
        return await store.send(SID, TICK)
    await store.send(SID, JOINED)
    if reason == "precheck_failed":
        clock.advance(RULES.precheck_limit_s + 1)  # the device check never passed
        return await store.send(SID, TICK)
    await store.send(SID, PRECHECK)
    await store.send(SID, LEFT)
    clock.advance(RULES.rejoin_window_s + 1)
    return await store.send(SID, TICK)


@pytest.mark.parametrize("reason,options", [
    ("no_show", ["reschedule", "cancel"]),
    ("precheck_failed", ["reschedule", "cancel"]),
    ("candidate_left", ["continue", "score_partial", "cancel"]),
])
async def test_hr_decision_options_follow_the_reason(store, clock, reason, options):
    view = await _to_awaiting_hr(store, clock, reason)
    assert view.state == "awaiting_hr"
    ctx = await _state(store, SID)
    assert view.hr_decision == {"reason": reason, "since": ctx.awaiting_hr_since, "options": options}
    assert ctx.hr_reason == reason and ctx.awaiting_hr_since is not None


async def test_hr_decision_at_failed(saver, clock, tmp_path):
    """M3: a v2 session that failed shows why and what HR can do; the interview port blows up on the first turn."""

    def failing_interview():
        ports = mock_ports()
        ports.interview = _Boom()
        return ports

    store = SessionStore(failing_interview, saver, clock, report_dir=tmp_path)
    await store.create_v2(SPEC)
    await store.send(SID, JOINED)
    await store.send(SID, PRECHECK)
    await store.jobs.settle(SID)  # the first turn is a job: its failure is applied as a later event
    view = await store.get(SID)
    assert view.state == "failed"
    assert view.hr_decision == {"reason": "agent_failed", "since": clock(), "options": ["rescore", "cancel"]}
    assert (await _state(store, SID)).failed_at == clock()
    again = await store.get(SID)
    assert again.hr_decision == view.hr_decision
    done = await store.send(SID, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"})
    assert done.state == "canceled" and done.hr_decision is None


async def test_hr_decision_is_none_once_canceled(store, clock):
    await _to_awaiting_hr(store, clock, "no_show")
    done = await store.send(SID, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"})
    assert done.hr_decision is None


# ----- event_id, caller, 422 by session type, no input in errors (Task 10) -----

SPOKE = {"type": "candidate_spoke", "text": "em tra loi", "event_id": "w-1"}


async def _in_qa(store):
    """Create the default screening/ai session and walk it to the first question; the worker got it."""
    await store.create_v2(SPEC)
    await store.send(SID, {**JOINED, "event_id": "j-1"}, caller="worker")
    await store.send(SID, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    await store.jobs.settle(SID)  # the opening question (a job) is in the mailbox
    view = await store.send(SID, TICK, caller="worker")
    assert view.state == "in_qa" and any("say" in a for a in view.actions)


async def test_event_id_resend_returns_same_reply(store):
    await _in_qa(store)
    first = await store.send(SID, SPOKE, caller="worker")
    assert first.actions and not first.duplicate
    again = await store.send(SID, SPOKE, caller="worker")
    assert again.duplicate and again.actions == first.actions
    assert (again.state, again.rejected, again.progress) == (first.state, first.rejected, first.progress)
    assert (await _candidate_lines(store, SID)).count("em tra loi") == 1  # applied once
    assert "w-1" in (await _state(store, SID)).applied_event_ids


async def test_event_id_resend_after_backend_event_keeps_queued_and_outbox(store):
    await store.create_v2(SPEC)
    await store.send(SID, {**JOINED, "event_id": "j-1"}, caller="worker")
    first = await store.send(SID, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    # the part's intro; the opening question is a job whose line reaches the outbox once it is done (a backend
    # call does not wait for it)
    assert first.actions == [] and first.queued == 1
    await store.jobs.settle(SID)
    assert len(store._outbox[SID]) == 2
    again = await store.send(SID, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    assert again.duplicate and again.queued == 1 and again.actions == []
    assert len(store._outbox[SID]) == 2  # the resend queued nothing more
    drained = await store.send(SID, TICK, caller="worker")
    assert len([a for a in drained.actions if "say" in a]) == 2


async def test_event_id_survives_restart_without_reply(saver, clock, tmp_path):
    """The checkpoint holds the id, the registry (a new MemoryRegistry) lost the reply: current view, no actions."""
    first_store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    await _in_qa(first_store)
    first = await first_store.send(SID, SPOKE, caller="worker")
    assert first.actions
    reborn = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)  # same checkpoints, empty registry
    again = await reborn.send(SID, SPOKE, caller="worker")
    assert again.duplicate and again.actions == [] and again.state == first.state
    assert (await _candidate_lines(reborn, SID)).count("em tra loi") == 1


class _FailingReplies(MemoryRegistry):
    def save_reply(self, session_id, event_id, reply):
        raise OSError("db down")


async def test_failed_reply_write_still_returns_view_then_resend_is_duplicate(saver, clock, tmp_path, caplog):
    store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=_FailingReplies())
    await _in_qa(store)
    with caplog.at_level(logging.WARNING):
        first = await store.send(SID, SPOKE, caller="worker")
    assert first.actions and not first.duplicate
    assert any("w-1" in r.getMessage() for r in caplog.records)
    assert "em tra loi" not in caplog.text  # ids only, never the candidate's words
    again = await store.send(SID, SPOKE, caller="worker")
    assert again.duplicate and again.actions == []
    assert (await _candidate_lines(store, SID)).count("em tra loi") == 1


def _fail_once_on(monkeypatch, event_id):
    """Make ``Runner.process`` raise the first time it sees ``event_id`` (the event is already in the checkpoint)."""
    real, hits = Runner.process, []

    def process(self, ctx, events):
        if any(e.event_id == event_id for e in events) and not hits:
            hits.append(1)
            raise OSError("boom")
        return real(self, ctx, events)

    monkeypatch.setattr(Runner, "process", process)
    return hits


@pytest.mark.parametrize("restart", [False, True])
async def test_resend_after_a_failed_step_is_applied_once(store, saver, clock, tmp_path, monkeypatch, restart):
    """A 500 (or a crash) between the ``wait`` and ``step`` checkpoints: the resend finishes the step once."""
    await _in_qa(store)
    hits = _fail_once_on(monkeypatch, "w-1")
    with pytest.raises(RuntimeError):
        await store.send(SID, SPOKE, caller="worker")
    assert hits and "em tra loi" not in await _candidate_lines(store, SID)  # the step did not run
    if restart:  # the process died: a new store reads the half-done step from the checkpoints
        store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    again = await store.send(SID, SPOKE, caller="worker")
    assert again.duplicate and again.actions == [] and again.state == "in_qa"
    assert (await _candidate_lines(store, SID)).count("em tra loi") == 1
    assert (await _state(store, SID)).applied_event_ids.count("w-1") == 1
    third = await store.send(SID, SPOKE, caller="worker")  # and the next resend is an ordinary duplicate
    assert third.duplicate and (await _candidate_lines(store, SID)).count("em tra loi") == 1


async def test_resend_whose_step_fails_again_is_a_server_error_not_applied_twice(store, monkeypatch):
    await _in_qa(store)
    real = Runner.process

    def process(self, ctx, events):
        if any(e.event_id == "w-1" for e in events):
            raise OSError("boom")
        return real(self, ctx, events)

    monkeypatch.setattr(Runner, "process", process)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await store.send(SID, SPOKE, caller="worker")
    monkeypatch.setattr(Runner, "process", real)
    again = await store.send(SID, SPOKE, caller="worker")
    assert again.duplicate and (await _candidate_lines(store, SID)).count("em tra loi") == 1


async def test_rejected_event_id_is_deduped(store):
    await store.create_v2(SPEC)
    body = {**PRECHECK, "event_id": "b-1"}  # at ``scheduled`` nobody can pass the device check yet
    first = await store.send(SID, body, caller="backend")
    assert first.rejected and first.state == "scheduled"
    assert "b-1" in (await _state(store, SID)).applied_event_ids  # a rejected event is recorded too
    again = await store.send(SID, body, caller="backend")
    assert again.duplicate and again.rejected == first.rejected and again.state == "scheduled"


async def test_held_line_event_id_is_deduped(store):
    await store.create_v2(SPEC)
    await store.send(SID, {**JOINED, "event_id": "j-1"}, caller="worker")
    await store.send(SID, {**PRECHECK, "event_id": "p-1"}, caller="backend")  # the first question waits in the outbox
    held = await store.send(SID, {"type": "candidate_spoke", "text": "dong mot", "event_id": "w-h"}, caller="worker")
    assert [a["say"] for a in held.actions if "say" in a] and store._held[SID] == ["dong mot"]
    again = await store.send(SID, {"type": "candidate_spoke", "text": "dong mot", "event_id": "w-h"}, caller="worker")
    assert again.duplicate and again.actions == held.actions
    assert store._held[SID] == ["dong mot"]  # not held twice
    await store.send(SID, {"type": "candidate_spoke", "text": "dong hai", "event_id": "w-2"}, caller="worker")
    assert (await _candidate_lines(store, SID)) == ["dong mot dong hai"]


async def test_reused_event_id_with_other_body_returns_old_reply(store):
    """Same id, other body: the old reply wins, the new text is never applied (spec: a resend is not a new event).

    F27: the body is validated before the lookup, so a reused id whose new body is invalid gets 422, not the old reply.
    """
    await _in_qa(store)
    first = await store.send(SID, SPOKE, caller="worker")
    other = await store.send(SID, {**SPOKE, "text": "noi dung khac"}, caller="worker")
    assert other.duplicate and other.actions == first.actions
    lines = await _candidate_lines(store, SID)
    assert "em tra loi" in lines and "noi dung khac" not in lines
    with pytest.raises(BadRequest):
        await store.send(SID, {**SPOKE, "text": 5}, caller="worker")


@pytest.mark.parametrize("session_type,event", [
    ("screening", {"type": "quiz_answered", "index": 0, "choice": "A", "event_id": "b-1"}),
    ("oa", {"type": "hr_question_added", "id": "q9", "text": "hoi them", "phase": "qa", "event_id": "b-1"}),
    ("oa", {"type": "transcript_revised", "ref": "a1", "text": "x", "event_id": "b-1"}),
])
async def test_event_not_for_session_type_is_bad_request(store, session_type, event):
    spec = make_spec(session_type)
    await store.create_v2(spec)
    before = await _state(store, spec.session_id)
    with pytest.raises(BadRequest) as e:
        await store.send(spec.session_id, event, caller="backend")
    assert e.value.errors == [{"loc": ["type"], "type": "not_for_session_type"}]
    after = await _state(store, spec.session_id)
    assert "b-1" not in after.applied_event_ids and after == before  # nothing applied
    assert store.registry.get_reply(spec.session_id, "b-1") is None


async def test_event_for_the_right_session_type_is_applied(store):
    spec = make_spec("oa")
    await store.create_v2(spec)
    await store.send(spec.session_id, {**JOINED, "event_id": "j-1"}, caller="worker")
    view = await store.send(spec.session_id, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    assert view.state == "in_quiz"
    ok = await store.send(spec.session_id, {"type": "quiz_answered", "index": 0, "choice": "A", "event_id": "q-1"},
                          caller="backend")
    assert ok.state == "in_quiz" and not ok.rejected


async def test_caller_overrides_type_inference(store, clock):
    await _in_qa(store)
    clock.advance(30 * 60)  # past the Q&A deadline: a tick now has actions
    queued = await store.send(SID, TICK, caller="backend")  # a tick is a worker event by type, here it is the sweeper's
    assert queued.actions == [] and queued.queued >= 1
    waiting = len(store._outbox[SID])
    assert waiting == queued.queued
    # the other way: a backend event by type, delivered by a worker call, takes the outbox
    q = {"type": "hr_question_added", "id": "q9", "text": "hoi them ve docker", "phase": "qa", "event_id": "h-1"}
    got = await store.send(SID, q, caller="worker")
    assert got.queued == 0 and len(got.actions) >= waiting
    assert SID not in store._outbox


async def test_sweeper_caller_queues_for_the_worker(store, clock):
    await _in_qa(store)
    clock.advance(30 * 60)
    swept = await store.send(SID, TICK, caller="sweeper")
    assert swept.actions == [] and swept.queued >= 1
    got = await store.send(SID, {**TICK, "event_id": "t-1"}, caller="worker")
    assert len(got.actions) >= swept.queued


async def test_consent_refusal_keeps_the_session_in_precheck_through_a_rejoin(store):
    """The candidate's answer stands: no recording consent, no session. Also after a leave and a rejoin."""
    await store.create_v2(SPEC)
    await store.send(SID, JOINED, caller="worker")
    refused = await store.send(SID, {**PRECHECK, "consent": False}, caller="backend")
    assert refused.state == "precheck" and (await _state(store, SID)).consent_at is None
    failed = await store.send(SID, {**PRECHECK, "passed": False}, caller="backend")
    assert failed.state == "precheck"
    await store.send(SID, {"type": "candidate_left"}, caller="worker")
    view = await store.send(SID, {"type": "candidate_rejoined"}, caller="worker")
    assert view.state == "precheck" and (await _state(store, SID)).consent_at is None


async def test_caller_none_keeps_the_rule_by_event_type(store):
    await store.create_v2(SPEC)
    await store.send(SID, JOINED)
    view = await store.send(SID, PRECHECK)  # a backend event by type: its actions are queued for the worker
    assert view.actions == [] and view.queued >= 1
    got = await store.send(SID, TICK)  # any other event by type: the worker takes the outbox
    assert got.queued == 0 and len(got.actions) >= view.queued


async def test_bad_event_errors_have_no_input(store):
    await store.create_v2(SPEC)
    for body in ({"type": "candidate_spoke", "text": 5, "merge": "BÍ MẬT"},
                 {"type": "candidate_spoke", "text": {"x": "BÍ MẬT"}},
                 {"type": "candidate_spoke", "text": "ok", "event_id": "BÍ MẬT"}):
        with pytest.raises(BadRequest) as e:
            await store.send(SID, body)
        assert "BÍ MẬT" not in repr(e.value.errors) and "BÍ MẬT" not in str(e.value)
        assert e.value.errors and all(set(x) == {"loc", "type"} for x in e.value.errors)


async def test_internal_event_is_bad_request_and_still_a_value_error(store):
    await store.create_v2(SPEC)
    with pytest.raises(BadRequest) as e:
        await store.send(SID, {"type": "agent_turn", "trigger": "qa_start"})
    assert isinstance(e.value, ValueError) and e.value.errors == [{"loc": ["type"], "type": "value_error"}]


@pytest.mark.parametrize("bad", ["nope", None, {"type": None}, {"type": ["candidate_spoke"]}, {"type": 5},
                                 {"type": "candidate_spoke"}])
async def test_malformed_event_is_bad_request_never_a_crash(store, bad):
    await store.create_v2(SPEC)
    with pytest.raises(BadRequest) as e:
        await store.send(SID, bad, caller="worker")
    assert e.value.errors and all(set(x) == {"loc", "type"} for x in e.value.errors)


async def test_unknown_session_is_key_error_before_any_reply_lookup(store):
    with pytest.raises(KeyError):
        await store.send("nope", {**TICK, "event_id": "t-1"}, caller="worker")


@pytest.fixture
def postgres_registry():
    dsn = os.environ.get("ORCHESTRATOR_TEST_DSN")
    if not dsn:
        pytest.skip("ORCHESTRATOR_TEST_DSN not set")
    from app.orchestrator.serve import postgres_checkpointer
    _, pool = postgres_checkpointer(dsn)
    registry = PostgresRegistry(pool)
    registry.setup()
    prefix = f"pg-{uuid.uuid4().hex}-"
    try:
        yield registry, prefix
    finally:
        try:
            with pool.connection() as conn:
                conn.execute("DELETE FROM orchestrator.event_replies WHERE session_id LIKE %s", (prefix + "%",))
        finally:
            pool.close()


@pytest.mark.postgres
async def test_resend_with_postgres_registry_returns_the_same_reply(postgres_registry, saver, clock, tmp_path):
    registry, prefix = postgres_registry
    spec = make_spec(session_id=f"{prefix}s")
    store = SessionStore(mock_ports, saver, clock, report_dir=tmp_path, registry=registry)
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, {**JOINED, "event_id": "j-1"}, caller="worker")
    await store.send(sid, {**PRECHECK, "event_id": "p-1"}, caller="backend")
    await store.send(sid, TICK, caller="worker")
    first = await store.send(sid, SPOKE, caller="worker")
    again = await store.send(sid, SPOKE, caller="worker")
    assert first.actions and again.duplicate and again.actions == first.actions
    assert again.progress == first.progress


async def test_view_last_seq_is_the_newest_webhook_seq(store):
    view = await store.create_v2(SPEC)
    assert view.last_seq == 0
    view = await store.send(SID, JOINED)
    assert view.last_seq > 0
    assert (await store.get(SID)).last_seq == view.last_seq
    again = await store.send(SID, PRECHECK)
    assert again.last_seq >= view.last_seq


async def test_transcript_revised_through_the_store_keeps_the_live_text(store):
    await _in_qa(store)
    spoke = {"type": "candidate_spoke", "text": "em dùng ai pi", "event_id": "w-1",
             "parts": [{"ref": "a1", "text": "em dùng"}, {"ref": "a2", "text": "ai pi"}]}
    await store.send(SID, spoke, caller="worker")
    view = await store.send(SID, {"type": "transcript_revised", "ref": "a2", "text": "API", "event_id": "w-2"},
                            caller="worker")
    assert view.rejected == []
    ctx = await _state(store, SID)
    turn = next(t for t in reversed(ctx.transcript.turns) if t.role == "candidate")
    assert turn.content == "em dùng ai pi" and ctx.report_texts == {"a2": "API"}
    assert [(p.ref, p.text) for p in turn.parts] == [("a1", "em dùng"), ("a2", "ai pi")]
    assert "parts" not in view.model_dump() and "report_texts" not in view.model_dump()
    assert "parts" not in str(await store.asr_log(SID))  # the dev route shows ``text`` only
