"""SessionStore: per-session lock, server clock, attach after restart, idle ticks skipped, the outbox, held lines.

Every session here is a v2 ``screening`` / ``ai`` session made with ``create_v2`` (the only way to make one)."""

import asyncio
import threading
import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    AgentReply,
    AgentTurn,
    GuardResult,
    QuestionDraft,
    QuestionSource,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import REJOIN
from app.orchestrator.store.sessions import SessionStore, SessionView, next_due
from test.orchestrator.factories import T0, V2_T0, FakeClock, apply, at_state, make_spec

BOUND = 5.0  # safety net for an await that must finish (seconds)
JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
TICK = {"type": "tick"}
NUDGE = "Bạn còn đó không?"


def _spec(iid: str = "i1", **over):
    """A screening / ai body (25', two questions) whose session id is ``iid``."""
    return make_spec(session_id=iid, **over)


class TextOnSilence:
    """Mock interview that also says a line on a Q&A silence (the plain mock stays quiet)."""

    def __init__(self) -> None:
        self._inner = mock_ports().interview

    def next_turn(self, ctx, trigger):
        if trigger == "qa_silence":
            return AgentReply(text=NUDGE, log=QuestionDraft(
                source=QuestionSource.fixed, guard=GuardResult.not_applicable,
                final_source="fixed", move="nudge"))
        return self._inner.next_turn(ctx, trigger)


class SlowInterview:
    """Mock interview that takes 0.2 s per turn and counts turns running at the same time."""

    def __init__(self) -> None:
        self._inner = mock_ports().interview
        self._lock = threading.Lock()
        self.running = 0
        self.max_concurrent = 0

    def next_turn(self, ctx, trigger):
        with self._lock:
            self.running += 1
            self.max_concurrent = max(self.max_concurrent, self.running)
        try:
            time.sleep(0.2)
            return self._inner.next_turn(ctx, trigger)
        finally:
            with self._lock:
                self.running -= 1


def _factory(interview=None):
    def make():
        ports = mock_ports()
        if interview is not None:
            ports.interview = interview
        return ports
    return make


@pytest.fixture
def clock():
    return FakeClock(V2_T0)  # at the scheduled time: a join is not early


@pytest.fixture
def saver():
    return MemorySaver()


@pytest.fixture
def store(saver, clock, tmp_path):
    return SessionStore(mock_ports, saver, clock, report_dir=tmp_path)


@pytest.fixture
def store_silence(saver, clock, tmp_path):
    return SessionStore(_factory(TextOnSilence()), saver, clock, report_dir=tmp_path)


@pytest.fixture
def slow():
    return SlowInterview()


@pytest.fixture
def store_slow(slow, saver, clock, tmp_path):
    return SessionStore(_factory(slow), saver, clock, report_dir=tmp_path)


async def _opening_queued(store, iid="i1"):
    """Create the session, join (worker) and pass the device check (backend): the opening lines wait in the outbox,
    not yet handed to the worker (the state the held-line tests start from)."""
    await store.create_v2(_spec(iid))
    await store.send(iid, JOINED, caller="worker")
    await store.send(iid, PRECHECK, caller="backend")
    await asyncio.wait_for(store.jobs.settle(iid), BOUND)


async def _join(store, iid="i1"):
    """Create the session and walk it to the first Q&A question; return the view that hands it over."""
    await _opening_queued(store, iid)
    return await store.send(iid, TICK, caller="worker")


def _says(view):
    return [a["say"] for a in view.actions if "say" in a]


def _checkpoints(saver, iid):
    return len(list(saver.list({"configurable": {"thread_id": iid}})))


async def test_join_flow_reaches_first_question(store):
    view = await _join(store)
    assert view.state == "in_qa" and "say" in view.actions[-1]
    assert view.rejected == []


async def test_ts_in_body_is_overwritten(store, clock):
    await _join(store)
    clock.advance(30)
    await store.send("i1", {"type": "candidate_spoke", "text": "A", "ts": 5.0})
    turn = store._sessions["i1"].ctx.transcript.turns[-2]  # [-1] is the agent's next line
    assert turn.role == "candidate" and turn.ts == clock()


async def test_silence_tick_nudges(store_silence, clock):
    await _join(store_silence)
    clock.advance(21)
    view = await store_silence.send("i1", TICK)
    assert _says(view) == [NUDGE]


async def _candidate_texts(store, iid):
    return [t.content for t in store._sessions[iid].ctx.transcript.turns if t.role == "candidate"]


