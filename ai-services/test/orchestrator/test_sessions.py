"""SessionStore: per-session lock, server clock, attach after restart, idle ticks skipped."""

import asyncio
import json
import threading
import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    AgentReply,
    AgentTurn,
    Difficulty,
    GuardResult,
    HrOverrides,
    ProblemSpec,
    QuestionDraft,
    QuestionSource,
    SeniorityLevel,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import REJOIN
from app.orchestrator.store.sessions import SessionStore, SessionView, next_due
from test.orchestrator.factories import T0, FakeClock, apply, at_state, make_request

REQ = make_request(SeniorityLevel.junior)
JOINED = {"type": "candidate_joined"}
PRECHECK = {"type": "precheck_result", "passed": True, "consent": True}
SUBMIT = {"type": "part_submitted"}
TICK = {"type": "tick"}
NUDGE = "Bạn còn đó không?"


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

    def __init__(self, clock: FakeClock | None = None) -> None:
        self._inner = mock_ports().interview
        self._clock = clock  # when given, every turn moves it by 1 s (time passes while the port works)
        self._lock = threading.Lock()
        self.running = 0
        self.max_concurrent = 0

    def next_turn(self, ctx, trigger):
        with self._lock:
            self.running += 1
            self.max_concurrent = max(self.max_concurrent, self.running)
        try:
            time.sleep(0.2)
            if self._clock is not None:
                self._clock.advance(1)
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
    return FakeClock()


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


async def _join(store, iid="i1"):
    """Create the session and walk it to the first Q&A question; return the view that hands it over.

    PRECHECK and SUBMIT come from the backend, so their actions wait in the outbox: the tick
    that follows is the worker's call that receives the question.
    """
    await store.create(iid, REQ)
    await store.send(iid, JOINED)
    await store.send(iid, PRECHECK)
    await store.send(iid, SUBMIT)
    return await store.send(iid, TICK)


def _says(view):
    return [a["say"] for a in view.actions if "say" in a]


def _checkpoints(saver, iid):
    return len(list(saver.list({"configurable": {"thread_id": iid}})))


async def test_create_twice_does_not_recreate(store):
    first = await store.create("i1", REQ)
    await store.send("i1", JOINED)
    second = await store.create("i1", REQ)
    assert first.created and first.state == "scheduled"
    assert not second.created and second.state == "precheck"  # not reset to "scheduled"


async def test_scheduled_at_is_server_clock(store, clock):
    await store.create("i1", REQ.model_copy(update={"scheduled_at": 0}))
    assert store._sessions["i1"].ctx.request.scheduled_at == clock()
    assert REQ.scheduled_at != 0  # the caller's request is not touched


async def test_join_flow_reaches_first_question(store):
    view = await _join(store)
    assert view.state == "in_qa" and "say" in view.actions[-1]
    assert view.rejected == []


async def test_ts_in_body_is_overwritten(store, clock):
    await _join(store)
    clock.advance(30)
    await store.send("i1", {"type": "candidate_spoke", "text": "A", "ts": 5.0})
    turn = store._sessions["i1"].ctx.transcript.turns[-2]  # [-1] is the agent's next question
    assert turn.role == "candidate" and turn.ts == clock()


async def test_silence_tick_nudges(store_silence, clock):
    await _join(store_silence)
    clock.advance(21)
    view = await store_silence.send("i1", TICK)
    assert _says(view) == [NUDGE]


async def test_qa_time_up_switches_screen(store, clock):
    await _join(store)
    clock.advance(720)
    at_deadline = await store.send("i1", TICK)
    assert {"switch_mode": "code"} not in at_deadline.actions  # 120 s answer grace
    clock.advance(121)
    late = await store.send("i1", TICK)
    assert late.state == "in_coding" and late.actions[0] == {"switch_mode": "code"}


async def _candidate_texts(store, iid):
    return [t.content for t in store._sessions[iid].ctx.transcript.turns if t.role == "candidate"]


async def test_events_of_one_session_run_one_at_a_time(store_slow, slow):
    await _join(store_slow)
    slow.max_concurrent = 0
    await asyncio.gather(
        store_slow.send("i1", {"type": "candidate_spoke", "text": "A"}),
        store_slow.send("i1", {"type": "candidate_spoke", "text": "B"}),
    )
    assert slow.max_concurrent == 1
    assert await _candidate_texts(store_slow, "i1") == ["A", "B"]


async def test_two_sessions_run_in_parallel(store_slow, slow):
    await _join(store_slow, "i1")
    await _join(store_slow, "i2")
    slow.max_concurrent = 0
    await asyncio.gather(
        store_slow.send("i1", {"type": "candidate_spoke", "text": "A"}),
        store_slow.send("i2", {"type": "candidate_spoke", "text": "B"}),
    )
    assert slow.max_concurrent == 2


async def test_restart_attaches_from_checkpoint(saver, clock, tmp_path):
    first = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)
    await _join(first)
    second = SessionStore(mock_ports, saver, clock, report_dir=tmp_path)  # a new process
    assert (await second.create("i1", REQ)).created is False
    assert (await second.get("i1")).state == "in_qa"
    clock.advance(10)
    view = await second.send("i1", {"type": "candidate_spoke", "text": "Em xem kế hoạch thực thi"})
    assert view.state == "in_qa" and _says(view)


