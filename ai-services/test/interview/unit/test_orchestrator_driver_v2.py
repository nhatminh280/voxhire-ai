"""Orchestrator driver v2 (plan 2b, task 2): bootstrap by session type / mode, silent ticks, ``end`` only leaves the
room, observed (quan_sat) turns, the screening/ai keepalive (F1) and the F4 / F5 / F6 rules.

Pin test (green as soon as the driver has the v2 arguments; it guards v1 staying unchanged):
``test_ai_mode_still_waits_for_silence_to_tick`` and ``test_v1_driver_never_sends_a_keepalive``.
The v1 test module is not edited: ``FakeClient`` is subclassed here to add ``get_session`` (F19).
"""

import asyncio
import logging

import httpx
import pytest

from app.agents.interview import orchestrator_path as op
from app.agents.interview.orchestrator_path import (
    KEEPALIVE_S,
    OrchestratorDriver,
    OrchestratorUnavailable,
    v2_bootstrap_events,
)
from app.orchestrator.actions import END_STATES, FAILED_LINE
from test.interview.unit.test_orchestrator_path import FakeBackend, FakeClient, FakeClock, FakeSession, view

T0 = 1_794_600_000.0
JOINED = {"type": "candidate_joined"}
LEFT = {"type": "candidate_left"}
REJOINED = {"type": "candidate_rejoined"}
TICK = {"type": "tick"}