async def test_events_of_one_session_run_one_at_a_time(store, monkeypatch):
    """Two events of one session sent at once: their FSM steps never overlap and run in arrival order (a step is
    slowed down so an overlap would show). Events are backend ones, so no AI turn job is involved."""
    from app.orchestrator.store.graph import Session

    await _join(store)
    real_send = Session.send
    log: list[tuple[str, str]] = []
    running = {"now": 0, "max": 0}
    guard = threading.Lock()

    def slow_send(self, event):
        with guard:
            running["now"] += 1
            running["max"] = max(running["max"], running["now"])
            log.append(("start", getattr(event, "id", event.type)))
        try:
            time.sleep(0.05)
            return real_send(self, event)
        finally:
            with guard:
                running["now"] -= 1

    monkeypatch.setattr(Session, "send", slow_send)
    await asyncio.gather(
        store.send("i1", {"type": "hr_question_added", "id": "hq-1", "text": "Hỏi thêm một?", "phase": "qa"}),
        store.send("i1", {"type": "hr_question_added", "id": "hq-2", "text": "Hỏi thêm hai?", "phase": "qa"}),
    )
    assert running["max"] == 1
    assert log == [("start", "hq-1"), ("start", "hq-2")]
    assert [q.id for q in (await _state(store)).hr_questions] == ["hq-1", "hq-2"]


async def test_two_sessions_run_in_parallel(store_slow, slow):
    """The AI turns of two sessions run at the same time (a turn is a job outside the session lock)."""
    await _join(store_slow, "i1")
    await _join(store_slow, "i2")
    slow.max_concurrent = 0
    await asyncio.gather(
        store_slow.send("i1", {"type": "candidate_spoke", "text": "A"}, caller="worker"),
        store_slow.send("i2", {"type": "candidate_spoke", "text": "B"}, caller="worker"),
    )
    assert slow.max_concurrent == 2


async def test_restart_attaches_from_checkpoint(saver, clock, tmp_path):
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    await _join(first)
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)  # a new process
    assert (await second.create_v2(_spec())).created is False
    assert (await second.get("i1")).state == "in_qa"
    clock.advance(10)
    view = await second.send("i1", {"type": "candidate_spoke", "text": "Em xem kế hoạch thực thi"}, caller="worker")
    assert view.state == "in_qa" and _says(view)


async def test_rejoin_uses_fsm_rule(store, clock):
    q0 = _says(await _join(store))[-1]
    await store.send("i1", {"type": "candidate_left"}, caller="worker")
    clock.advance(100)
    view = await store.send("i1", {"type": "candidate_rejoined"}, caller="worker")
    assert view.state == "in_qa" and view.actions == [{"say": REJOIN}, {"say": q0}]


async def test_rejoin_after_window_ends(store, clock):
    await _join(store)
    await store.send("i1", {"type": "candidate_left"}, caller="worker")
    clock.advance(301)
    view = await store.send("i1", {"type": "candidate_rejoined"}, caller="worker")
    assert view.state == "awaiting_hr" and view.actions == [{"end": True}]


async def test_unknown_session_raises_key_error(store):
    with pytest.raises(KeyError):
        await store.get("nope")
    with pytest.raises(KeyError):
        await store.send("nope", TICK)


async def test_bad_or_internal_event_is_value_error(store):
    await store.create_v2(_spec())
    for bad in ({"type": "nope"}, {"type": "candidate_spoke"},  # unknown type, missing field
                {"type": "agent_turn", "trigger": "qa_start"}):  # produced by the runner only
        with pytest.raises(ValueError):
            await store.send("i1", bad)


async def test_idle_tick_is_skipped(store, saver, clock):
    await store.create_v2(_spec())
    before = _checkpoints(saver, "i1")
    clock.advance(5)  # far from the no-show deadline (scheduled_at + 300)
    view = await store.send("i1", TICK)
    assert view.actions == [] and view.state == "scheduled"
    assert _checkpoints(saver, "i1") == before
    clock.advance(400)  # past the no-show deadline: the tick reaches the FSM
    view = await store.send("i1", TICK)
    assert view.state == "awaiting_hr" and _checkpoints(saver, "i1") > before


_SPOKE = {"type": "candidate_spoke", "text": "Em sẽ xem kế hoạch thực thi của truy vấn"}
_JOIN_FLOW = {0: [JOINED], 1: [PRECHECK]}
# name -> (spec, {second: [events]}, seconds of 1 s ticks, state both runs must end in)
TIMELINES = {
    # answers, silence nudges, leave / rejoin inside the window; the second answer ends the two questions (at 171 s),
    # the ticks after it are idle ticks of an evaluating session
    "answers_silence_rejoin": (_spec(), {
        **_JOIN_FLOW, 5: [_SPOKE], 100: [{"type": "candidate_left"}], 150: [{"type": "candidate_rejoined"}],
        170: [{"type": "candidate_spoke", "text": "Dạ em dùng Docker trong đồ án"}]}, 400, "evaluating"),
    # left and never came back: the rejoin window runs out on a tick, then HR waits
    "no_rejoin_awaiting_hr": (_spec(), {**_JOIN_FLOW, 5: [_SPOKE], 100: [{"type": "candidate_left"}]}, 520,
                              "awaiting_hr"),
    # the Q&A runs to its deadline (a 5' session), then the evaluation starts
    "qa_to_deadline": (_spec(duration_minutes=5), {
        **_JOIN_FLOW, 10: [_SPOKE], 120: [{"type": "candidate_spoke", "text": "Em đang thử cách duyệt một lần"}]},
        400, "evaluating"),
}