async def test_rejoin_uses_fsm_rule(store, clock):
    q0 = _says(await _join(store))[-1]
    await store.send("i1", {"type": "candidate_left"})
    clock.advance(100)
    view = await store.send("i1", {"type": "candidate_rejoined"})
    assert view.state == "in_qa" and view.actions == [{"say": REJOIN}, {"say": q0}]


async def test_rejoin_after_window_ends(store, clock):
    await _join(store)
    await store.send("i1", {"type": "candidate_left"})
    clock.advance(301)
    view = await store.send("i1", {"type": "candidate_rejoined"})
    assert view.state == "awaiting_hr" and view.actions == [{"end": True}]


async def test_unknown_session_raises_key_error(store):
    with pytest.raises(KeyError):
        await store.get("nope")
    with pytest.raises(KeyError):
        await store.send("nope", TICK)


async def test_bad_or_internal_event_is_value_error(store):
    await store.create("i1", REQ)
    for bad in ({"type": "nope"}, {"type": "candidate_spoke"},  # unknown type, missing field
                {"type": "agent_turn", "trigger": "qa_start"}):  # produced by the runner only
        with pytest.raises(ValueError):
            await store.send("i1", bad)


async def test_idle_tick_is_skipped(store, saver, clock):
    await store.create("i1", REQ)
    before = _checkpoints(saver, "i1")
    clock.advance(5)  # far from the no-show deadline (scheduled_at + 300)
    view = await store.send("i1", TICK)
    assert view.actions == [] and view.state == "scheduled"
    assert _checkpoints(saver, "i1") == before
    clock.advance(400)  # past the no-show deadline: the tick reaches the FSM
    view = await store.send("i1", TICK)
    assert view.state == "canceled" and _checkpoints(saver, "i1") > before


async def test_review_window_ticks_are_skipped(store, saver, clock):
    await _join(store)
    clock.advance(841)
    assert (await store.send("i1", TICK)).state == "in_coding"
    await store.send("i1", SUBMIT)  # post_problem_open: one 120 s window, no silence nudge
    assert store._sessions["i1"].ctx.post_problem_open
    assert _says(await store.send("i1", TICK))  # the question about the solution leaves the outbox
    before = _checkpoints(saver, "i1")
    for _ in range(119):
        clock.advance(1)
        assert (await store.send("i1", TICK)).actions == []
    assert _checkpoints(saver, "i1") == before
    clock.advance(1)  # post_problem_cap_s reached: only this tick is processed
    await store.send("i1", TICK)
    assert _checkpoints(saver, "i1") > before


_SPOKE = {"type": "candidate_spoke", "text": "Em sẽ xem kế hoạch thực thi của truy vấn"}
_JOIN_FLOW = {0: [JOINED], 1: [PRECHECK], 2: [SUBMIT]}
_FAST = REQ.model_copy(update={"overrides": HrOverrides(
    qa_minutes=1, problems=[ProblemSpec(difficulty=Difficulty.easy, minutes=1)] * 2)})  # short parts: whole session in ~9'
# name -> (request, {second: [events]}, seconds of 1 s ticks, state both runs must end in)
TIMELINES = {
    # answers, silence nudges, leave / rejoin, Q&A time-up into coding
    "answers_silence_rejoin": (REQ, {
        **_JOIN_FLOW, 5: [_SPOKE], 100: [{"type": "candidate_left"}], 150: [{"type": "candidate_rejoined"}],
        170: [{"type": "candidate_spoke", "text": "Dạ em dùng Docker trong đồ án"}],
        500: [{"type": "candidate_spoke", "text": "Em nghĩ vậy"}]}, 900, "in_coding"),
    # left and never came back: the rejoin window runs out on a tick, then HR waits
    "no_rejoin_awaiting_hr": (REQ, {**_JOIN_FLOW, 5: [_SPOKE], 100: [{"type": "candidate_left"}]}, 520,
                              "awaiting_hr"),
    # Q&A time-up, both coding items run to their deadline and their review window, then evaluation
    "coding_to_deadline_and_cap": (_FAST, {
        **_JOIN_FLOW, 10: [_SPOKE], 200: [{"type": "code_snapshot", "code": "def f():\n    return 1\n"}],
        210: [{"type": "code_run", "passed": 1, "total": 3}],
        220: [{"type": "candidate_spoke", "text": "Em đang thử cách duyệt một lần"}]}, 700, "completed"),
}


async def _run_timeline(store, clock, request, script, seconds):
    """Same events in every run, a tick each second; return all actions and the final ctx."""
    await store.create("i1", request)
    actions = []
    for sec in range(seconds):
        for ev in script.get(sec, []):
            actions += (await store.send("i1", ev)).actions
        clock.advance(1)
        actions += (await store.send("i1", TICK)).actions
    ctx = (await store._open("i1")).ctx  # an ended session is no longer cached
    return actions, ctx.model_dump(mode="json")


@pytest.mark.parametrize("name", TIMELINES)
async def test_tick_skipping_is_equivalent(name, tmp_path):
    request, script, seconds, final_state = TIMELINES[name]
    runs = []
    for skip in (True, False):
        clock = FakeClock()
        store = SessionStore(_factory(TextOnSilence()), MemorySaver(), clock,
                             report_dir=tmp_path, skip_idle_ticks=skip)
        runs.append(await _run_timeline(store, clock, request, script, seconds))
    (acts_skip, ctx_skip), (acts_all, ctx_all) = runs
    assert acts_skip == acts_all
    assert ctx_skip == ctx_all
    assert ctx_skip["state"] == final_state  # the script reached the part it is meant to cover
    if name == "answers_silence_rejoin":
        assert {"say": NUDGE} in acts_skip and {"say": REJOIN} in acts_skip  # not vacuous
    if name == "coding_to_deadline_and_cap":
        assert ctx_skip["problem_results"] and len(ctx_skip["problem_results"]) == 2