class V2Client(FakeClient):
    """``FakeClient`` plus ``get_session`` (the v1 fake has none)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.gets: list[str] = []
        self.get_results: list = []  # popped in order (views or exceptions); then ``view(default_state)``

    async def get_session(self, session_id: str) -> dict:
        self.gets.append(session_id)
        result = self.get_results.pop(0) if self.get_results else view(self.default_state)
        if isinstance(result, Exception):
            raise result
        return result


def http_error(status: int, message: str = "boom") -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://orch/sessions/s-1")
    return httpx.HTTPStatusError(message, request=request, response=httpx.Response(status, request=request))


class V2Rig:
    def __init__(self, *, silent: bool = False, script=None, default_state="in_qa", busy=False, agent_busy=False,
                 ready=True, backend: bool = True, report_playout: bool = False, in_room=lambda: True,
                 t0=lambda: None, contract: str = "v2", unreachable_s: float = 60.0, language: str = "vi") -> None:
        self.log: list[str] = []
        self.client = V2Client(script, default_state)
        self.backend = FakeBackend(self.log)
        self.session = FakeSession(self.log)
        self.clock = FakeClock()
        self.busy = busy
        self.agent_is_busy = agent_busy
        self.driver = OrchestratorDriver(
            self.client, self.backend if backend else None, "s-1", max_failures=3, unreachable_s=unreachable_s,
            user_busy=lambda: self.busy, agent_busy=lambda: self.agent_is_busy, clock=self.clock,
            report_playout=report_playout, contract=contract, t0=t0, candidate_in_room=in_room, language=language)
        self.driver.session = self.session
        self.driver.silent = silent
        if ready:
            self.driver._ready.set()

    @property
    def said(self) -> list[str]:
        return self.session.said

    @property
    def types(self) -> list[str]:
        return [e["type"] for e in self.client.events]


# ---------- the bootstrap table (spec 11.9, R20) ----------

JOIN_T0 = {"type": "candidate_joined", "t0": T0}
BOOT_TABLE = [
    # state, silent, expected without t0, expected with t0
    ("scheduled", False, [JOINED], [JOIN_T0]),
    ("scheduled", True, [JOINED], [JOIN_T0]),
    ("disconnected", False, [REJOINED], [REJOINED]),
    ("disconnected", True, [REJOINED], [REJOINED]),
    ("in_qa", False, [LEFT, REJOINED], [LEFT, REJOINED]),
    ("in_coding", False, [LEFT, REJOINED], [LEFT, REJOINED]),
    ("in_closing", False, [LEFT, REJOINED], [LEFT, REJOINED]),
    ("in_qa", True, [TICK], [TICK]),
    ("in_coding", True, [TICK], [TICK]),
    ("in_closing", True, [TICK], [TICK]),
    ("in_quiz", False, [], []),
    ("in_quiz", True, [TICK], [TICK]),
    ("precheck", False, [], []),
    ("precheck", True, [], []),
    *[(state, silent, [], []) for state in sorted(END_STATES) for silent in (False, True)],
]


@pytest.mark.parametrize("state,silent,expected,expected_t0", BOOT_TABLE)
def test_v2_bootstrap_events_table(state, silent, expected, expected_t0):
    assert v2_bootstrap_events(state, silent, None) == expected
    assert v2_bootstrap_events(state, silent, T0) == expected_t0


def test_t0_goes_only_into_candidate_joined():
    for state in ("disconnected", "in_qa", "in_quiz", "precheck"):
        for silent in (False, True):
            assert all("t0" not in e for e in v2_bootstrap_events(state, silent, T0))


@pytest.mark.parametrize("silent,state,expected", [
    (False, "scheduled", [JOIN_T0]), (True, "in_qa", [TICK]), (False, "in_qa", [LEFT, REJOINED]),
    (True, "in_quiz", [TICK]), (False, "in_quiz", []),
])
async def test_bootstrap_sends_the_table_events_with_ids(silent, state, expected):
    rig = V2Rig(silent=silent, t0=lambda: T0, ready=False)
    await rig.driver.bootstrap(view(state))
    sent = [{k: v for k, v in e.items() if k != "event_id"} for e in rig.client.events]
    assert sent == expected
    assert all("event_id" in e for e in rig.client.events if e["type"] != "tick")  # T1: ids on every non-tick
    assert rig.driver._ready.is_set()


async def test_v2_bootstrap_in_quiz_oa_sends_one_tick():
    rig = V2Rig(ready=False)
    rig.driver.set_mode({"session_type": "oa", "mode": None})
    await rig.driver.bootstrap(view("in_quiz"))
    assert rig.client.events == [TICK]


async def test_bootstrap_sets_the_mode_from_the_view():
    rig = V2Rig(ready=False)
    await rig.driver.bootstrap({**view("in_qa"), "session_type": "screening", "mode": "quan_sat"})
    assert rig.driver.silent and rig.client.events == [TICK]


async def test_v1_bootstrap_is_unchanged():
    rig = V2Rig(contract="v1", ready=False, default_state="in_qa")
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.client.events == [LEFT, REJOINED]  # v1 sends no event_id and no t0


@pytest.mark.parametrize("view_in,silent", [
    ({"session_type": "oa", "mode": None}, True),
    ({"session_type": "screening", "mode": "quan_sat"}, True),
    ({"session_type": "human", "mode": "quan_sat"}, True),
    ({"session_type": "screening", "mode": "ai"}, False),
    ({"session_type": "oa"}, True),
])
def test_set_mode(view_in, silent):
    rig = V2Rig()
    rig.driver.set_mode(view_in)
    assert rig.driver.silent is silent


async def test_v2_bootstrap_end_state_leaves_without_backend():
    rig = V2Rig(silent=True, backend=False, ready=False)
    await rig.driver.bootstrap(view("awaiting_hr"))
    assert rig.driver.ended and rig.client.events == []


# ---------- bootstrap failure ----------

@pytest.fixture
def no_retry_wait(monkeypatch):
    monkeypatch.setattr(op, "BOOTSTRAP_RETRY_S", 0)


async def test_v2_bootstrap_401_leaves_silently(no_retry_wait, caplog):
    caplog.set_level(logging.DEBUG)
    rig = V2Rig(silent=True, ready=False, backend=False,
                script={"tick": [http_error(401, "401 wk-secret"), http_error(401, "401 wk-secret")]})
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.said == [] and FAILED_LINE not in rig.said
    assert rig.driver.ended and rig.driver._end_sent
    assert "wk-secret" not in caplog.text
    assert rig.driver._ready.is_set()


async def test_v2_bootstrap_failure_in_ai_mode_says_the_failed_line_like_v1(no_retry_wait, caplog):
    caplog.set_level(logging.DEBUG)
    err = http_error(500, "500 wk-secret")
    rig = V2Rig(silent=False, ready=False, backend=False, script={"candidate_left": [err, err]})
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.said == [FAILED_LINE] and rig.driver.ended
    assert "wk-secret" not in caplog.text


async def test_v2_bootstrap_failure_in_an_english_session_says_the_english_failed_line(no_retry_wait):
    from app.orchestrator.actions import FAILED_LINE_EN

    err = http_error(500, "500 x")
    rig = V2Rig(silent=False, ready=False, backend=False, script={"candidate_left": [err, err]}, language="en")
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.said == [FAILED_LINE_EN] and rig.driver.ended


# ---------- fetch_view ----------

async def test_fetch_view_returns_the_view():
    rig = V2Rig()
    rig.client.get_results = [{**view("in_qa"), "session_type": "oa"}]
    got = await rig.driver.fetch_view()
    assert got["session_type"] == "oa" and rig.client.gets == ["s-1"]


async def test_fetch_view_retries_once_then_unavailable(no_retry_wait, caplog):
    caplog.set_level(logging.DEBUG)
    rig = V2Rig()
    rig.client.get_results = [http_error(503, "wk-secret"), http_error(503, "wk-secret")]
    with pytest.raises(OrchestratorUnavailable):
        await rig.driver.fetch_view()
    assert len(rig.client.gets) == 2
    assert "wk-secret" not in caplog.text


async def test_fetch_view_second_attempt_can_succeed(no_retry_wait):
    rig = V2Rig()
    rig.client.get_results = [httpx.ConnectError("down"), view("in_qa")]
    assert (await rig.driver.fetch_view())["state"] == "in_qa"
    assert len(rig.client.gets) == 2


# ---------- run: end only leaves the room, no say in silent mode ----------

async def test_v2_end_never_calls_the_backend():
    rig = V2Rig(backend=False)
    await rig.driver.run([{"end": True}])
    assert rig.driver.ended and rig.driver._end_sent


async def test_v2_end_after_say_in_ai_mode():
    rig = V2Rig(backend=False)
    await rig.driver.run([{"say": "Cảm ơn bạn."}, {"end": True}])
    assert rig.said == ["Cảm ơn bạn."] and rig.driver.ended


async def test_v1_end_still_calls_the_backend():
    rig = V2Rig(contract="v1")
    await rig.driver.run([{"end": True}])
    assert rig.backend.calls == [("end",)]


async def test_v2_drops_switch_mode_and_ui():
    rig = V2Rig(backend=False)
    await rig.driver.run([{"switch_mode": "coding"}, {"ui": {"type": "ui:problem", "payload": {}}}, {"say": "ok"}])
    assert rig.said == ["ok"]


async def test_silent_mode_never_says():
    rig = V2Rig(silent=True)
    await rig.driver.run([{"say": "x"}, {"say": "y"}, {"end": True}])
    assert rig.said == [] and rig.driver.ended


async def test_silent_mode_response_to_a_tick_says_nothing():
    rig = V2Rig(silent=True, script={"tick": [view("in_qa", [{"say": "nhắc"}])]})
    await rig.driver.tick_once()
    assert rig.said == [] and rig.types == ["tick"]


async def test_v2_on_session_closed_after_terminal_does_not_call_the_backend():
    rig = V2Rig(backend=False, script={"tick": [view("completed", [{"end": True}])]})
    await rig.driver.tick_once()
    await rig.driver.on_session_closed()
    assert rig.driver.ended


# ---------- ticks ----------

async def test_silent_mode_ticks_while_candidate_speaks():
    rig = V2Rig(silent=True, busy=True, agent_busy=True, report_playout=True)
    await rig.driver.tick_once()
    assert rig.types == ["tick"] and rig.client.gets == []  # no keepalive: it ticks


async def test_ai_mode_still_waits_for_silence_to_tick():
    rig = V2Rig(silent=False, busy=True)
    await rig.driver.tick_once()
    assert rig.types == []
    rig.busy, rig.agent_is_busy = False, True
    await rig.driver.tick_once()
    assert rig.types == []
    rig.agent_is_busy = False
    await rig.driver.tick_once()
    assert rig.types == ["tick"]


async def test_silent_tick_failure_for_long_enough_leaves_the_room():
    rig = V2Rig(silent=True, backend=False, unreachable_s=60.0, script={"tick": [httpx.ConnectError("x")] * 3})
    await rig.driver.tick_once()
    assert not rig.driver.ended
    rig.clock.t = 61
    await rig.driver.tick_once()
    assert rig.driver.ended


# ---------- F1: the keepalive of screening/ai (a loop of its own, not part of the tick) ----------

POLL = 0.005  # real seconds between two looks of the loop in these tests; the fake clock is moved by hand


@pytest.fixture(autouse=True)
async def _stop_keepalive_loops(monkeypatch):
    """A loop a test left running must not outlive it."""
    monkeypatch.setattr(op, "KEEPALIVE_POLL_S", POLL)
    _RIGS.clear()
    yield
    for rig in _RIGS:
        rig.driver._stop_keepalive()
    await asyncio.sleep(0)
    _RIGS.clear()


_RIGS: list = []


async def run_fake_clock(rig, seconds: int, step: float = 1.0) -> None:
    """Move the fake clock ``seconds`` forward in ``step`` s, giving the loop a real moment after each step."""
    for _ in range(int(seconds / step)):
        rig.clock.t += step
        await asyncio.sleep(POLL * 3)


def started(rig):
    _RIGS.append(rig)
    rig.driver.start_keepalive()
    return rig


async def test_keepalive_loop_beats_every_5s_while_a_tick_is_held_back_and_never_ticks():
    rig = started(V2Rig(silent=False, busy=True))  # a 30 s answer
    await run_fake_clock(rig, 30)
    assert rig.types == []  # never a tick: it could nudge the candidate over their answer
    assert len(rig.client.gets) == 6  # at 5, 10, ... 30 s
    assert rig.client.gets[0] == "s-1"


async def test_keepalive_covers_a_30s_say_played_from_a_tick_reply():
    rig = started(V2Rig(silent=False, script={"tick": [view("in_qa", [{"say": "Phần mới bắt đầu..."}])]}))
    rig.session.playout_s = 0.6  # the line plays while the clock below runs 30 s
    mover = asyncio.create_task(run_fake_clock(rig, 30))
    await rig.driver.tick_once()  # awaits the playout inside the tick, as the tick loop does
    await mover
    assert rig.said == ["Phần mới bắt đầu..."] and rig.types == ["tick"]
    assert len(rig.client.gets) >= 5


async def test_keepalive_covers_a_30s_replay_during_a_rejoin_bootstrap():
    rig = V2Rig(silent=False, ready=False, script={"candidate_rejoined": [view("in_qa", [{"say": "Câu hỏi đang dở..."}])]})
    _RIGS.append(rig)
    rig.session.playout_s = 0.6
    mover = asyncio.create_task(run_fake_clock(rig, 30))
    await rig.driver.bootstrap({**view("in_qa"), "session_type": "screening", "mode": "ai"})  # starts the loop itself
    await mover
    assert rig.said == ["Câu hỏi đang dở..."] and rig.types == ["candidate_left", "candidate_rejoined"]
    assert len(rig.client.gets) >= 5


async def test_keepalive_waits_for_5s_since_the_last_call_to_the_orchestrator():
    rig = started(V2Rig(silent=False))
    rig.clock.t = 4.0
    await rig.driver.tick_once()  # a real tick at 4 s: the last call is now
    await run_fake_clock(rig, 4)  # 8 s
    assert rig.client.gets == []
    await run_fake_clock(rig, 1)  # 9 s: 5 s after the tick
    assert len(rig.client.gets) == 1


async def test_keepalive_failure_is_swallowed_and_retried_5s_later():
    rig = started(V2Rig(silent=False))
    rig.client.get_results = [http_error(503, "wk-secret")]
    await run_fake_clock(rig, 5)
    assert len(rig.client.gets) == 1 and not rig.driver.ended
    await run_fake_clock(rig, 4)
    assert len(rig.client.gets) == 1  # the failed attempt counts: no hammering
    await run_fake_clock(rig, 1)
    assert len(rig.client.gets) == 2


async def test_keepalive_skipped_while_a_send_is_in_flight():
    rig = started(V2Rig(silent=False))
    async with rig.driver._send_lock:
        await run_fake_clock(rig, 12)
    assert rig.client.gets == []


async def test_keepalive_is_not_an_event_and_does_not_change_state_or_speak():
    rig = started(V2Rig(silent=False))
    rig.client.get_results = [view("in_qa", [{"say": "never played"}])]
    await run_fake_clock(rig, 5)
    assert rig.said == [] and rig.client.events == [] and rig.driver._server_state is None


async def test_keepalive_does_not_wait_for_bootstrap():
    rig = started(V2Rig(silent=False, ready=False))
    await run_fake_clock(rig, 5)
    assert len(rig.client.gets) == 1 and not rig.driver._ready.is_set()


async def test_silent_mode_needs_no_keepalive():
    rig = V2Rig(silent=True, busy=True)
    started(rig)
    assert rig.driver._keepalive_task is None
    for _ in range(10):
        await rig.driver.tick_once()
        rig.clock.t += 1
    await run_fake_clock(rig, 10)
    assert rig.client.gets == [] and rig.types == ["tick"] * 10


async def test_a_silent_bootstrap_starts_no_loop():
    rig = V2Rig(ready=False)
    _RIGS.append(rig)
    await rig.driver.bootstrap({**view("in_qa"), "session_type": "oa", "mode": None})
    assert rig.driver._keepalive_task is None


async def test_v1_driver_never_sends_a_keepalive():
    rig = V2Rig(contract="v1", busy=True, ready=False)
    started(rig)
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.driver._keepalive_task is None
    for _ in range(10):
        await rig.driver.tick_once()
        rig.clock.t += 1
    await run_fake_clock(rig, 10)
    assert rig.client.gets == [] and rig.types == ["candidate_left", "candidate_rejoined"]


async def test_start_keepalive_twice_makes_one_loop():
    rig = started(V2Rig(silent=False))
    first = rig.driver._keepalive_task
    rig.driver.start_keepalive()
    assert rig.driver._keepalive_task is first


@pytest.mark.parametrize("how", ["end_action", "session_closed", "mark_ended", "ended_flag"])
async def test_the_loop_stops_at_the_end_and_leaves_no_task(how):
    rig = started(V2Rig(silent=False, backend=False))
    task = rig.driver._keepalive_task
    if how == "end_action":
        await rig.driver.run([{"end": True}])
    elif how == "session_closed":
        await rig.driver.on_session_closed(candidate_gone=False)
    elif how == "mark_ended":
        rig.driver.mark_ended()
    else:
        rig.driver.ended = True  # the loop also leaves by itself
    await asyncio.sleep(POLL * 5)
    assert task.done()
    gets = len(rig.client.gets)
    await run_fake_clock(rig, 12)
    assert len(rig.client.gets) == gets


def test_keepalive_interval_is_5_seconds():
    assert KEEPALIVE_S == 5.0


# ---------- F4 / F5 / F6 ----------

async def test_v2_heal_only_when_the_candidate_is_in_the_room():
    present = {"in": False}
    rig = V2Rig(silent=False, in_room=lambda: present["in"], script={"tick": [view("disconnected")]})
    await rig.driver.tick_once()
    assert rig.types == ["tick"]  # disconnected reply, nobody in the room: no candidate_rejoined
    present["in"] = True
    rig.client.script["tick"] = [view("disconnected")]
    await rig.driver.tick_once()
    assert rig.types == ["tick", "tick", "candidate_rejoined"]


async def test_v1_heal_ignores_the_room():
    rig = V2Rig(contract="v1", in_room=lambda: False, script={"tick": [view("disconnected")]})
    await rig.driver.tick_once()
    assert [e["type"] for e in rig.client.events] == ["tick", "candidate_rejoined"]


async def test_silent_mode_keeps_ticking_while_the_candidate_is_away_and_ends_on_an_end_state():
    rig = V2Rig(silent=True, backend=False, script={"candidate_left": [view("disconnected")],
                                                    "tick": [view("disconnected"), view("awaiting_hr", [{"end": True}])]})
    await rig.driver.on_dropped()
    assert rig.driver.away
    await rig.driver.tick_once()
    assert rig.types == ["candidate_left", "tick"]
    assert "candidate_rejoined" not in rig.types  # away: no heal
    await rig.driver.tick_once()
    assert rig.driver.ended


async def test_ai_mode_stops_ticking_while_away():
    rig = V2Rig(silent=False, script={"candidate_left": [view("disconnected")]})
    await rig.driver.on_dropped()
    await rig.driver.tick_once()
    assert rig.types == ["candidate_left"]


async def test_v2_close_of_the_worker_itself_sends_no_candidate_left():
    rig = V2Rig(silent=False, backend=False)
    await rig.driver.on_session_closed(candidate_gone=False)
    assert rig.driver.ended and rig.client.events == []


async def test_v2_close_after_the_candidate_left_sends_candidate_left():
    rig = V2Rig(silent=False, backend=False)
    await rig.driver.on_session_closed()
    assert [e["type"] for e in rig.client.events] == ["candidate_left"]
    assert all("event_id" in e for e in rig.client.events)


# ---------- observed turns (quan_sat) ----------

async def test_observed_turns_go_out_with_the_right_type():
    rig = V2Rig(silent=True)
    await rig.driver.on_observed_turn("candidate", "em xin chào", asr=[])
    await rig.driver.on_observed_turn("interviewer", "chào em", participant_id="iv-s-1-1", name="Lan")
    cand, iv = rig.client.events
    assert cand["type"] == "candidate_spoke" and cand["merge"] is False and cand["text"] == "em xin chào"
    assert iv["type"] == "interviewer_spoke" and iv["participant_id"] == "iv-s-1-1" and iv["name"] == "Lan"
    assert iv["text"] == "chào em" and iv["event_id"] and cand["event_id"] != iv["event_id"]
    assert rig.said == []


async def test_observed_turn_asr_goes_along():
    rig = V2Rig(silent=True)
    seg = {"raw": "gờ rắp", "text": "graph", "replacements": []}
    await rig.driver.on_observed_turn("interviewer", "graph", participant_id="hr-s-1-1", asr=[seg])
    assert rig.client.events[0].get("asr")


@pytest.mark.parametrize("text", ["", "   ", "\n"])
async def test_observed_empty_text_is_dropped(text):
    rig = V2Rig(silent=True)
    await rig.driver.on_observed_turn("candidate", text)
    await rig.driver.on_observed_turn("interviewer", text, participant_id="iv-s-1-1")
    assert rig.client.events == []


async def test_observed_interviewer_without_participant_id_is_dropped():
    rig = V2Rig(silent=True)
    await rig.driver.on_observed_turn("interviewer", "chào", name="Lan")
    await rig.driver.on_observed_turn("interviewer", "chào", participant_id="candidate-s-1")  # not iv-/hr-
    assert rig.client.events == []


async def test_observed_long_interviewer_text_is_split_in_events_of_4000():
    rig = V2Rig(silent=True)
    await rig.driver.on_observed_turn("interviewer", "a" * 9000, participant_id="iv-s-1-1")
    sizes = [len(e["text"]) for e in rig.client.events]
    assert sizes == [4000, 4000, 1000]
    assert len({e["event_id"] for e in rig.client.events}) == 3


async def test_observed_name_is_cut_to_200():
    rig = V2Rig(silent=True)
    await rig.driver.on_observed_turn("interviewer", "chào", participant_id="iv-s-1-1", name="n" * 300)
    assert len(rig.client.events[0]["name"]) == 200


async def test_observed_turns_do_not_merge_or_hold():
    rig = V2Rig(silent=True)
    await asyncio.gather(rig.driver.on_observed_turn("candidate", "một"), rig.driver.on_observed_turn("candidate", "hai"))
    assert [e["text"] for e in rig.client.events] == ["một", "hai"]
    assert all(e["merge"] is False for e in rig.client.events)


async def test_observed_send_failure_is_logged_without_the_text(caplog):
    caplog.set_level(logging.DEBUG)
    rig = V2Rig(silent=True, script={"candidate_spoke": [http_error(500, "boom Mật khẩu-ứng-viên")]})
    await rig.driver.on_observed_turn("candidate", "Mật khẩu-ứng-viên")
    assert "Mật khẩu-ứng-viên" not in caplog.text
    assert not rig.driver.ended


async def test_observed_turn_after_the_end_is_dropped():
    rig = V2Rig(silent=True)
    rig.driver.ended = True
    await rig.driver.on_observed_turn("candidate", "xin chào")
    assert rig.client.events == []


async def test_observed_turn_before_bootstrap_is_dropped_without_waiting(caplog):
    """M1: a line heard before the bootstrap never holds the speaker's STT loop (it used to wait up to 200 s)."""
    caplog.set_level(logging.DEBUG)
    rig = V2Rig(silent=True, ready=False)
    await asyncio.wait_for(rig.driver.on_observed_turn("candidate", "Mật khẩu-ứng-viên"), 0.5)
    await asyncio.wait_for(rig.driver.on_observed_turn("interviewer", "xin chào", participant_id="iv-s-1-1"), 0.5)
    assert rig.client.events == []
    assert "Mật khẩu-ứng-viên" not in caplog.text and "xin chào" not in caplog.text  # counts only
    assert "(2 so far)" in caplog.text
    rig.driver._ready.set()
    await rig.driver.on_observed_turn("candidate", "sau bootstrap")
    assert rig.types == ["candidate_spoke"]  # after the bootstrap lines go out as before