async def _run_timeline(store, clock, spec, script, seconds):
    """Same events in every run, a tick each second; return all actions and the final ctx."""
    await store.create_v2(spec)
    sid = spec.session_id
    actions = []
    for sec in range(seconds):
        for ev in script.get(sec, []):
            actions += (await store.send(sid, ev)).actions
            await asyncio.wait_for(store.jobs.settle(sid), BOUND)  # a turn job lands in this second in every run
        clock.advance(1)
        actions += (await store.send(sid, TICK)).actions
        await asyncio.wait_for(store.jobs.settle(sid), BOUND)
    ctx = (await store._open(sid)).ctx  # an ended session is no longer cached
    return actions, ctx.model_dump(mode="json")


@pytest.mark.parametrize("name", TIMELINES)
async def test_tick_skipping_is_equivalent(name, tmp_path):
    spec, script, seconds, final_state = TIMELINES[name]
    runs = []
    for skip in (True, False):
        clock = FakeClock(V2_T0)
        store = SessionStore(_factory(TextOnSilence()), MemorySaver(), clock,
                             report_dir=tmp_path, skip_idle_ticks=skip)
        runs.append(await _run_timeline(store, clock, spec, script, seconds))
    (acts_skip, ctx_skip), (acts_all, ctx_all) = runs
    assert acts_skip == acts_all
    assert ctx_skip == ctx_all
    assert ctx_skip["state"] == final_state  # the script reached the part it is meant to cover
    if name == "answers_silence_rejoin":
        assert {"say": NUDGE} in acts_skip and {"say": REJOIN} in acts_skip  # not vacuous


async def test_ended_session_is_evicted(store, clock):
    await _join(store)
    await store.send("i1", {"type": "candidate_left"}, caller="worker")
    clock.advance(301)
    await store.send("i1", {"type": "candidate_rejoined"}, caller="worker")  # the window ran out: HR decides
    view = await store.send("i1", {"type": "hr_decision", "choice": "cancel", "actor": "hr-1"})
    assert view.state == "canceled"
    assert "i1" not in store._sessions
    assert (await store.get("i1")).state == "canceled"
    assert "i1" not in store._sessions  # attached for the read, then dropped again
    stray = await store.send("i1", {"type": "candidate_spoke", "text": "?"}, caller="worker")
    assert stray.state == "canceled" and stray.rejected and "i1" not in store._sessions


async def test_unsafe_id_is_value_error(store):
    for bad in ("../x", "a/b", "", ".hidden"):
        with pytest.raises(ValueError):
            await store.create_v2(_spec().model_copy(update={"session_id": bad}))
        with pytest.raises(ValueError):
            await store.send(bad, TICK)
        with pytest.raises(ValueError):
            await store.get(bad)


async def test_ts_never_goes_backwards_under_queueing(store, clock):
    """An event queued on the session lock is stamped again when it gets the lock, so a call that waited never
    carries a time older than the call ahead of it."""
    await _join(store)
    async with store._lock("i1"):
        send = asyncio.create_task(store.send("i1", {"type": "candidate_spoke", "text": "B"}, caller="worker"))
        await asyncio.sleep(0)  # it validated and stamped its event, and now waits for the lock
        clock.advance(30)
    await asyncio.wait_for(send, BOUND)
    (turn,) = [t for t in store._sessions["i1"].ctx.transcript.turns if t.role == "candidate"]
    assert turn.ts == clock() and turn.ts == V2_T0 + 30


async def test_failure_after_event_applied_is_runtime_error(store, monkeypatch):
    await _join(store)

    async def boom(*args, **kwargs):
        raise KeyError("a bug after the step")  # must not look like "unknown session"

    monkeypatch.setattr(store, "_start_jobs", boom)
    with pytest.raises(RuntimeError):
        await store.send("i1", {"type": "candidate_spoke", "text": "A"}, caller="worker")
    monkeypatch.undo()
    assert "A" in await _candidate_texts(store, "i1")  # the event is in the checkpoint, so it is a server fault
    with pytest.raises(KeyError):  # own pre-checks keep their types
        await store.send("zzz", TICK)


class RaiseOnce:
    """Notifier that fails on its first call once armed: the step stays half done (#30)."""

    def __init__(self) -> None:
        self.armed = False
        self._inner = mock_ports().notifier

    def emit(self, interview_id, effect):
        if self.armed:
            self.armed = False
            raise OSError("notifier down")
        self._inner.emit(interview_id, effect)


