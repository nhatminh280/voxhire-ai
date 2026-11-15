"""SessionStore v2: create without any port, idempotent by body hash, the v2 view."""

import asyncio

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import session_body_hash
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.errors import Conflict
from app.orchestrator.sessions import V1_VIEW_FIELDS, SessionStore, SessionView
from test.orchestrator.factories import RULES, V2_T0, FakeClock, make_request, make_spec
from test.orchestrator.test_sessions import _state

JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
SUBMIT = {"type": "part_submitted"}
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


async def test_create_v2_over_v1_session_conflict(store):
    await store.create(SID, make_request())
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


async def test_v1_view_has_no_v2_fields(store):
    view = await store.create("i1", make_request())
    assert (view.session_type, view.mode, view.hr_decision) == (None, None, None)
    assert V1_VIEW_FIELDS == {"interview_id", "state", "created", "actions", "rejected", "queued", "retracted",
                              "progress", "hr_questions"}
    assert V1_VIEW_FIELDS < set(SessionView.model_fields)


async def test_v2_silent_session_never_returns_say(store):
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    views = [await store.send(sid, e) for e in (JOINED, PRECHECK, SUBMIT, SUBMIT, SUBMIT, TICK)]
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
    ("no_show", ["cancel"]),
    ("precheck_failed", ["cancel"]),
    ("candidate_left", ["score_partial", "cancel"]),
])
async def test_hr_decision_options_follow_the_reason(store, clock, reason, options):
    view = await _to_awaiting_hr(store, clock, reason)
    assert view.state == "awaiting_hr"
    ctx = await _state(store, SID)
    assert view.hr_decision == {"reason": reason, "since": ctx.awaiting_hr_since, "options": options}
    assert ctx.hr_reason == reason and ctx.awaiting_hr_since is not None


async def test_hr_decision_is_none_once_canceled(store, clock):
    await _to_awaiting_hr(store, clock, "no_show")
    done = await store.send(SID, {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"})
    assert done.hr_decision is None