async def test_observed_turn_does_not_wait_for_a_bootstrap_that_never_ends():
    rig = V2Rig(silent=True, ready=False)
    task = asyncio.create_task(rig.driver.on_observed_turn("candidate", "xin chào"))
    await asyncio.sleep(0)
    assert task.done()  # returned at once: the STT consume loop stays free


# ---------- I1: candidate_left for a candidate who never comes ----------

async def test_on_candidate_absent_sends_candidate_left_once_with_an_event_id():
    rig = V2Rig(silent=False, backend=False, ready=False, default_state="disconnected")
    assert await rig.driver.on_candidate_absent() is True
    assert await rig.driver.on_candidate_absent() is True  # again: nothing more is sent
    assert rig.types == ["candidate_left"] and rig.client.events[0]["event_id"]
    assert rig.driver.away is False  # not a drop: nothing else changes in the driver


async def test_on_candidate_absent_is_false_when_the_send_fails_and_can_be_retried():
    rig = V2Rig(silent=True, ready=False, script={"candidate_left": [httpx.ConnectError("x")]})
    assert await rig.driver.on_candidate_absent() is False
    assert await rig.driver.on_candidate_absent() is True
    assert rig.types == ["candidate_left", "candidate_left"]


async def test_on_candidate_absent_is_a_no_op_for_v1_and_after_the_end():
    rig = V2Rig(contract="v1", backend=False)
    assert await rig.driver.on_candidate_absent() is False
    rig2 = V2Rig(silent=True)
    rig2.driver.ended = True
    assert await rig2.driver.on_candidate_absent() is False
    assert rig.client.events == [] and rig2.client.events == []