async def test_pending_step_is_not_skipped(saver, clock, tmp_path):
    notifier = RaiseOnce()

    def factory():
        ports = mock_ports()
        ports.notifier = notifier
        return ports

    store = SessionStore(factory, saver, clock, report_dir=tmp_path)
    await _join(store)
    notifier.armed = True
    with pytest.raises(RuntimeError):  # candidate_left notifies HR: the step stops before its checkpoint
        await store.send("i1", {"type": "candidate_left"}, caller="worker")
    assert (await store.get("i1")).state == "in_qa"  # the left is not applied yet
    clock.advance(1)  # an idle tick by next_due, but a step is waiting to be finished
    view = await store.send("i1", TICK, caller="worker")
    assert view.state == "disconnected"


def test_next_due_rules():
    rules = TimingRules()
    ctx = at_state("in_qa")
    ctx = ctx.model_copy(update={"deadline": 1000.0, "silence_due": 900.0})
    assert next_due(ctx, rules) == 880.0  # warning (deadline - 120) comes first
    assert next_due(ctx.model_copy(update={"warned": True}), rules) == 900.0
    assert next_due(ctx.model_copy(update={"warned": True, "silence_due": None}), rules) == 1000.0
    assert next_due(ctx.model_copy(update={"post_problem_open": True}), rules) == 1000.0
    assert next_due(ctx.model_copy(update={"qa_time_up": True}), rules) == 1000.0
    assert next_due(ctx.model_copy(update={"deadline": None, "warned": True}), rules) == 900.0
    idle = at_state("in_qa").model_copy(update={"deadline": None, "silence_due": None})
    assert next_due(idle, rules) is None
    scheduled = ctx.model_copy(update={"state": "scheduled", "silence_due": 10.0})
    assert next_due(scheduled, rules) == 1000.0  # silence and warning only count in session


def test_next_due_includes_mic_line_and_skips_frozen_silence():
    rules = TimingRules()
    ctx = apply(
        at_state("in_qa"),
        AgentTurn(ts=T0 + 130, trigger="qa_start", text="Câu 1?"),  # the agent's turn is the last one
    ).model_copy(update={"deadline": 1000.0, "silence_due": 900.0, "mic_muted_at": 800.0, "warned": True})
    assert next_due(ctx, rules) == 805.0
    assert next_due(ctx.model_copy(update={"mic_line_said": True}), rules) == 1000.0
    assert next_due(ctx.model_copy(update={"mic_muted_at": None}), rules) == 900.0


def test_session_view_defaults():
    view = SessionView(interview_id="x", state="scheduled")
    assert view.created is False and view.actions == [] and view.rejected == []


# ----- outbox: actions caused by backend events wait for the worker's next call -----

async def test_backend_event_actions_go_to_outbox(store):
    await store.create_v2(_spec())
    await store.send("i1", JOINED, caller="worker")
    v = await store.send("i1", PRECHECK)  # backend: the opening lines are queued, not handed over
    assert v.actions == [] and v.queued >= 1
    await asyncio.wait_for(store.jobs.settle("i1"), BOUND)
    w = await store.send("i1", TICK)
    assert any("say" in a for a in w.actions) and w.queued == 0  # the first question reaches the worker


async def test_outbox_drains_once(store):
    await _opening_queued(store)
    first = await store.send("i1", TICK)
    second = await store.send("i1", TICK)
    assert _says(first) and not (set(_says(first)) & set(_says(second)))
    assert store._outbox == {}


async def test_idle_tick_still_drains_outbox(store, saver, clock):
    await _opening_queued(store)
    before = _checkpoints(saver, "i1")
    clock.advance(1)
    v = await store.send("i1", TICK)
    assert _says(v) and _checkpoints(saver, "i1") == before  # skipped by the FSM, outbox still handed over
    assert (await store.send("i1", TICK)).actions == []


async def test_outbox_order_is_queued_then_new(store, clock):
    await _opening_queued(store)
    queued = list(store._outbox["i1"])
    assert queued
    clock.advance(1800)  # the Q&A deadline: the worker's tick makes its own actions
    v = await store.send("i1", TICK)
    assert len(v.actions) > len(queued) and v.actions[:len(queued)] == queued  # outbox first, then new
    assert v.state == "evaluating" and v.actions[-1] == {"end": True} and "i1" not in store._outbox


async def test_get_does_not_drain_outbox(store):
    await _opening_queued(store)
    assert (await store.get("i1")).actions == []
    assert _says(await store.send("i1", TICK))


async def test_create_existing_does_not_drain_outbox(store):
    await _opening_queued(store)
    assert (await store.create_v2(_spec())).actions == []
    assert _says(await store.send("i1", TICK))


CANCEL = {"type": "hr_decision", "choice": "cancel", "actor": "hr-1"}


async def test_backend_caused_end_reaches_worker(store):
    await store.create_v2(_spec())
    v = await store.send("i1", CANCEL)  # HR cancels before the candidate joins: the FSM ends the session
    assert v.state == "canceled" and v.actions == [] and v.queued == 1
    assert "i1" not in store._sessions  # evicted, the outbox is not
    w = await store.send("i1", TICK)
    assert w.actions == [{"end": True}]
    again = await store.send("i1", TICK)
    assert again.actions == []  # exactly once