async def test_follow_up_and_filter_hooks(store, clock):
    await store.create("i1", REQ)
    calls = []

    def follow_up(ctx, event):
        calls.append((ctx.state.value, event["type"]))
        return [PRECHECK | {"ts": 999}, SUBMIT]  # body ts is replaced like any other

    view = await store.send("i1", JOINED, follow_up=follow_up)
    assert calls == [("precheck", "candidate_joined")]  # once, after the event; no recursion
    assert view.state == "in_qa" and _says(view)

    seen = []

    def drop_say(ctx, actions):
        seen.append((ctx.state.value, len(actions)))
        return [a for a in actions if "say" not in a]

    spoke = {"type": "candidate_spoke", "text": "Em xem kế hoạch thực thi"}
    kept = await store.send("i1", spoke, action_filter=drop_say)
    assert kept.actions == [] and seen and seen[0][0] == "in_qa" and seen[0][1] >= 1

    def spoke_twice(ctx, event):
        return [{"type": "candidate_spoke", "text": "X", "ts": 1}]

    clock.advance(7)
    await store.send("i1", {"type": "candidate_spoke", "text": "Y"}, follow_up=spoke_twice)
    turns = store._sessions["i1"].ctx.transcript.turns
    assert [t.content for t in turns if t.role == "candidate"][-2:] == ["Y", "X"]
    assert [t.ts for t in turns if t.role == "candidate"][-1] == clock()


async def _complete(store, clock, iid="i1"):
    """Walk to awaiting_hr (no rejoin) then ask for a partial score: ends as completed."""
    await _join(store, iid)
    await store.send(iid, {"type": "candidate_left"})
    clock.advance(301)
    await store.send(iid, {"type": "candidate_rejoined"})
    return await store.send(iid, {"type": "hr_decision", "choice": "score_partial", "actor": "hr-1"})


async def test_report_written_on_completion(store, clock, tmp_path):
    view = await _complete(store, clock)
    assert view.state == "completed"
    data = json.loads((tmp_path / "i1.json").read_text())
    assert data["validity"] and data["scorecard"] is not None  # the FinalReport body


async def test_ended_session_is_evicted(store, clock):
    await _complete(store, clock)
    assert "i1" not in store._sessions
    assert (await store.get("i1")).state == "completed"
    assert "i1" not in store._sessions  # attached for the read, then dropped again
    stray = await store.send("i1", {"type": "candidate_spoke", "text": "?"})
    assert stray.state == "completed" and stray.rejected and "i1" not in store._sessions


async def test_unsafe_id_is_value_error(store):
    for bad in ("../x", "a/b", "", ".hidden"):
        with pytest.raises(ValueError):
            await store.create(bad, REQ)
        with pytest.raises(ValueError):
            await store.send(bad, TICK)
        with pytest.raises(ValueError):
            await store.get(bad)


async def test_ts_never_goes_backwards_under_queueing(saver, tmp_path):
    clock = FakeClock()
    slow = SlowInterview(clock)  # the clock moves while a turn runs
    store = SessionStore(_factory(slow), saver, clock, report_dir=tmp_path)
    await _join(store)

    def follow_up(ctx, event):
        return [{"type": "candidate_spoke", "text": "X"}]

    await asyncio.gather(
        store.send("i1", {"type": "candidate_spoke", "text": "A"}, follow_up=follow_up),
        store.send("i1", {"type": "candidate_spoke", "text": "B"}),
    )
    turns = [(t.content, t.ts) for t in store._sessions["i1"].ctx.transcript.turns if t.role == "candidate"]
    assert [c for c, _ in turns] == ["A", "X", "B"]
    stamps = [ts for _, ts in turns]
    assert stamps == sorted(stamps) and stamps[0] < stamps[-1]


async def test_failure_after_event_applied_is_runtime_error(store):
    await _join(store)

    def boom(ctx, event):
        raise KeyError("glue bug")  # must not look like "unknown session"

    with pytest.raises(RuntimeError):
        await store.send("i1", {"type": "candidate_spoke", "text": "A"}, follow_up=boom)
    with pytest.raises(RuntimeError):
        await store.send("i1", {"type": "candidate_spoke", "text": "B"},
                         action_filter=lambda ctx, actions: 1 / 0)
    # A follow-up list with one bad event applies none of them.
    with pytest.raises(RuntimeError):
        await store.send("i1", {"type": "candidate_spoke", "text": "C"}, follow_up=lambda ctx, ev: [
            {"type": "candidate_spoke", "text": "ok"}, {"type": "nope"}])
    texts = await _candidate_texts(store, "i1")
    assert "C" in texts and "ok" not in texts  # the main event is in; the extras were refused whole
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
        await store.send("i1", {"type": "candidate_left"})
    assert (await store.get("i1")).state == "in_qa"  # the left is not applied yet
    clock.advance(1)  # an idle tick by next_due, but a step is waiting to be finished
    view = await store.send("i1", TICK)
    assert view.state == "disconnected"


async def test_no_report_dir_writes_nothing(saver, clock, tmp_path):
    store = SessionStore(mock_ports, saver, clock, report_dir=None)
    assert (await _complete(store, clock)).state == "completed"
    assert list(tmp_path.iterdir()) == []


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