async def test_bootstrap_after_an_absent_left_rejoins_and_a_later_close_tells_again():
    rig = V2Rig(silent=True, ready=False, default_state="disconnected")
    await rig.driver.on_candidate_absent()
    await rig.driver.bootstrap(view("disconnected"))
    assert rig.types[:2] == ["candidate_left", "candidate_rejoined"]  # (the fake server keeps answering disconnected)
    n = len(rig.types)
    await rig.driver.on_session_closed()
    assert rig.types[n:] == ["candidate_left"]  # _left_sent was reset by the bootstrap


# ---------- send_event ----------

async def test_send_event_goes_through_the_driver_and_returns_the_reply():
    rig = V2Rig(silent=True)
    ok = await rig.driver.send_event({"type": "worker_degraded", "component": "stt", "error_code": "x"})
    assert ok and isinstance(ok, dict) and rig.types == ["worker_degraded"] and rig.client.events[0]["event_id"]


async def test_send_event_false_when_the_send_fails():
    rig = V2Rig(silent=True, script={"worker_degraded": [httpx.ConnectError("x")]})
    assert await rig.driver.send_event({"type": "worker_degraded", "component": "stt", "error_code": "x"}) is False


async def test_send_event_in_ai_mode_plays_the_reply_but_not_in_silent_mode():
    ai = V2Rig(silent=False, script={"candidate_mic": [view("in_qa", [{"say": "Bạn còn đó không?"}])]})
    await ai.driver.send_event({"type": "candidate_mic", "muted": True})
    assert ai.said == ["Bạn còn đó không?"]
    quiet = V2Rig(silent=True, script={"candidate_mic": [view("in_qa", [{"say": "Bạn còn đó không?"}])]})
    await quiet.driver.send_event({"type": "candidate_mic", "muted": True})
    assert quiet.said == []


async def test_send_event_still_goes_after_the_end():
    rig = V2Rig(silent=True)
    rig.driver.ended = True
    assert await rig.driver.send_event({"type": "worker_closed", "job_id": "j"})
    assert rig.types == ["worker_closed"]