async def test_outbox_removed_after_worker_drains_ended_session(store):
    await store.create_v2(_spec())
    await store.send("i1", CANCEL)
    assert store._outbox == {"i1": [{"end": True}]}
    await store.send("i1", TICK)
    assert "i1" not in store._outbox


async def test_backend_event_with_no_actions_leaves_no_entry(store):
    await store.create_v2(_spec())
    v = await store.send("i1", {"type": "hr_question_added", "id": "hq-1", "text": "Hỏi thêm?", "phase": "qa"})
    assert v.actions == [] and v.queued == 0 and store._outbox == {}


async def test_worker_events_are_not_queued(store):
    await store.create_v2(_spec())
    v = await store.send("i1", JOINED)
    assert v.queued == 0 and store._outbox == {}  # candidate_joined comes from the worker


# ----- I1: a candidate line that reaches the server while a queued agent line waits is held -----

EARLY = {"type": "candidate_spoke", "text": "em nộp bài nhé"}
ANSWER = {"type": "candidate_spoke", "text": "dạ độ phức tạp O(n) ạ"}
BOTH = "em nộp bài nhé dạ độ phức tạp O(n) ạ"


async def _state(store, iid="i1"):
    return await store._ctx(await store._open(iid))


async def _candidate_lines(store, iid="i1"):
    return [t.content for t in (await _state(store, iid)).transcript.turns if t.role == "candidate"]


async def _opening_reaches_worker_first(store):
    """The candidate speaks before the worker's next tick: the queued opening goes out, the line is held."""
    await _opening_queued(store)
    opening = list(store._outbox["i1"])
    v = await store.send("i1", EARLY, caller="worker")
    assert v.actions == opening  # the queued question goes out; the early line is not applied
    ctx = await _state(store)
    assert ctx.state.value == "in_qa" and ctx.transcript.turns[-1].role == "agent"  # still waiting for the answer
    assert store._held == {"i1": ["em nộp bài nhé"]}
    return v


async def test_early_speech_does_not_answer_a_question_not_yet_heard(store, clock):
    await _opening_reaches_worker_first(store)
    clock.advance(1)
    t = await store.send("i1", TICK, caller="worker")  # the worker ticks while the question plays: nothing moves on
    assert t.actions == [] and await _candidate_lines(store) == []
    w = await store.send("i1", ANSWER, caller="worker")  # the answer the candidate gives after hearing the question
    assert _says(w)  # the agent answers the merged line
    lines = await _candidate_lines(store)
    assert lines == [BOTH]  # held line kept, once, in order
    assert store._held == {}


async def _held_start_turn(store, clock, early, answer):
    await _opening_queued(store)
    clock.advance(5)  # the question is out; the candidate answers over it
    t_early = clock()
    await store.send("i1", {**EARLY, **early}, caller="worker")
    clock.advance(10)
    t_answer = clock()
    await store.send("i1", {**ANSWER, **answer}, caller="worker")
    turns = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert len(turns) == 1 and turns[0].ts == t_answer
    return turns[0], t_early, t_answer


async def test_held_lines_keep_the_first_lines_speech_start(store, clock):
    turn, t_early, _ = await _held_start_turn(store, clock, {"speech_s": 3}, {"speech_s": 4})
    assert turn.started_at == pytest.approx(t_early - 3, abs=1e-6)  # the held line began first


async def test_held_lines_without_a_start_take_the_closing_lines(store, clock):
    turn, _, t_answer = await _held_start_turn(store, clock, {}, {"speech_s": 4})
    assert turn.started_at == pytest.approx(t_answer - 4, abs=1e-6)


async def test_held_lines_with_a_start_and_a_closing_line_without_one(store, clock):
    turn, t_early, _ = await _held_start_turn(store, clock, {"speech_s": 3}, {})
    assert turn.started_at == pytest.approx(t_early - 3, abs=1e-6)


async def test_held_lines_with_a_bad_start_are_kept(store, clock):
    turn, _, _ = await _held_start_turn(store, clock, {"speech_s": -1}, {"speech_s": "x"})
    assert turn.started_at is None and turn.content == BOTH


async def test_a_held_line_flushed_by_a_leaving_candidate_keeps_its_start(store, clock):
    await _opening_queued(store)
    clock.advance(5)
    t_early = clock()
    await store.send("i1", {**EARLY, "speech_s": 3}, caller="worker")
    clock.advance(2)
    await store.send("i1", {"type": "candidate_left"}, caller="worker")
    (turn,) = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert turn.started_at == pytest.approx(t_early - 3, abs=1e-6) and turn.started_at <= turn.ts


async def test_held_lines_apply_once_in_arrival_order(store):
    await _opening_queued(store)
    await store.send("i1", EARLY, caller="worker")  # held, the question goes out
    await store.send("i1", PRECHECK, caller="backend")  # rejected by the FSM (already past it): nothing new queued
    await store.send("i1", ANSWER, caller="worker")
    lines = await _candidate_lines(store)
    assert lines.count(BOTH) == 1 and store._held == {}