async def _in_coding(store, clock, iid="i1"):
    """Join, let the Q&A run out; the session is in coding with no outbox yet."""
    await _join(store, iid)
    clock.advance(841)
    assert (await store.send(iid, TICK)).state == "in_coding"


async def test_backend_event_actions_go_to_outbox(store, clock):
    await _in_coding(store, clock)
    v = await store.send("i1", SUBMIT)
    assert v.actions == [] and v.queued >= 1
    w = await store.send("i1", TICK)
    assert any("say" in a for a in w.actions) and w.queued == 0  # the follow-up question reaches the worker


async def test_outbox_drains_once(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    first = await store.send("i1", TICK)
    second = await store.send("i1", TICK)
    assert _says(first) and not (set(_says(first)) & set(_says(second)))
    assert store._outbox == {}


async def test_idle_tick_still_drains_outbox(store, saver, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)  # post_problem_open: ticks are idle for the review window
    before = _checkpoints(saver, "i1")
    clock.advance(1)
    v = await store.send("i1", TICK)
    assert _says(v) and _checkpoints(saver, "i1") == before  # skipped by the FSM, outbox still handed over
    assert (await store.send("i1", TICK)).actions == []


async def test_outbox_order_is_queued_then_new(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    queued = list(store._outbox["i1"])
    assert queued
    clock.advance(1800)  # coding deadline: the worker's tick makes its own actions
    v = await store.send("i1", TICK)
    assert len(v.actions) > len(queued) and v.actions[:len(queued)] == queued  # outbox first, then new
    assert v.state == "completed" and v.actions[-1] == {"end": True} and "i1" not in store._outbox


async def test_get_does_not_drain_outbox(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    assert (await store.get("i1")).actions == []
    assert _says(await store.send("i1", TICK))


async def test_create_existing_does_not_drain_outbox(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    assert (await store.create("i1", REQ)).actions == []
    assert _says(await store.send("i1", TICK))


CANCEL = {"type": "hr_decision", "choice": "cancel", "actor": "hr-1"}


async def test_backend_caused_end_reaches_worker(store):
    await store.create("i1", REQ)
    v = await store.send("i1", CANCEL)  # HR cancels before the candidate joins: the FSM ends the session
    assert v.state == "canceled" and v.actions == [] and v.queued == 1
    assert "i1" not in store._sessions  # evicted, the outbox is not
    w = await store.send("i1", TICK)
    assert w.actions == [{"end": True}]
    again = await store.send("i1", TICK)
    assert again.actions == []  # exactly once


async def test_outbox_removed_after_worker_drains_ended_session(store):
    await store.create("i1", REQ)
    await store.send("i1", CANCEL)
    assert store._outbox == {"i1": [{"end": True}]}
    await store.send("i1", TICK)
    assert "i1" not in store._outbox


async def test_backend_event_with_no_actions_leaves_no_entry(store):
    await store.create("i1", REQ)
    v = await store.send("i1", {"type": "code_run", "passed": 1, "total": 2})
    assert v.actions == [] and v.queued == 0 and store._outbox == {}


async def test_worker_events_are_not_queued(store):
    await store.create("i1", REQ)
    v = await store.send("i1", JOINED)
    assert v.queued == 0 and store._outbox == {}  # candidate_joined comes from the worker


# ----- ui actions: the item on screen and the clock warning -----

def _ui_of(view, type_):
    return [a["ui"]["payload"] for a in view.actions if "ui" in a and a["ui"]["type"] == type_]


async def test_view_passes_current_problem(store, clock):
    await _in_coding(store, clock)  # junior: 2 items; the item started at the Q&A -> coding tick
    first = await store.send("i1", SUBMIT)  # backend event: actions queue
    assert first.actions == []
    second = await store.send("i1", TICK)  # review question of item 1 reaches the worker
    assert _ui_of(second, "ui:problem") == []  # no item starts here
    clock.advance(200)  # past the review window: item 2 starts
    v = await store.send("i1", TICK)
    ctx = await store._ctx(await store._open("i1"))
    assert ctx.problem_index == 1
    assert _ui_of(v, "ui:problem") == [{"index": 1, "total": 2, "deadline": ctx.deadline}]
    at = next(i for i, a in enumerate(v.actions) if "ui" in a and a["ui"]["type"] == "ui:problem")
    assert "say" in v.actions[at + 1]  # the screen goes first, the item's line follows


async def test_first_problem_ui_reaches_worker_with_screen_switch(store, clock):
    await _join(store)
    clock.advance(841)
    v = await store.send("i1", TICK)  # Q&A ran out: coding starts at the worker's tick
    ctx = await store._ctx(await store._open("i1"))
    assert _ui_of(v, "ui:problem") == [{"index": 0, "total": 2, "deadline": ctx.deadline}]
    kinds = [next(iter(a)) if "ui" not in a else a["ui"]["type"] for a in v.actions]
    assert kinds[:4] == ["switch_mode", "ui:problem", "say", "say"]  # screen, screen, intro, item line


async def test_timer_warning_ui_reaches_worker(store, clock):
    await _in_coding(store, clock)
    clock.advance(15 * 60 - 119)  # 2 minutes before the item's deadline
    v = await store.send("i1", TICK)
    assert [a for a in v.actions if "ui" in a and a["ui"]["type"] == "ui:timer_warning"] == [
        {"ui": {"type": "ui:timer_warning", "payload": {"phase": "coding"}}}]


# ----- I1: a candidate line that reaches the server while a queued agent line waits is held -----

EARLY = {"type": "candidate_spoke", "text": "em nộp bài nhé"}
ANSWER = {"type": "candidate_spoke", "text": "dạ độ phức tạp O(n) ạ"}


async def _state(store, iid="i1"):
    return await store._ctx(await store._open(iid))


async def _candidate_lines(store, iid="i1"):
    return [t.content for t in (await _state(store, iid)).transcript.turns if t.role == "candidate"]


async def _review_reaches_worker_first(store, clock):
    """Backend submit, then the candidate speaks before the worker's next tick (the reviewer's probe)."""
    await store.send("i1", SUBMIT)  # backend: the review question waits in the outbox
    review = list(store._outbox["i1"])
    v = await store.send("i1", EARLY)
    assert v.actions == review  # the queued question goes out; the early line is not applied
    ctx = await _state(store)
    assert ctx.post_problem_open and ctx.transcript.turns[-1].role == "agent"  # still waiting for the answer
    assert store._held == {"i1": ["em nộp bài nhé"]}
    return v


async def test_early_speech_does_not_skip_review_of_item_1(store, clock):
    await _in_coding(store, clock)
    v = await _review_reaches_worker_first(store, clock)
    assert _ui_of(v, "ui:problem") == [] and (await _state(store)).problem_index == 0
    clock.advance(1)
    t = await store.send("i1", TICK)  # the worker ticks while the question plays: nothing moves on
    assert t.actions == [] and (await _state(store)).problem_index == 0
    w = await store.send("i1", ANSWER)  # the answer the candidate gives after hearing the question
    assert [p["index"] for p in _ui_of(w, "ui:problem")] == [1] and _says(w)  # it answers the review
    assert (await _state(store)).problem_index == 1
    lines = await _candidate_lines(store)
    assert lines.count("em nộp bài nhé dạ độ phức tạp O(n) ạ") == 1  # held line kept, once, in order
    assert not any(x == "em nộp bài nhé" for x in lines) and store._held == {}


async def test_early_speech_does_not_skip_review_of_last_item(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", TICK)  # review question of item 1
    await store.send("i1", ANSWER)  # item 2 starts
    assert (await _state(store)).problem_index == 1
    v = await _review_reaches_worker_first(store, clock)
    assert v.state == "in_coding" and {"end": True} not in v.actions
    w = await store.send("i1", ANSWER)
    assert w.state == "completed" and w.actions[-1] == {"end": True}
    assert (await _candidate_lines(store)).count("em nộp bài nhé dạ độ phức tạp O(n) ạ") == 1


async def _held_start_turn(store, clock, early, answer):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    clock.advance(5)  # the review question is out; the candidate answers over it
    t_early = clock()
    await store.send("i1", {**EARLY, **early})
    clock.advance(10)
    t_answer = clock()
    await store.send("i1", {**ANSWER, **answer})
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
    assert turn.started_at is None and turn.content == "em nộp bài nhé dạ độ phức tạp O(n) ạ"


async def test_a_held_line_flushed_by_a_leaving_candidate_keeps_its_start(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    clock.advance(5)
    t_early = clock()
    await store.send("i1", {**EARLY, "speech_s": 3})
    clock.advance(2)
    await store.send("i1", {"type": "candidate_left"})
    (turn,) = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert turn.started_at == pytest.approx(t_early - 3, abs=1e-6) and turn.started_at <= turn.ts


async def test_held_lines_apply_once_in_arrival_order(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", EARLY)  # held, the question goes out
    await store.send("i1", SUBMIT)  # rejected by the FSM (already submitted): nothing new queued
    await store.send("i1", ANSWER)
    lines = await _candidate_lines(store)
    assert lines.count("em nộp bài nhé dạ độ phức tạp O(n) ạ") == 1 and store._held == {}


async def _held_then_answered(store, clock, early, answer):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)  # the review question waits in the outbox
    await store.send("i1", early)  # held, the question goes out
    assert store._held == {"i1": [early["text"]]}
    await store.send("i1", answer)
    assert store._held == {} and store._held_parts == {}
    turns = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert len(turns) == 1
    return turns[0]


async def test_held_lines_carry_their_parts(store, clock):
    early = {**EARLY, "parts": [{"ref": "a1", "text": "em nộp bài nhé"}]}
    answer = {**ANSWER, "parts": [{"ref": "a2", "text": "dạ độ phức tạp"}, {"ref": "a3", "text": "O(n) ạ"}]}
    turn = await _held_then_answered(store, clock, early, answer)
    assert turn.content == "em nộp bài nhé dạ độ phức tạp O(n) ạ"
    assert [(p.ref, p.text) for p in turn.parts] == [
        ("a1", "em nộp bài nhé"), ("a2", "dạ độ phức tạp"), ("a3", "O(n) ạ")]
    assert " ".join(p.text for p in turn.parts) == turn.content


async def test_a_held_line_without_parts_is_one_piece_with_no_ref(store, clock):
    answer = {**ANSWER, "parts": [{"ref": "a2", "text": "dạ độ phức tạp O(n) ạ"}]}
    turn = await _held_then_answered(store, clock, EARLY, answer)
    assert [(p.ref, p.text) for p in turn.parts] == [(None, "em nộp bài nhé"), ("a2", "dạ độ phức tạp O(n) ạ")]


async def test_held_lines_with_no_parts_at_all_stay_legacy(store, clock):
    turn = await _held_then_answered(store, clock, EARLY, ANSWER)
    assert turn.parts == []


async def test_held_line_applied_alone_at_candidate_left_keeps_its_parts(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", {**EARLY, "parts": [{"ref": "a1", "text": "em nộp bài nhé"}]})
    await store.send("i1", {"type": "candidate_left"})
    turns = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert [(p.ref, p.text) for p in turns[0].parts] == [("a1", "em nộp bài nhé")]


async def test_two_early_lines_both_held(store, clock):
    await _in_coding(store, clock)
    await _review_reaches_worker_first(store, clock)
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]  # another queued line (e.g. a code_run comment)
    v = await store.send("i1", {"type": "candidate_spoke", "text": "à"})
    assert v.actions == [{"say": "một câu khác đang chờ"}] and store._held == {"i1": ["em nộp bài nhé", "à"]}
    await store.send("i1", ANSWER)
    assert (await _state(store)).problem_index == 1
    assert (await _candidate_lines(store)).count("em nộp bài nhé à dạ độ phức tạp O(n) ạ") == 1


async def test_held_line_kept_when_review_window_runs_out(store, clock):
    await _in_coding(store, clock)
    await _review_reaches_worker_first(store, clock)
    clock.advance(200)  # the candidate stays silent past the review window
    v = await store.send("i1", TICK)
    assert (await _state(store)).problem_index == 1 and _ui_of(v, "ui:problem")
    assert (await _candidate_lines(store)).count("em nộp bài nhé") == 1 and store._held == {}


async def test_no_hold_without_a_queued_say(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", TICK)  # the question reaches the worker: the outbox is empty
    v = await store.send("i1", ANSWER)
    assert store._held == {} and (await _state(store)).problem_index == 1 and _ui_of(v, "ui:problem")
    assert (await _candidate_lines(store))[-1] == "dạ độ phức tạp O(n) ạ"


async def test_no_hold_when_outbox_has_only_non_say(store):
    await store.create("i1", REQ)
    await store.send("i1", CANCEL)  # outbox: [end]
    v = await store.send("i1", {"type": "candidate_spoke", "text": "alo"})
    assert v.actions == [{"end": True}] and store._held == {}  # applied (the FSM rejects it), not held


async def test_rejoin_mid_item_shows_the_item_again(store, clock):
    """M2 probe: the item was read out before the drop, the rejoin re-asks it; the screen follows."""
    await _in_coding(store, clock)
    await store.send("i1", {"type": "candidate_left"})
    clock.advance(30)
    v = await store.send("i1", {"type": "candidate_rejoined"})
    ctx = await _state(store)
    kinds = [next(iter(a)) if "ui" not in a else a["ui"]["type"] for a in v.actions]
    assert kinds[:3] == ["switch_mode", "ui:problem", "say"] and v.actions[2] == {"say": REJOIN}
    assert _ui_of(v, "ui:problem") == [{"index": 0, "total": 2, "deadline": ctx.deadline}]


async def test_rejoin_in_review_window_sends_no_ui_problem(store, clock):
    """The item is submitted: no item is open, the next ui:problem comes when the next item starts."""
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", TICK)
    await store.send("i1", {"type": "candidate_left"})
    clock.advance(10)
    v = await store.send("i1", {"type": "candidate_rejoined"})
    assert v.actions[0] == {"switch_mode": "code"} and _ui_of(v, "ui:problem") == []


# ----- guard across tasks: a failed worker call keeps the outbox (K4 x outbox: test_voxhire_glue) -----

async def test_failed_worker_call_keeps_outbox(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    queued = list(store._outbox["i1"])

    def boom(ctx, event):
        raise RuntimeError("glue failed")

    clock.advance(1800)  # a tick that runs the FSM (not the idle short-cut), then the hook fails
    with pytest.raises(RuntimeError):
        await store.send("i1", TICK, follow_up=boom)
    assert store._outbox["i1"] == queued  # not drained: the next call still hands it over
    v = await store.send("i1", TICK)
    assert v.actions[:len(queued)] == queued


async def test_backend_events_may_carry_problem_index(store, clock):
    """Contract §5: BE may forward ``problem_index``; the Orchestrator ignores it for now."""
    await _in_coding(store, clock)
    for ev in ({"type": "code_snapshot", "code": "x = 1", "problem_index": 0},
               {"type": "code_run", "passed": 1, "total": 2, "problem_index": 0},
               {"type": "part_submitted", "problem_index": 0}):
        assert (await store.send("i1", ev)).rejected == []


# ----- I1 follow-up (re-review): a held line is never lost; only review / Q&A lines hold -----

async def _to_last_item(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", TICK)  # review question of item 1
    await store.send("i1", ANSWER)  # item 2 starts
    assert (await _state(store)).problem_index == 1


async def test_held_line_kept_when_last_review_window_runs_out(store, clock):
    await _to_last_item(store, clock)
    await _review_reaches_worker_first(store, clock)
    clock.advance(200)  # silent through the last review window: the deadline ends the session
    v = await store.send("i1", TICK)
    assert v.state == "completed" and v.actions[-1] == {"end": True} and v.rejected == []
    assert (await _candidate_lines(store)).count("em nộp bài nhé") == 1 and store._held == {}


async def test_backend_event_at_due_deadline_keeps_held_line(store, clock):
    await _to_last_item(store, clock)
    await _review_reaches_worker_first(store, clock)
    clock.advance(200)
    await store.send("i1", {"type": "code_snapshot", "code": "x"})  # a backend event finds the deadline first
    assert (await _candidate_lines(store)).count("em nộp bài nhé") == 1 and store._held == {}
    assert (await _state(store)).state.value == "completed"


async def test_held_line_is_filed_under_its_own_item(store, clock):
    """N2: applied just before the review deadline fires, so it belongs to item 1, not item 2."""
    await _in_coding(store, clock)
    await _review_reaches_worker_first(store, clock)
    clock.advance(200)
    await store.send("i1", TICK)
    ctx = await _state(store)
    turns = ctx.transcript.turns
    i = next(k for k, t in enumerate(turns) if t.content == "em nộp bài nhé")
    bai2 = next(k for k, t in enumerate(turns) if t.role == "agent" and t.content.startswith("Bài 2"))
    # it is item 1's review answer: before the review deadline, before "Bài 2" (a normal review
    # answer has the same ts as the next item's start)
    assert ctx.problem_index == 1 and i < bai2
    assert turns[i].ts < ctx.problem_results[0].submitted_at + TimingRules().post_problem_cap_s
    assert turns[i].ts <= ctx.problem_started_at


async def test_leaving_while_a_line_is_held_applies_it(store, clock):
    await _in_coding(store, clock)
    await _review_reaches_worker_first(store, clock)
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"})
    assert v.state == "disconnected" and store._held == {}
    assert (await _candidate_lines(store)).count("em nộp bài nhé") == 1


class AnswersSpeech:
    """Mock interview that answers a coding question (the plain mock stays silent on speech)."""

    def __init__(self) -> None:
        self._inner = mock_ports().interview

    def next_turn(self, ctx, trigger):
        if trigger == "coding_speech":
            return AgentReply(text="Đề có ghi danh sách có thể rỗng, bạn còn thắc mắc gì không?",
                              log=QuestionDraft(source=QuestionSource.fixed, guard=GuardResult.not_applicable,
                                                final_source="fixed", move="rephrase"))
        return self._inner.next_turn(ctx, trigger)


async def test_code_run_race_is_answered_at_once(saver, clock, tmp_path):
    """N1: a line that races a queued code_run comment (item open) is applied in the same call."""
    store = SessionStore(_factory(AnswersSpeech()), saver, clock, report_dir=tmp_path)
    await _in_coding(store, clock)
    clock.advance(130)
    await store.send("i1", {"type": "code_run", "passed": 1, "total": 2})  # backend: a comment is queued
    comment = list(store._outbox["i1"])
    assert any("say" in a for a in comment)
    v = await store.send("i1", {"type": "candidate_spoke", "text": "input có thể rỗng không?"})
    assert store._held == {} and v.actions[:len(comment)] == comment  # the comment first, then the answer
    assert _says(v)[-1].startswith("Đề có ghi")
    assert (await _candidate_lines(store))[-1] == "input có thể rỗng không?"


async def test_agent_spoke_is_a_worker_event(store):
    await store.create("i1", REQ)
    queued = await store.send("i1", CANCEL)  # a backend event queues {"end": true} in the outbox
    assert queued.queued == 1 and queued.actions == []
    v = await store.send("i1", {"type": "agent_spoke"})  # accepted: no ValueError
    assert v.actions == [{"end": True}]  # a worker event drains the outbox, as a tick does
    assert v.queued == 0 and store._outbox == {}
    assert v.rejected == []  # ended session: ignored, not rejected


async def test_merge_reports_retracted_lines(store):
    await _join(store)
    first = await store.send("i1", {"type": "candidate_spoke", "text": "Alo"})
    merged = await store.send("i1", {"type": "candidate_spoke", "text": "bạn nghe mình rõ không", "merge": True})
    assert first.retracted == 0 and merged.retracted == 1 and len(_says(merged)) == 1


# ----- vocabulary: read-only, no mailbox ---------------------------------------------

async def test_store_vocabulary_switches_phase_in_coding(store, clock):
    await _join(store)
    qa = await store.vocabulary("i1")
    assert qa.interview_id == "i1" and qa.phase == "qa" and qa.terms
    assert {"sql", "docker"} <= {t.lower() for t in qa.terms}  # plan skills, then the JD (REQ.jd)
    clock.advance(841)
    assert (await store.send("i1", TICK)).state == "in_coding"
    coding = await store.vocabulary("i1")
    assert coding.phase == "coding" and sorted(coding.terms) == sorted(qa.terms)


async def test_store_vocabulary_does_not_touch_the_mailbox(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)  # backend event: its actions wait in the outbox
    outbox, held = {k: list(v) for k, v in store._outbox.items()}, dict(store._held)
    assert outbox
    await store.vocabulary("i1")
    assert store._outbox == outbox and store._held == held
    assert any("say" in a for a in (await store.send("i1", TICK)).actions)  # still delivered to the worker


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


async def test_held_line_keeps_its_asr_segments(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    review = list(store._outbox["i1"])
    v = await store.send("i1", {**EARLY, "asr": [A_SEG]})
    assert v.actions == review and store._held_asr == {"i1": [A_SEG]}
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]
    await store.send("i1", {"type": "candidate_spoke", "text": "à", "asr": [B_SEG]})
    await store.send("i1", {**ANSWER, "asr": [C_SEG]})
    ctx = await _state(store)
    assert [s.raw for s in ctx.asr_log[-1].segments] == [A_SEG["raw"], B_SEG["raw"], C_SEG["raw"]]
    assert ctx.asr_log[-1].segments[2].replacements[0].replacement == "O(n)"
    assert ctx.transcript.turns[ctx.asr_log[-1].turn_index].role == "candidate"
    assert store._held_asr == {} and store._held == {}


async def test_held_line_without_asr_leaves_no_held_asr(store, clock):
    await _in_coding(store, clock)
    await _review_reaches_worker_first(store, clock)
    assert store._held_asr == {}
    await store.send("i1", ANSWER)
    assert (await _state(store)).asr_log == []


async def test_held_line_applied_alone_keeps_asr(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", {**EARLY, "asr": [A_SEG]})
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"})
    assert v.state == "disconnected" and store._held == {} and store._held_asr == {}
    ctx = await _state(store)
    assert [s.raw for s in ctx.asr_log[-1].segments] == [A_SEG["raw"]]
    assert ctx.transcript.turns[ctx.asr_log[-1].turn_index].content == "em nộp bài nhé"


async def test_held_asr_cleared_when_state_leaves_hold_states(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", {**EARLY, "asr": [A_SEG]})
    assert store._held and store._held_asr
    view = await store.get("i1")
    store._deliver("i1", view, backend=False)  # still in_coding: the held line stays
    assert store._held and store._held_asr
    # N3: every real way out of the hold states applies the held line first, so ask the step itself
    store._deliver("i1", view.model_copy(update={"state": "evaluating"}), backend=False)
    assert store._held == {} and store._held_asr == {} and store._held_at == {}


async def test_asr_log_view(store, clock):
    await _join(store)
    await store.send("i1", {"type": "candidate_spoke", "text": "em dùng FastAPI", "asr": [C_SEG]})
    log = await store.asr_log("i1")
    assert log["interview_id"] == "i1" and log["history"] == []
    assert log["current"][0]["text"] == "em dùng FastAPI" and log["current"][0]["segments"][0]["raw"] == C_SEG["raw"]
    with pytest.raises(KeyError):
        await store.asr_log("nope")


def _segs(tag, n):
    return [{"raw": f"{tag}{i}", "replacements": []} for i in range(n)]


async def _two_held_lines_with_big_asr(store, clock):
    """Two held lines of 16 segments each: together over the 30-segment cap of one event."""
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", {**EARLY, "asr": _segs("a", 16)})
    store._outbox["i1"] = [{"say": "một câu khác đang chờ"}]
    await store.send("i1", {"type": "candidate_spoke", "text": "à", "asr": _segs("b", 16)})
    assert store._held == {"i1": ["em nộp bài nhé", "à"]}


async def test_held_lines_survive_big_combined_asr_on_leave(store, clock):
    await _two_held_lines_with_big_asr(store, clock)
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"})  # never a 422: audit data cannot lose a held line
    assert v.state == "disconnected" and store._held == {} and store._held_asr == {}
    ctx = await _state(store)
    assert (await _candidate_lines(store)).count("em nộp bài nhé à") == 1
    assert len(ctx.asr_log[-1].segments) == 30 and ctx.asr_log[-1].segments[0].raw == "a0"


async def test_held_lines_survive_big_combined_asr_on_due_tick(store, clock):
    await _two_held_lines_with_big_asr(store, clock)
    clock.advance(200)  # the review window runs out: the held lines are applied on their own first
    v = await store.send("i1", TICK)
    assert (await _state(store)).problem_index == 1 and v.rejected == []
    assert (await _candidate_lines(store)).count("em nộp bài nhé à") == 1 and store._held_asr == {}
    assert len((await _state(store)).asr_log[-1].segments) == 30


async def test_held_plus_own_asr_over_cap_is_trimmed_not_refused(store, clock):
    await _two_held_lines_with_big_asr(store, clock)
    v = await store.send("i1", {**ANSWER, "asr": _segs("c", 30)})
    assert v.rejected == [] and (await _state(store)).problem_index == 1
    ctx = await _state(store)
    assert (await _candidate_lines(store)).count("em nộp bài nhé à dạ độ phức tạp O(n) ạ") == 1
    assert len(ctx.asr_log[-1].segments) == 30 and ctx.asr_log[-1].segments[0].raw == "a0"


async def test_held_line_with_malformed_asr_is_kept(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", {**EARLY, "asr": [{"no_raw": 1}]})  # dropped at parse: the line is held, no asr kept
    assert store._held == {"i1": ["em nộp bài nhé"]} and store._held_asr == {}
    store._held_asr["i1"] = [{"no_raw": 1}]  # even a bad stored value cannot refuse the line
    clock.advance(5)
    v = await store.send("i1", {"type": "candidate_left"})
    assert v.state == "disconnected" and (await _candidate_lines(store)).count("em nộp bài nhé") == 1
    assert (await _state(store)).asr_log == []


async def test_held_start_too_far_back_leaves_the_closing_lines_own(store, clock):
    await _in_coding(store, clock)
    await store.send("i1", SUBMIT)
    await store.send("i1", {**EARLY, "speech_s": 550})  # valid: held, started 550 s before
    clock.advance(100)  # the closing line arrives 100 s later: combined 650 > 600
    t_answer = clock()
    await store.send("i1", {**ANSWER, "speech_s": 4})
    (turn,) = [t for t in (await _state(store)).transcript.turns if t.role == "candidate"]
    assert turn.started_at == pytest.approx(t_answer - 4, abs=1e-6)