async def _held_then_answered(store, early, answer):
    await _opening_queued(store)
    await store.send("i1", early, caller="worker")  # held, the question goes out
    assert store._held == {"i1": [early["text"]]}
    await store.send("i1", answer, caller="worker")
    assert store._held == {} and store._held_parts == {}
    turns = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert len(turns) == 1
    return turns[0]


async def test_held_lines_carry_their_parts(store):
    early = {**EARLY, "parts": [{"ref": "a1", "text": "em nộp bài nhé"}]}
    answer = {**ANSWER, "parts": [{"ref": "a2", "text": "dạ độ phức tạp"}, {"ref": "a3", "text": "O(n) ạ"}]}
    turn = await _held_then_answered(store, early, answer)
    assert turn.content == BOTH
    assert [(p.ref, p.text) for p in turn.parts] == [
        ("a1", "em nộp bài nhé"), ("a2", "dạ độ phức tạp"), ("a3", "O(n) ạ")]
    assert " ".join(p.text for p in turn.parts) == turn.content


async def test_a_held_line_without_parts_is_one_piece_with_no_ref(store):
    answer = {**ANSWER, "parts": [{"ref": "a2", "text": "dạ độ phức tạp O(n) ạ"}]}
    turn = await _held_then_answered(store, EARLY, answer)
    assert [(p.ref, p.text) for p in turn.parts] == [(None, "em nộp bài nhé"), ("a2", "dạ độ phức tạp O(n) ạ")]


async def test_held_lines_with_no_parts_at_all_stay_legacy(store):
    turn = await _held_then_answered(store, EARLY, ANSWER)
    assert turn.parts == []


async def test_held_line_applied_alone_at_candidate_left_keeps_its_parts(store):
    await _opening_queued(store)
    await store.send("i1", {**EARLY, "parts": [{"ref": "a1", "text": "em nộp bài nhé"}]}, caller="worker")
    await store.send("i1", {"type": "candidate_left"}, caller="worker")
    turns = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert [(p.ref, p.text) for p in turns[0].parts] == [("a1", "em nộp bài nhé")]


async def test_two_early_lines_both_held(store):
    await _opening_reaches_worker_first(store)
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]  # another queued line
    v = await store.send("i1", {"type": "candidate_spoke", "text": "à"}, caller="worker")
    assert v.actions == [{"say": "một câu khác đang chờ"}] and store._held == {"i1": ["em nộp bài nhé", "à"]}
    await store.send("i1", ANSWER, caller="worker")
    assert (await _candidate_lines(store)).count("em nộp bài nhé à dạ độ phức tạp O(n) ạ") == 1


async def test_held_line_kept_when_the_deadline_runs_out(store, clock):
    """The held line is applied just before the deadline fires, so it is part of the answer, not lost."""
    await _opening_reaches_worker_first(store)
    clock.advance(1520)  # the candidate stays silent past the Q&A deadline
    deadline = (await _state(store)).deadline
    v = await store.send("i1", TICK, caller="worker")
    ctx = await _state(store)
    assert v.state == "evaluating" and v.actions[-1] == {"end": True} and v.rejected == []
    assert (await _candidate_lines(store)) == ["em nộp bài nhé"] and store._held == {}
    assert next(t for t in ctx.transcript.turns if t.role == "candidate").ts < deadline  # filed before it fired


async def test_backend_event_at_due_deadline_keeps_held_line(store, clock):
    await _opening_reaches_worker_first(store)
    clock.advance(1520)
    # a backend event finds the Q&A deadline first: the held line is still applied, before the deadline fires
    await store.send("i1", {"type": "hr_question_added", "id": "hq-1", "text": "Hỏi thêm?", "phase": "qa"})
    assert (await _candidate_lines(store)).count("em nộp bài nhé") == 1 and store._held == {}
    assert (await _state(store)).state.value == "evaluating"


async def test_no_hold_without_a_queued_say(store):
    await _join(store)  # the opening reached the worker: the outbox is empty
    v = await store.send("i1", ANSWER, caller="worker")
    assert store._held == {} and _says(v)
    assert (await _candidate_lines(store))[-1] == "dạ độ phức tạp O(n) ạ"


async def test_no_hold_when_outbox_has_only_non_say(store):
    await store.create_v2(_spec())
    await store.send("i1", CANCEL)  # outbox: [end]
    v = await store.send("i1", {"type": "candidate_spoke", "text": "alo"}, caller="worker")
    assert v.actions == [{"end": True}] and store._held == {}  # applied (the FSM rejects it), not held


async def test_failed_worker_call_keeps_outbox(store, clock, monkeypatch):
    await _opening_queued(store)
    queued = list(store._outbox["i1"])
    clock.advance(1800)  # a tick that runs the FSM (not the idle short-cut), then the call fails

    async def boom(*args, **kwargs):
        raise RuntimeError("a failure after the step")

    monkeypatch.setattr(store, "_start_jobs", boom)
    with pytest.raises(RuntimeError):
        await store.send("i1", TICK, caller="worker")
    monkeypatch.undo()
    assert store._outbox["i1"] == queued  # not drained: the next call still hands it over
    v = await store.send("i1", TICK, caller="worker")
    assert v.actions[:len(queued)] == queued


async def test_leaving_while_a_line_is_held_applies_it(store, clock):
    await _opening_reaches_worker_first(store)
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"}, caller="worker")
    assert v.state == "disconnected" and store._held == {}
    assert (await _candidate_lines(store)).count("em nộp bài nhé") == 1


async def test_agent_spoke_is_a_worker_event(store):
    await store.create_v2(_spec())
    queued = await store.send("i1", CANCEL)  # a backend event queues {"end": true} in the outbox
    assert queued.queued == 1 and queued.actions == []
    v = await store.send("i1", {"type": "agent_spoke"})  # accepted: no ValueError
    assert v.actions == [{"end": True}]  # a worker event drains the outbox, as a tick does
    assert v.queued == 0 and store._outbox == {}
    assert v.rejected == []  # ended session: ignored, not rejected


async def test_merge_reports_retracted_lines(store):
    await _join(store)
    first = await store.send("i1", {"type": "candidate_spoke", "text": "Alo"}, caller="worker")
    merged = await store.send("i1", {"type": "candidate_spoke", "text": "bạn nghe mình rõ không", "merge": True},
                              caller="worker")
    assert first.retracted == 0 and merged.retracted == 1 and len(_says(merged)) == 1


# ----- vocabulary: read-only, no mailbox ---------------------------------------------

async def test_store_vocabulary_switches_phase_in_coding(store):
    """An oa session: the quiz uses the Q&A vocabulary, the coding part the coding one."""
    spec = make_spec("oa")
    sid = spec.session_id
    await store.create_v2(spec)
    await store.send(sid, JOINED, caller="worker")
    await store.send(sid, PRECHECK, caller="backend")
    assert (await _state(store, sid)).state.value == "in_quiz"
    quiz = await store.vocabulary(sid)
    assert quiz.interview_id == sid and quiz.phase == "qa" and quiz.terms
    assert {"sql", "docker"} <= {t.lower() for t in quiz.terms}  # the JD / CV skills
    await store.send(sid, {"type": "part_submitted", "part": "quiz"}, caller="backend")
    assert (await _state(store, sid)).state.value == "in_coding"
    coding = await store.vocabulary(sid)
    assert coding.phase == "coding" and sorted(coding.terms) == sorted(quiz.terms)


async def test_store_vocabulary_does_not_touch_the_mailbox(store):
    await _opening_queued(store)
    await store.send("i1", EARLY, caller="worker")  # held; the opening goes out
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]  # a queued line for the worker's next call
    outbox, held = {k: list(v) for k, v in store._outbox.items()}, dict(store._held)
    assert held
    await store.vocabulary("i1")
    assert store._outbox == outbox and store._held == held
    assert any("say" in a for a in (await store.send("i1", TICK, caller="worker")).actions)  # still delivered


async def test_store_vocabulary_unknown_and_unsafe_id(store):
    with pytest.raises(KeyError):
        await store.vocabulary("nope")
    with pytest.raises(ValueError):
        await store.vocabulary("../x")


# ----- ASR log: held lines keep their segments -----

A_SEG = {"raw": "em nộp bài nhé", "replacements": []}
B_SEG = {"raw": "à", "replacements": []}
C_SEG = {"raw": "dạ độ phức tạp ô n ạ", "replacements": [
    {"original": "ô n", "replacement": "O(n)", "layer": "match", "score": None}]}


async def test_held_line_keeps_its_asr_segments(store):
    await _opening_queued(store)
    opening = list(store._outbox["i1"])
    v = await store.send("i1", {**EARLY, "asr": [A_SEG]}, caller="worker")
    assert v.actions == opening and store._held_asr == {"i1": [A_SEG]}
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]
    await store.send("i1", {"type": "candidate_spoke", "text": "à", "asr": [B_SEG]}, caller="worker")
    await store.send("i1", {**ANSWER, "asr": [C_SEG]}, caller="worker")
    ctx = await _state(store)
    assert [s.raw for s in ctx.asr_log[-1].segments] == [A_SEG["raw"], B_SEG["raw"], C_SEG["raw"]]
    assert ctx.asr_log[-1].segments[2].replacements[0].replacement == "O(n)"
    assert ctx.transcript.turns[ctx.asr_log[-1].turn_index].role == "candidate"
    assert store._held_asr == {} and store._held == {}


async def test_held_line_without_asr_leaves_no_held_asr(store):
    await _opening_reaches_worker_first(store)
    assert store._held_asr == {}
    await store.send("i1", ANSWER, caller="worker")
    assert (await _state(store)).asr_log == []


async def test_held_line_applied_alone_keeps_asr(store, clock):
    await _opening_queued(store)
    await store.send("i1", {**EARLY, "asr": [A_SEG]}, caller="worker")
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"}, caller="worker")
    assert v.state == "disconnected" and store._held == {} and store._held_asr == {}
    ctx = await _state(store)
    assert [s.raw for s in ctx.asr_log[-1].segments] == [A_SEG["raw"]]
    assert ctx.transcript.turns[ctx.asr_log[-1].turn_index].content == "em nộp bài nhé"


async def test_held_asr_cleared_when_state_leaves_hold_states(store):
    await _opening_queued(store)
    await store.send("i1", {**EARLY, "asr": [A_SEG]}, caller="worker")
    assert store._held and store._held_asr
    view = await store.get("i1")
    store._deliver("i1", view, backend=False)  # still in_qa: the held line stays
    assert store._held and store._held_asr
    # N3: every real way out of the hold states applies the held line first, so ask the step itself
    store._deliver("i1", view.model_copy(update={"state": "evaluating"}), backend=False)
    assert store._held == {} and store._held_asr == {} and store._held_at == {}


async def test_asr_log_view(store):
    await _join(store)
    await store.send("i1", {"type": "candidate_spoke", "text": "em dùng FastAPI", "asr": [C_SEG]}, caller="worker")
    log = await store.asr_log("i1")
    assert log["interview_id"] == "i1" and log["history"] == []
    assert log["current"][0]["text"] == "em dùng FastAPI" and log["current"][0]["segments"][0]["raw"] == C_SEG["raw"]
    with pytest.raises(KeyError):
        await store.asr_log("nope")


def _segs(tag, n):
    return [{"raw": f"{tag}{i}", "replacements": []} for i in range(n)]


async def _two_held_lines_with_big_asr(store):
    """Two held lines of 16 segments each: together over the 30-segment cap of one event."""
    await _opening_queued(store)
    await store.send("i1", {**EARLY, "asr": _segs("a", 16)}, caller="worker")
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]
    await store.send("i1", {"type": "candidate_spoke", "text": "à", "asr": _segs("b", 16)}, caller="worker")
    assert store._held == {"i1": ["em nộp bài nhé", "à"]}


async def test_held_lines_survive_big_combined_asr_on_leave(store, clock):
    await _two_held_lines_with_big_asr(store)
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"}, caller="worker")  # never a 422: audit data cannot lose a line
    assert v.state == "disconnected" and store._held == {} and store._held_asr == {}
    ctx = await _state(store)
    assert (await _candidate_lines(store)).count("em nộp bài nhé à") == 1
    assert len(ctx.asr_log[-1].segments) == 30 and ctx.asr_log[-1].segments[0].raw == "a0"


async def test_held_lines_survive_big_combined_asr_on_due_tick(store, clock):
    await _two_held_lines_with_big_asr(store)
    clock.advance(1520)  # the Q&A deadline runs out: the held lines are applied on their own first
    v = await store.send("i1", TICK, caller="worker")
    assert (await _state(store)).state.value == "evaluating" and v.rejected == []
    assert (await _candidate_lines(store)).count("em nộp bài nhé à") == 1 and store._held_asr == {}
    assert len((await _state(store)).asr_log[-1].segments) == 30


async def test_held_plus_own_asr_over_cap_is_trimmed_not_refused(store):
    await _two_held_lines_with_big_asr(store)
    v = await store.send("i1", {**ANSWER, "asr": _segs("c", 30)}, caller="worker")
    assert v.rejected == []
    ctx = await _state(store)
    assert (await _candidate_lines(store)).count("em nộp bài nhé à dạ độ phức tạp O(n) ạ") == 1
    assert len(ctx.asr_log[-1].segments) == 30 and ctx.asr_log[-1].segments[0].raw == "a0"


async def test_held_line_with_malformed_asr_is_kept(store, clock):
    await _opening_queued(store)
    await store.send("i1", {**EARLY, "asr": [{"no_raw": 1}]}, caller="worker")  # dropped at parse: held, no asr kept
    assert store._held == {"i1": ["em nộp bài nhé"]} and store._held_asr == {}
    store._held_asr["i1"] = [{"no_raw": 1}]  # even a bad stored value cannot refuse the line
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"}, caller="worker")
    assert v.state == "disconnected" and (await _candidate_lines(store)).count("em nộp bài nhé") == 1
    assert (await _state(store)).asr_log == []


async def test_held_start_too_far_back_leaves_the_closing_lines_own(store, clock):
    await _opening_queued(store)
    await store.send("i1", {**EARLY, "speech_s": 550}, caller="worker")  # valid: held, started 550 s before
    clock.advance(100)  # the closing line arrives 100 s later: combined 650 > 600
    t_answer = clock()
    await store.send("i1", {**ANSWER, "speech_s": 4}, caller="worker")
    (turn,) = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert turn.started_at == pytest.approx(t_answer - 4, abs=1e-6)
