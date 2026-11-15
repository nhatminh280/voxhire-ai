"""OrchestratorDriver / OrchestratorClient: the worker sends events and runs the actions it gets back.

Fakes stand in for the Orchestrator, the LiveKit session and the backend. Rejoin responses come
from a real mock ``Session`` (FSM rule I32), so the tests do not restate what the server says.
"""

import asyncio
import json
import logging

import httpx
import pytest

from app.agents.interview import orchestrator_path as op
from app.agents.interview.orchestrator_path import (
    PAUSE_REASON,
    OrchestratorClient,
    OrchestratorDriver,
)
from app.contracts import (
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    PartSubmitted,
    PrecheckResult,
    QuizAnswered,
    Variant,
)
from app.orchestrator.actions import actions_from_trace
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.fsm import REJOIN, THANKS
from app.orchestrator.graph import Session
from test.orchestrator.factories import T0, make_request

ANSWER = "Em sẽ xem kế hoạch thực thi của truy vấn rồi thêm chỉ mục phù hợp"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    """Resends (SOW-08) do not wait out the real backoff in tests."""
    monkeypatch.setattr(op, "RETRY_BACKOFF_S", (0.0,))
    monkeypatch.setattr(op, "SAVE_RETRY_S", (0.0, 0.0, 0.0))
    monkeypatch.setattr(op, "AUDIO_FETCH_RETRY_S", (0.0, 0.0, 0.0))


# ---------- fakes ----------

def view(state: str, actions: list[dict] | None = None, rejected: list[str] | None = None) -> dict:
    return {"interview_id": "iv-1", "state": state, "created": False,
            "actions": actions or [], "rejected": rejected or []}


class FakeClient:
    """Scripted Orchestrator: ``script[event type]`` is a list of views/exceptions, popped in order."""

    def __init__(self, script: dict[str, list] | None = None, default_state: str = "in_qa") -> None:
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.default_state = default_state
        self.events: list[dict] = []  # as sent, minus the event_id (see ``ids``)
        self.ids: list[str | None] = []  # the event_id of each sent event, in order
        self.created: list[dict] = []
        self.create_results: list = []
        self.delay = 0.0
        self.in_flight = 0
        self.max_in_flight = 0

    async def create_session(self, body: dict) -> dict:
        self.created.append(body)
        result = self.create_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def send(self, interview_id: str, event: dict) -> dict:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            self.events.append({k: v for k, v in event.items() if k != "event_id"})
            self.ids.append(event.get("event_id"))
            await asyncio.sleep(self.delay)
        finally:
            self.in_flight -= 1
        queue = self.script.get(event["type"])
        result = queue.pop(0) if queue else view(self.default_state)
        if isinstance(result, Exception):
            raise result
        return result


class FakeSession:
    def __init__(self, log: list[str], reminding: asyncio.Event | None = None) -> None:
        self.log = log
        self.said: list[str] = []
        self.audio: list = []
        self.interruptions: list[bool] = []
        self.closed = False
        self.cut: list[bool] = []  # per say, in order: was it cut off (Handle.interrupted)? default no
        self.cut_by_reminder = False  # a cut also raises the proctoring reminder flag
        self.reminder_s = 0.1  # how long that reminder holds the line
        self.on_cut = None  # called when a say is cut, e.g. to end the call meanwhile
        self.reminding = reminding
        self.playout_s = 0.0  # how long each say takes to play out

    def say(self, text: str, allow_interruptions: bool = True, audio=None):
        if self.closed:
            raise RuntimeError("AgentSession isn't running")
        self.said.append(text)
        self.audio.append(audio)  # task 3.14: cached frames, or None for live TTS
        self.interruptions.append(allow_interruptions)
        self.log.append(f"say:{text}")
        log = self.log
        session = self
        cut = self.cut.pop(0) if self.cut else False

        class Handle:
            interrupted = cut

            async def wait_for_playout(self_inner) -> None:
                await asyncio.sleep(session.playout_s)
                log.append("playout")
                if not cut:
                    return
                if session.cut_by_reminder and session.reminding is not None:
                    session.reminding.set()  # the reminder raises its flag, then interrupts
                    asyncio.get_running_loop().call_later(session.reminder_s, session.reminding.clear)
                if session.on_cut:
                    session.on_cut()

        return Handle()


class FakeBackend:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.calls: list[tuple] = []
        self.ui_result = True  # what ui_command answers: True / None (404) / False
        self.ui_results: list = []  # when non-empty, answers in order (then ui_result)
        self.audio_results: list = []  # fetch_audio answers in order (then None)

    async def switch_mode(self, interview_id: str, mode: str) -> bool:
        self.calls.append(("switch_mode", mode))
        self.log.append(f"switch:{mode}")
        return True

    async def ui_command(self, interview_id: str, type: str, payload: dict):
        self.calls.append(("ui_command", interview_id, type, payload))
        self.log.append(f"ui:{type}")
        return self.ui_results.pop(0) if self.ui_results else self.ui_result

    async def end_interview(self, interview_id: str) -> bool:
        self.calls.append(("end",))
        self.log.append("end")
        return True

    async def fetch_audio(self, session_id: str, key: str):
        self.calls.append(("fetch_audio", key))
        return self.audio_results.pop(0) if self.audio_results else None

    async def save_answer(self, session_id: str, answer: dict) -> bool:
        self.calls.append(("save_answer", session_id, answer["question_id"]))
        self.log.append("save_answer")
        return True


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class Rig:
    def __init__(self, script=None, *, default_state="in_qa", unreachable_s=60.0,
                 busy=False, agent_busy=False, ready=True, report_playout=False) -> None:
        self.log: list[str] = []
        self.client = FakeClient(script, default_state)
        self.backend = FakeBackend(self.log)
        self.reminding = asyncio.Event()
        self.session = FakeSession(self.log, self.reminding)
        self.clock = FakeClock()
        self.busy = busy
        self.agent_is_busy = agent_busy
        self.driver = OrchestratorDriver(
            self.client, self.backend, "iv-1",
            unreachable_s=unreachable_s, reminding=self.reminding,
            user_busy=lambda: self.busy, agent_busy=lambda: self.agent_is_busy,
            clock=self.clock, report_playout=report_playout)
        self.driver.session = self.session
        if ready:  # as if bootstrap had finished (turns wait for it otherwise)
            self.driver._ready.set()

    @property
    def said(self) -> list[str]:
        return self.session.said

    @property
    def calls(self) -> list[tuple]:
        return self.backend.calls


# ---------- real responses from a mock Session ----------

def _qa_session():
    """Session in Q&A with the first question asked; returns (session, first question text)."""
    s = Session.create("s-1", make_request(), Variant.V3, mock_ports())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))
    for i in range(8):
        s.send(QuizAnswered(ts=T0 + 70 + i, index=i, choice="A"))
    said = [a["say"] for a in actions_from_trace(s.send(PartSubmitted(ts=T0 + 120))) if "say" in a]
    return s, said[-1]


def _coding_session():
    s, _ = _qa_session()
    t = T0 + 130
    while s.ctx.state.value == "in_qa":
        s.send(CandidateSpoke(ts=t, text=ANSWER))
        t += 20
    assert s.ctx.state.value == "in_coding"
    s.send(CodeSnapshot(ts=t, code="def solution():\n    return 1\n"))
    s.send(CodeRun(ts=t + 5, passed=1, total=3))
    return s, t


def _real_view(session, event) -> dict:
    trace = session.send(event)
    return view(session.ctx.state.value, actions_from_trace(trace),
                [t["rejected"] for t in trace if t["rejected"]])


def _rejoin_view_qa() -> tuple[dict, str]:
    s, q0 = _qa_session()
    s.send(CandidateLeft(ts=T0 + 130))
    return _real_view(s, CandidateRejoined(ts=T0 + 200)), q0


# ---------- start (R12) ----------

async def test_start_retries_until_the_orchestrator_answers():
    """SOW-08 (X6): no fallback and no end — create_session is resent until it answers."""
    rig = Rig()
    rig.client.create_results = [httpx.ConnectError("down")] * 4 + [view("scheduled")]
    assert (await rig.driver.start({"interview_id": "iv-1"}))["state"] == "scheduled"
    assert len(rig.client.created) == 5
    assert rig.calls == [] and not rig.driver.ended


async def test_start_shows_the_pause_after_unreachable_s_and_lifts_it_when_back():
    rig = Rig(unreachable_s=60)
    results = [httpx.ConnectError("down")] * 3 + [view("scheduled")]  # down at t=40, 80, 120

    async def create(body):
        rig.client.created.append(body)
        rig.clock.t += 40  # each failed attempt takes 40 s
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    rig.client.create_session = create
    await rig.driver.start({"interview_id": "iv-1"})
    ui = [c for c in rig.calls if c[0] == "ui_command"]
    assert ui == [("ui_command", "iv-1", "ui:paused", {"reason": PAUSE_REASON}),
                  ("ui_command", "iv-1", "ui:resumed", {})]


async def test_start_stops_waiting_when_the_call_closes():
    rig = Rig()
    rig.client.create_results = [httpx.ConnectError("down")] * 1000

    async def close_soon():
        await asyncio.sleep(0.05)
        await rig.driver.on_session_closed()

    closer = asyncio.create_task(close_soon())
    assert await asyncio.wait_for(rig.driver.start({"interview_id": "iv-1"}), 2) is None
    await closer
    assert ("end",) not in rig.calls


# ---------- bootstrap ----------

async def test_fresh_bootstrap_sends_joined_only():
    rig = Rig()
    await rig.driver.bootstrap(view("scheduled"))
    assert rig.client.events == [{"type": "candidate_joined"}]


@pytest.mark.parametrize("state", ["precheck", "in_quiz"])
async def test_bootstrap_waits_in_precheck_and_quiz(state):
    rig = Rig()
    await rig.driver.bootstrap(view(state))
    assert rig.client.events == []


async def test_rejoin_runs_server_actions_once():
    rejoin, q0 = _rejoin_view_qa()
    rig = Rig({"candidate_rejoined": [rejoin]})
    await rig.driver.bootstrap(view("disconnected"))
    assert rig.client.events == [{"type": "candidate_rejoined"}]
    assert rig.said == [REJOIN, q0]  # welcome-back line comes from the server only
    assert rig.calls == []


async def test_rejoin_into_coding_switches_once():
    s, t = _coding_session()
    s.send(CandidateLeft(ts=t + 20))
    rejoin = _real_view(s, CandidateRejoined(ts=t + 60))
    rig = Rig({"candidate_rejoined": [rejoin]})
    await rig.driver.bootstrap(view("disconnected"))
    assert rig.calls == [("switch_mode", "code")]
    assert rig.said[0] == REJOIN


async def test_worker_restart_mid_session():
    s, q0 = _qa_session()
    left = _real_view(s, CandidateLeft(ts=T0 + 130))
    rejoined = _real_view(s, CandidateRejoined(ts=T0 + 200))
    rig = Rig({"candidate_left": [left], "candidate_rejoined": [rejoined]})
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.client.events == [{"type": "candidate_left"}, {"type": "candidate_rejoined"}]
    assert rig.said == [REJOIN, q0]  # actions of both responses ran, in order


async def test_worker_restart_mid_session_runs_actions_of_both_in_order():
    rig = Rig({"candidate_left": [view("disconnected", [{"say": "A"}])],
               "candidate_rejoined": [view("in_qa", [{"say": "B"}])]})
    await rig.driver.bootstrap(view("in_coding"))
    assert rig.said == ["A", "B"]


async def test_worker_restart_after_session_expired_ends():
    rig = Rig({"candidate_left": [view("completed", [{"say": THANKS}, {"end": True}])],
               "candidate_rejoined": [view("completed", [], ["'completed' does not accept this event"])]})
    await rig.driver.bootstrap(view("in_qa"))
    assert rig.client.events == [{"type": "candidate_left"}]  # session over: no rejoin
    assert rig.said == [THANKS]
    assert rig.calls == [("end",)]  # R21: exactly once
    assert rig.driver.ended


async def test_bootstrap_end_state_ends_once():
    rig = Rig()
    await rig.driver.bootstrap(view("awaiting_hr"))
    await rig.driver.bootstrap(view("completed"))
    assert rig.calls == [("end",)]
    assert rig.client.events == []


async def test_reconnect_sends_rejoined():
    rejoin, q0 = _rejoin_view_qa()
    rig = Rig({"candidate_rejoined": [rejoin]})
    await rig.driver.on_reconnected()
    assert rig.client.events == [{"type": "candidate_rejoined"}]
    assert rig.said == [REJOIN, q0]


async def test_a_late_rejoin_continues():
    """SOW-08: 13' away the candidate still continues; nothing ends the session."""
    s, _ = _qa_session()
    s.send(CandidateLeft(ts=T0 + 130))
    late = _real_view(s, CandidateRejoined(ts=T0 + 900))
    assert not late["rejected"] and {"end": True} not in late["actions"]


async def test_end_state_without_end_action_still_ends():
    # R21: the driver does not rely on the server having put {"end": True} in the actions.
    rig = Rig({"tick": [view("awaiting_hr", [{"say": "Tạm biệt"}])]})
    await rig.driver.tick_once()
    assert rig.said == ["Tạm biệt"]
    assert rig.calls == [("end",)]


# ---------- bootstrap failures and ordering ----------

BOOM = httpx.ConnectError("down")


async def test_bootstrap_send_is_resent_with_the_same_event_id():
    rig = Rig({"candidate_joined": [BOOM, BOOM, view("in_qa", [{"say": "Chào bạn"}])]}, ready=False)
    await rig.driver.bootstrap(view("scheduled"))
    assert [e["type"] for e in rig.client.events] == ["candidate_joined"] * 3
    assert len(set(rig.client.ids)) == 1 and rig.client.ids[0]  # one event, applied once
    assert rig.said == ["Chào bạn"] and rig.calls == []


@pytest.mark.parametrize("state,script", [
    ("scheduled", {"candidate_joined": [BOOM] * 5}),
    ("disconnected", {"candidate_rejoined": [BOOM] * 5}),
    ("in_qa", {"candidate_left": [BOOM] * 5}),
    ("in_coding", {"candidate_left": [view("disconnected")],
                   "candidate_rejoined": [BOOM] * 5}),
])
async def test_bootstrap_failures_never_end_the_call(state, script):
    """SOW-08: no failed line, no end — the bootstrap goes through once the server is back."""
    rig = Rig(script, ready=False)
    await rig.driver.bootstrap(view(state))
    assert rig.calls == [] and not rig.driver.ended
    assert rig.driver._ready.is_set()


async def test_a_worker_restarted_mid_phase_rejoins_so_the_question_is_read_again():
    rig = Rig({"candidate_left": [view("disconnected")]}, ready=False)
    await rig.driver.bootstrap(view("in_phase"))
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "candidate_rejoined"]


async def test_a_paused_session_waits_for_its_resume():
    rig = Rig(ready=False)
    await rig.driver.bootstrap(view("paused"))
    assert rig.client.events == []


async def test_bootstrap_holds_the_line_between_left_and_rejoined():
    rig = Rig(ready=False)
    rig.client.delay = 0.01
    await asyncio.gather(
        rig.driver.on_candidate_turn("x"),  # arrives first, must wait for the pair
        rig.driver.bootstrap(view("in_qa")),
    )
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "candidate_rejoined",
                                                      "candidate_spoke"]


async def test_no_tick_before_bootstrap_finishes():
    rig = Rig(ready=False)
    await rig.driver.tick_once()
    assert rig.client.events == []


# ---------- running actions ----------

async def test_says_allow_interruptions():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu 1"}, {"say": "Câu 2"}])]})
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.said == ["Câu 1", "Câu 2"]
    assert rig.session.interruptions == [True, True]


async def test_say_is_played_out_before_end():
    rig = Rig({"candidate_spoke": [view("completed", [{"say": "Cảm ơn"}, {"end": True}])]})
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.log == ["say:Cảm ơn", "playout", "end"]


async def test_say_waits_while_reminding():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminding.set()  # proctoring reminder in progress (R19)
    task = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.15)
    assert rig.said == [] and not task.done()
    rig.reminding.clear()
    await asyncio.wait_for(task, 2)
    assert rig.said == ["Câu hỏi"]


async def test_say_after_close_does_not_raise():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "A"}, {"say": "B"}, {"switch_mode": "code"}])]})
    rig.session.closed = True
    await rig.driver.on_candidate_turn(ANSWER)  # no exception
    assert rig.said == [] and rig.calls == []  # stops the run


async def test_switch_mode_runs_in_order_with_says():
    rig = Rig({"candidate_spoke": [view("in_coding", [{"say": "Sang phần code"}, {"switch_mode": "code"},
                                                      {"say": "Đề trên màn hình"}])]})
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.log == ["say:Sang phần code", "playout", "switch:code", "say:Đề trên màn hình", "playout"]


# ---------- ui actions ----------

UI_PROBLEM = {"ui": {"type": "ui:problem", "payload": {"index": 0, "total": 2, "deadline": 1000.0}}}
UI_WARN = {"ui": {"type": "ui:timer_warning", "payload": {"phase": "coding"}}}


async def test_worker_runs_ui_action():
    rig = Rig({"candidate_spoke": [view("in_coding", [UI_PROBLEM, {"say": "Bài 1"}, UI_WARN])]})
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.calls == [
        ("ui_command", "iv-1", "ui:problem", {"index": 0, "total": 2, "deadline": 1000.0}),
        ("ui_command", "iv-1", "ui:timer_warning", {"phase": "coding"})]
    assert rig.log == ["ui:ui:problem", "say:Bài 1", "playout", "ui:ui:timer_warning"]  # in order


async def test_ui_command_404_disables_ui_for_session(caplog):
    rig = Rig({"candidate_spoke": [view("in_coding", [UI_PROBLEM]), view("in_coding", [UI_WARN, UI_WARN])]})
    rig.backend.ui_result = None  # the backend has no ui-command endpoint yet
    with caplog.at_level(logging.WARNING):
        await rig.driver.on_candidate_turn(ANSWER)
        await rig.driver.on_candidate_turn(ANSWER)
    assert len(rig.calls) == 1  # one try, then the session stops calling
    assert sum("ui-command" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records) == 1


async def test_ui_command_failure_does_not_disable_ui(monkeypatch):
    monkeypatch.setattr(op, "UI_RETRY_S", 0)
    rig = Rig({"candidate_spoke": [view("in_coding", [UI_PROBLEM, UI_WARN])]})
    rig.backend.ui_result = False  # a transient error: the next ui action still tries
    await rig.driver.on_candidate_turn(ANSWER)
    assert len(rig.calls) == 4  # each action: one try plus one retry


async def test_ui_command_false_is_retried_once(monkeypatch):
    monkeypatch.setattr(op, "UI_RETRY_S", 0)
    rig = Rig({"candidate_spoke": [view("in_coding", [UI_PROBLEM, {"say": "Bài 2"}])]})
    rig.backend.ui_results = [False, True]  # 5xx / timeout once, then sent
    await rig.driver.on_candidate_turn(ANSWER)
    assert [c[2] for c in rig.calls] == ["ui:problem", "ui:problem"]
    assert rig.log == ["ui:ui:problem", "ui:ui:problem", "say:Bài 2", "playout"]  # retried before the line


async def test_ui_command_failing_twice_is_logged_and_skipped(monkeypatch, caplog):
    monkeypatch.setattr(op, "UI_RETRY_S", 0)
    rig = Rig({"candidate_spoke": [view("in_coding", [UI_PROBLEM, {"say": "Bài 2"}])]})
    rig.backend.ui_result = False
    with caplog.at_level(logging.ERROR):
        await rig.driver.on_candidate_turn(ANSWER)
    assert len(rig.calls) == 2 and rig.said == ["Bài 2"]  # no third try; the interview goes on
    assert any("ui:problem" in r.getMessage() and r.levelno == logging.ERROR for r in caplog.records)


async def test_ui_command_404_is_not_retried(monkeypatch):
    monkeypatch.setattr(op, "UI_RETRY_S", 0)
    rig = Rig()
    rig.backend.ui_result = None
    await rig.driver.run([UI_PROBLEM])
    assert len(rig.calls) == 1


async def test_ui_action_dropped_when_not_speaking():
    rig = Rig()
    await rig.driver.run([UI_PROBLEM, {"say": "x"}], speak=False)
    assert rig.calls == [] and rig.said == []


async def test_ui_action_does_not_block_end():
    rig = Rig()
    rig.backend.ui_result = None
    await rig.driver.run([UI_PROBLEM, {"end": True}])
    assert rig.calls == [("ui_command", "iv-1", "ui:problem", {"index": 0, "total": 2, "deadline": 1000.0}),
                         ("end",)]


# ---------- BackendClient.ui_command ----------

async def test_backend_ui_command_posts_type_and_payload(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    ok = await _backend_with(monkeypatch, handler).ui_command("iv-1", "ui:problem", {"index": 0})
    assert ok is True
    assert seen == [("POST", "/api/v1/interviews/iv-1/ui-command",
                     {"type": "ui:problem", "payload": {"index": 0}})]


async def test_backend_ui_command_404_returns_none(monkeypatch):
    backend = _backend_with(monkeypatch, lambda r: httpx.Response(404))
    assert await backend.ui_command("iv-1", "ui:problem", {}) is None


async def test_backend_ui_command_other_errors_return_false(monkeypatch):
    assert await _backend_with(monkeypatch, lambda r: httpx.Response(500)).ui_command("iv-1", "t", {}) is False

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert await _backend_with(monkeypatch, boom).ui_command("iv-1", "t", {}) is False


# ---------- candidate turns (R6) ----------

async def test_empty_turn_is_ignored():
    rig = Rig()
    await rig.driver.on_candidate_turn("   ")
    assert rig.client.events == []


async def test_turn_sends_text():
    rig = Rig()
    await rig.driver.on_candidate_turn("xin chào")
    assert rig.client.events == [{"type": "candidate_spoke", "text": "xin chào"}]


async def test_turn_send_is_logged_without_the_text(caplog):  # I3
    rig = Rig()
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("xin chào các bạn")
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert "candidate turn sent (16 chars)" in msgs
    assert not any("xin chào" in m for m in msgs)


async def test_a_failed_turn_is_resent_never_apologised_for_nor_ended():
    boom = httpx.ReadTimeout("slow")
    rig = Rig({"candidate_spoke": [boom] * 4 + [view("in_qa", [{"say": "Tiếp"}])]})
    await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke"] * 5
    assert len(set(rig.client.ids)) == 1  # the same event: the server applies it once
    assert rig.said == ["Tiếp"] and rig.calls == [] and not rig.driver.ended


async def test_kill_the_orchestrator_mid_answer_resumes_in_order_without_duplicates():
    """SOW-08 §6: events that happen while the server is down go out once it is back, in the
    order they happened, each with its own event_id; nothing ends."""
    rig = Rig(default_state="in_phase")
    await rig.driver._handle(view("in_phase"))
    down = {"left": 3}
    real_send = rig.client.send

    async def flaky(interview_id, event):
        if down["left"] > 0:
            down["left"] -= 1
            rig.client.events.append({k: v for k, v in event.items() if k != "event_id"})
            rig.client.ids.append(event.get("event_id"))
            raise httpx.ConnectError("orchestrator killed")
        return await real_send(interview_id, event)

    rig.client.send = flaky
    await asyncio.gather(
        rig.driver.on_candidate_turn("một", ts_start=1.0, ts_end=2.0),
        rig.driver.on_candidate_turn("hai", ts_start=3.0, ts_end=4.0),
        rig.driver.on_answer_done(),
    )
    delivered = [(e.get("text") or e["type"], i) for e, i in zip(rig.client.events, rig.client.ids)][3:]
    assert [d[0] for d in delivered] == ["một", "hai", "answer_done"]  # in order
    assert len({d[1] for d in delivered}) == 3  # each once
    assert {i for i in rig.client.ids[:3]} == {delivered[0][1]}  # the resends were of "một"
    assert rig.calls == [] and not rig.driver.ended


# ---------- tick (R7) ----------

async def test_no_tick_while_candidate_speaking():
    rig = Rig(busy=True)
    await rig.driver.tick_once()
    assert rig.client.events == []
    rig.busy = False
    await rig.driver.tick_once()
    assert rig.client.events == [{"type": "tick"}]


async def test_no_tick_while_agent_speaking():
    # I1: the silence clock must not run while the agent talks (generation + playout eat it)
    rig = Rig(agent_busy=True)
    await rig.driver.tick_once()
    assert rig.client.events == []
    rig.agent_is_busy = False
    await rig.driver.tick_once()
    assert rig.client.events == [{"type": "tick"}]


async def test_agent_busy_defaults_to_never_busy():
    rig = Rig()
    driver = OrchestratorDriver(
        rig.client, rig.backend, "iv-2", unreachable_s=60.0,
        reminding=rig.reminding, user_busy=lambda: False)
    driver._ready.set()
    await driver.tick_once()
    assert rig.client.events == [{"type": "tick"}]


async def test_tick_runs_actions():
    rig = Rig({"tick": [view("in_qa", [{"say": "Bạn còn đó không?"}])]})
    await rig.driver.tick_once()
    assert rig.said == ["Bạn còn đó không?"]


async def test_tick_failure_is_silent_and_not_resent():
    boom = httpx.ConnectError("down")
    rig = Rig({"tick": [boom, boom]}, unreachable_s=60)
    await rig.driver.tick_once()
    await rig.driver.tick_once()
    assert [e["type"] for e in rig.client.events] == ["tick", "tick"]  # the next tick is the retry
    assert rig.said == [] and rig.calls == []


async def test_tick_outage_shows_the_pause_after_unreachable_s_and_never_ends():
    boom = httpx.ConnectError("down")
    rig = Rig({"tick": [boom] * 4}, unreachable_s=60)
    await rig.driver.tick_once()  # t=0: outage starts
    rig.clock.t = 59
    await rig.driver.tick_once()
    assert rig.calls == []
    rig.clock.t = 60
    await rig.driver.tick_once()
    rig.clock.t = 3600
    await rig.driver.tick_once()  # an hour later: still only the pause, shown once
    assert rig.calls == [("ui_command", "iv-1", "ui:paused", {"reason": PAUSE_REASON})]
    assert not rig.driver.ended
    await rig.driver.tick_once()  # the server is back
    assert rig.calls[-1] == ("ui_command", "iv-1", "ui:resumed", {})


async def test_tick_success_resets_outage_mark():
    boom = httpx.ConnectError("down")
    rig = Rig({"tick": [boom, view("in_qa"), boom]}, unreachable_s=60)
    await rig.driver.tick_once()
    rig.clock.t = 50
    await rig.driver.tick_once()  # ok: mark reset
    rig.clock.t = 100
    await rig.driver.tick_once()  # new outage starts at t=100
    assert rig.calls == []


async def test_any_successful_send_resets_the_tick_outage_mark():
    rig = Rig({"tick": [BOOM, BOOM]}, unreachable_s=60)
    await rig.driver.tick_once()  # outage starts at t=0
    rig.clock.t = 50
    await rig.driver.on_candidate_turn(ANSWER)  # the server answered: reachable again
    rig.clock.t = 100
    await rig.driver.tick_once()  # a new outage starts here, 100 s after the first
    assert rig.calls == []


async def test_no_tick_while_an_event_is_being_resent():
    rig = Rig()
    rig.driver._down_since = 0.0  # an outage is on
    async with rig.driver._send_lock:  # and an event holds the line, being resent
        await rig.driver.tick_once()
    assert rig.client.events == []


# ---------- STT failure → pending_offline (task 3.12) ----------

async def test_an_answer_after_an_stt_failure_is_marked_for_batch_stt():
    rig = Rig()
    saved: list[dict] = []

    async def save(session_id, answer):
        saved.append(answer)
        return True

    rig.backend.save_answer = save
    await rig.driver.run([{"save_answer": {"question_id": "q:0"}}])
    rig.driver.note_stt_error()
    await rig.driver.run([{"save_answer": {"question_id": "q:1"}}])
    await rig.driver.run([{"save_answer": {"question_id": "q:2"}}])
    assert [a["transcript_status"] for a in saved] == ["live", "pending_offline", "live"]


# ---------- end / leave ----------

async def test_external_end_stops_forwarding():
    rig = Rig()
    rig.driver.mark_ended()
    await rig.driver.on_candidate_turn(ANSWER)
    await rig.driver.tick_once()
    await rig.driver.on_reconnected()
    assert rig.client.events == []
    assert rig.calls == []  # VoxHire ended the session itself (R14)
    assert rig.driver.ended


async def test_left_sent_when_candidate_drops():
    rig = Rig()
    await rig.driver.on_session_closed()
    assert rig.client.events == [{"type": "candidate_left"}]
    assert rig.driver.ended


async def test_left_failure_is_ignored():
    rig = Rig({"candidate_left": [httpx.ConnectError("down")]})
    await rig.driver.on_session_closed()
    assert rig.driver.ended


async def test_left_not_sent_after_own_end():
    rig = Rig({"candidate_spoke": [view("completed", [{"say": THANKS}, {"end": True}])]})
    await rig.driver.on_candidate_turn(ANSWER)
    await rig.driver.on_session_closed()
    assert rig.client.events == [{"type": "candidate_spoke", "text": ANSWER}]


async def test_terminal_response_in_flight_still_ends_after_session_closed():
    rig = Rig({"candidate_spoke": [view("completed", [{"say": THANKS}, {"end": True}])]})
    rig.reminding.set()  # holds the say so the close lands in the middle of the run
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    while not rig.client.events:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # the turn response is in, the say is waiting
    await rig.driver.on_session_closed()
    rig.reminding.clear()
    await asyncio.wait_for(turn, 2)
    assert rig.said == []  # the room is gone: no speech
    assert rig.calls == [("end",)]  # but the interview is still ended, once


async def test_end_after_session_closed_goes_through_once():
    rig = Rig({"candidate_left": [view("awaiting_hr")]})
    await rig.driver.on_session_closed()
    assert rig.calls == []  # response of the left event is not acted on
    await rig.driver.run([{"end": True}])
    await rig.driver.run([{"end": True}])
    assert rig.calls == [("end",)]


async def test_reminding_wait_is_capped(monkeypatch):
    monkeypatch.setattr(op, "_REMINDING_MAX_S", 0.1)
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminding.set()  # never cleared
    await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 2)
    assert rig.said == ["Câu hỏi"]


@pytest.mark.parametrize("call,bad_event", [
    (lambda d: d.bootstrap(view("scheduled")), "candidate_joined"),
    (lambda d: d.on_candidate_turn(ANSWER), "candidate_spoke"),
    (lambda d: d.tick_once(), "tick"),
    (lambda d: d.on_reconnected(), "candidate_rejoined"),
])
async def test_entry_points_never_raise_on_unexpected_responses(call, bad_event):
    rig = Rig({bad_event: ["oops"]}, ready=True)  # a str is not a view: _handle blows up
    await call(rig.driver)
    assert rig.client.events[-1]["type"] == bad_event  # it did reach the response handling
    assert rig.driver._ready.is_set()


async def test_session_closed_never_raises():
    rig = Rig({"candidate_left": ["oops"]}, ready=True)
    await rig.driver.on_session_closed()
    assert rig.driver.ended


async def test_no_worker_decided_end_after_the_candidate_left():
    boom = httpx.ReadTimeout("slow")
    rig = Rig({"candidate_spoke": [boom] * 5, "tick": [boom] * 2})
    for _ in range(3):
        await rig.driver.on_candidate_turn(ANSWER)
        await rig.driver.tick_once()
    rig.session.said.clear()
    await rig.driver.on_session_closed()
    await rig.driver.on_candidate_turn(ANSWER)  # ignored: ended
    assert rig.calls == [] and rig.said == []


async def test_failed_turn_in_flight_when_candidate_leaves_does_not_end():
    class Slow(FakeClient):
        async def send(self, interview_id, event):
            if event["type"] == "candidate_spoke":
                await asyncio.sleep(0.1)
                raise httpx.ReadTimeout("slow")
            return await super().send(interview_id, event)

    rig = Rig()  # the turn keeps failing: it is resent until the call closes
    rig.client = rig.driver._client = Slow()
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.02)
    await rig.driver.on_session_closed()  # waits for the send lock, then marks ended
    await asyncio.wait_for(turn, 2)
    assert rig.calls == [] and rig.said == []


async def test_tick_outage_in_flight_when_candidate_leaves_does_not_end():
    class Slow(FakeClient):
        async def send(self, interview_id, event):
            if event["type"] == "tick":
                await asyncio.sleep(0.1)
                raise httpx.ReadTimeout("slow")
            return await super().send(interview_id, event)

    rig = Rig(unreachable_s=0)  # the first failed tick would end the call
    rig.client = rig.driver._client = Slow()
    tick = asyncio.create_task(rig.driver.tick_once())
    await asyncio.sleep(0.02)
    await rig.driver.on_session_closed()
    await asyncio.wait_for(tick, 2)
    assert rig.calls == []


async def test_network_drop_sends_left_without_ending_and_pauses_ticks():
    rig = Rig()
    await rig.driver.on_dropped()
    assert rig.client.events == [{"type": "candidate_left"}]
    assert rig.driver.away and not rig.driver.ended
    await rig.driver.tick_once()  # away: no tick goes out
    assert rig.client.events == [{"type": "candidate_left"}]


async def test_reconnect_after_drop_sends_rejoined_and_clears_away():
    rig = Rig()
    await rig.driver.on_dropped()
    await rig.driver.on_reconnected()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "candidate_rejoined"]
    assert not rig.driver.away
    await rig.driver.tick_once()
    assert rig.client.events[-1] == {"type": "tick"}


async def test_session_closed_after_drop_does_not_resend_left():
    rig = Rig()
    await rig.driver.on_dropped()
    await rig.driver.on_session_closed()
    assert [e["type"] for e in rig.client.events] == ["candidate_left"]
    assert rig.driver.ended


async def test_drop_with_terminal_response_ends_once():
    rig = Rig({"candidate_left": [view("awaiting_hr")]})
    await rig.driver.on_dropped()
    assert rig.calls == [("end",)]  # R21: an end state always ends the call
    await rig.driver.on_session_closed()
    assert rig.calls == [("end",)]


async def test_drop_after_end_sends_nothing():
    rig = Rig()
    rig.driver.mark_ended()
    await rig.driver.on_dropped()
    assert rig.client.events == [] and not rig.driver.away


async def test_drop_never_raises():
    rig = Rig({"candidate_left": [httpx.ConnectError("down")]})
    await rig.driver.on_dropped()
    assert rig.driver.away and not rig.driver.ended


async def test_away_timeout_sends_one_tick_so_hr_is_told_and_never_ends():
    """SOW-08: the worker leaves a long-gone candidate's room; the session stays disconnected."""
    rig = Rig({"tick": [view("disconnected")]})
    await rig.driver.on_dropped()
    await rig.driver.tick_once()  # away: nothing
    assert [e["type"] for e in rig.client.events] == ["candidate_left"]
    await rig.driver.on_away_timeout()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "tick"]
    assert rig.calls == [] and "candidate_rejoined" not in [e["type"] for e in rig.client.events]
    await rig.driver.on_session_closed()  # the drop's left already reached the server
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "tick"]
    assert rig.calls == []


async def test_away_timeout_tick_is_not_resent_and_never_raises():
    rig = Rig({"tick": [httpx.ConnectError("down")]})
    await rig.driver.on_dropped()
    await rig.driver.on_away_timeout()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "tick"]
    rig = Rig({"tick": ["oops"]})
    await rig.driver.on_away_timeout()  # bad reply: logged, not raised
    rig.driver.mark_ended()
    rig.client.events.clear()
    await rig.driver.on_away_timeout()
    assert rig.client.events == []


async def test_a_terminal_reply_after_the_away_timeout_still_ends_once():
    rig = Rig({"tick": [view("canceled")]})  # HR canceled meanwhile
    await rig.driver.on_dropped()
    await rig.driver.on_away_timeout()
    assert rig.calls == [("end",)]


async def test_the_drop_left_is_resent_until_delivered_and_not_again_on_close():
    rig = Rig({"candidate_left": [httpx.ConnectError("down")]})
    await rig.driver.on_dropped()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "candidate_left"]
    assert len(set(rig.client.ids)) == 1
    await rig.driver.on_session_closed()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "candidate_left"]


async def test_left_after_a_rejoin_is_sent_again_on_close():
    rig = Rig()
    await rig.driver.on_dropped()
    await rig.driver.on_reconnected()
    await rig.driver.on_session_closed()
    assert [e["type"] for e in rig.client.events] == [
        "candidate_left", "candidate_rejoined", "candidate_left"]


class GatedClient(FakeClient):
    """``candidate_spoke`` blocks until ``gate`` is set: a slow LLM turn holding the send lock."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()

    async def send(self, interview_id: str, event: dict) -> dict:
        if event["type"] == "candidate_spoke":
            self.events.append(event)
            await self.gate.wait()
            return view(self.default_state)
        return await super().send(interview_id, event)


async def test_close_does_not_wait_on_busy_send(monkeypatch):
    monkeypatch.setattr(op, "CLOSE_LOCK_WAIT_S", 0.01)  # the real 0.5 s is not worth waiting for
    rig = Rig()
    rig.client = GatedClient()
    rig.driver._client = rig.client
    turn = asyncio.ensure_future(rig.driver.on_candidate_turn(ANSWER))
    while not rig.client.events:  # the slow turn now holds the send lock
        await asyncio.sleep(0)
    await asyncio.wait_for(rig.driver.on_session_closed(), 1)  # I2: returns, does not queue
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke"]  # no candidate_left
    assert rig.driver.ended
    rig.client.gate.set()
    await turn
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke"]


async def test_close_sends_left_when_idle():
    rig = Rig()
    await rig.driver.on_session_closed()
    assert rig.client.events == [{"type": "candidate_left"}]
    assert not rig.driver._send_lock.locked()  # the lock taken with a timeout is released


async def test_disconnected_reply_while_present_self_heals():
    rig = Rig({"candidate_spoke": [view("disconnected", rejected=["not accepted"])]})
    await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "candidate_rejoined"]


async def test_self_heal_not_repeated():
    rig = Rig(default_state="disconnected")  # the server keeps answering disconnected
    await rig.driver.on_candidate_turn(ANSWER)
    await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events].count("candidate_rejoined") == 1


async def test_self_heal_rearms_after_the_session_recovers():
    rig = Rig({"candidate_spoke": [view("disconnected"), view("in_qa"), view("disconnected")]})
    for _ in range(3):
        await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events].count("candidate_rejoined") == 2


async def test_failed_heal_send_is_resent_at_once():
    rig = Rig({"candidate_spoke": [view("disconnected"), view("disconnected")],
               "candidate_rejoined": [RuntimeError("down")]})  # the first heal send fails
    await rig.driver.on_candidate_turn(ANSWER)
    await rig.driver.on_candidate_turn(ANSWER)
    # SOW-08: the failed heal is resent at once; it recovered, so the next fall heals again
    assert [e["type"] for e in rig.client.events] == [
        "candidate_spoke", "candidate_rejoined", "candidate_rejoined", "candidate_spoke",
        "candidate_rejoined"]


async def test_no_self_heal_while_away():
    rig = Rig({"candidate_left": [view("disconnected")], "tick": [view("disconnected")],
               "candidate_spoke": [view("disconnected")]})
    await rig.driver.on_dropped()  # away: disconnected is the expected state
    await rig.driver.on_candidate_turn(ANSWER)  # a turn reply landing after the drop: no heal either
    await rig.driver.on_away_timeout()  # still away: a tick reply must not rejoin either
    types = [e["type"] for e in rig.client.events]
    assert "tick" in types  # the expiry tick was really sent
    assert "candidate_rejoined" not in types


async def test_no_self_heal_after_end():
    rig = Rig({"candidate_spoke": [view("disconnected")]})
    rig.driver.mark_ended()
    await rig.driver._handle(view("disconnected"))
    assert rig.client.events == []


async def test_bootstrap_left_reply_does_not_trigger_self_heal():
    rig = Rig({"candidate_left": [view("disconnected")]})
    await rig.driver.bootstrap(view("in_qa"))  # R20: left then rejoined, the left reply is disconnected
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "candidate_rejoined"]


async def test_away_timeout_does_not_speak_to_an_empty_room():
    rig = Rig({"tick": [view("in_qa", [{"say": "Bạn còn đó không?"}, {"switch_mode": "code"}])]})
    await rig.driver.on_dropped()
    await rig.driver.on_away_timeout()
    assert rig.said == [] and rig.calls == []


async def test_away_timeout_terminal_reply_ends_without_speaking():
    rig = Rig({"tick": [view("completed", [{"say": THANKS}, {"end": True}])]})
    await rig.driver.on_dropped()
    await rig.driver.on_away_timeout()
    assert rig.said == [] and rig.calls == [("end",)]


async def test_close_during_a_terminal_say_still_ends_once_without_left():
    rig = Rig({"tick": [view("completed", [{"say": THANKS}, {"end": True}])]})
    rig.reminding.set()  # holds the closing say, so the cancel lands inside it
    tick = asyncio.create_task(rig.driver.tick_once())
    while not rig.client.events:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    tick.cancel()  # the wiring cancels a slow tick when the session closes
    await asyncio.gather(tick, return_exceptions=True)
    assert rig.calls == []  # the trailing end never ran
    await rig.driver.on_session_closed()
    assert rig.calls == [("end",)]
    assert [e["type"] for e in rig.client.events] == ["tick"]  # no candidate_left
    await rig.driver.on_session_closed()
    assert rig.calls == [("end",)]


async def test_cancel_during_end_interview_still_ends_exactly_once():
    rig = Rig({"tick": [view("completed", [{"end": True}])]})
    finished = []

    async def slow_end(interview_id: str) -> bool:
        rig.calls.append(("end",))
        await asyncio.sleep(0.1)
        finished.append(1)
        return True

    rig.backend.end_interview = slow_end
    tick = asyncio.create_task(rig.driver.tick_once())
    while not rig.calls:
        await asyncio.sleep(0.01)
    tick.cancel()
    await asyncio.gather(tick, return_exceptions=True)
    await rig.driver.on_session_closed()
    await asyncio.sleep(0.2)
    assert finished == [1] and rig.calls == [("end",)]  # the shielded end completed, once
    assert [e["type"] for e in rig.client.events] == ["tick"]


async def test_session_closed_waits_for_the_end_still_in_flight():
    rig = Rig({"tick": [view("completed", [{"end": True}])]})
    finished = []

    async def slow_end(interview_id: str) -> bool:
        rig.calls.append(("end",))
        await asyncio.sleep(0.1)
        finished.append(1)
        return True

    rig.backend.end_interview = slow_end
    tick = asyncio.create_task(rig.driver.tick_once())
    while not rig.calls:
        await asyncio.sleep(0.01)
    tick.cancel()
    await asyncio.gather(tick, return_exceptions=True)
    assert finished == []  # still in flight
    await rig.driver.on_session_closed()
    assert finished == [1] and rig.calls == [("end",)]  # done before on_session_closed returned


async def test_end_is_retried_once_when_the_backend_returns_false(monkeypatch):
    monkeypatch.setattr(op, "END_RETRY_S", 0.01)
    rig = Rig({"candidate_spoke": [view("completed", [{"end": True}])]})
    answers = [False, True]

    async def flaky_end(interview_id: str) -> bool:
        rig.calls.append(("end",))
        return answers.pop(0)

    rig.backend.end_interview = flaky_end
    await rig.driver.on_candidate_turn(ANSWER)
    await rig.driver.run([{"end": True}])  # still one logical end
    assert rig.calls == [("end",), ("end",)]


async def test_end_failing_twice_logs_an_error(monkeypatch, caplog):
    monkeypatch.setattr(op, "END_RETRY_S", 0.01)
    rig = Rig({"candidate_spoke": [view("completed", [{"end": True}])]})

    async def failing_end(interview_id: str) -> bool:
        rig.calls.append(("end",))
        return False

    rig.backend.end_interview = failing_end
    with caplog.at_level("ERROR"):
        await rig.driver.on_candidate_turn(ANSWER)
    assert rig.calls == [("end",), ("end",)]
    assert any("iv-1" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)


async def test_waiting_for_bootstrap_is_capped(monkeypatch):
    monkeypatch.setattr(op, "_READY_MAX_S", 0.1)
    rig = Rig(ready=False)  # bootstrap never called
    await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 2)
    assert rig.client.events == [{"type": "candidate_spoke", "text": ANSWER}]


async def test_events_are_sent_in_order():
    rig = Rig()
    rig.client.delay = 0.01
    await asyncio.gather(
        rig.driver.on_candidate_turn("một"),
        rig.driver.tick_once(),
        rig.driver.on_candidate_turn("hai"),
    )
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "tick", "candidate_spoke"]
    assert rig.client.max_in_flight == 1


# ---------- OrchestratorClient (HTTP) ----------

def _client(handler) -> OrchestratorClient:
    return OrchestratorClient("http://orch:8000/", transport=httpx.MockTransport(handler))


async def test_client_posts_session_and_events():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json=view("scheduled"))

    client = _client(handler)
    assert (await client.create_session({"interview_id": "iv-1"}))["state"] == "scheduled"
    await client.send("iv-1", {"type": "tick"})
    assert [(m, p) for m, p, _ in seen] == [("POST", "/sessions"), ("POST", "/sessions/iv-1/events")]
    assert seen[1][2] == b'{"type":"tick"}'


async def test_client_raises_on_http_error():
    client = _client(lambda r: httpx.Response(422, json={"detail": "bad"}))
    with pytest.raises(httpx.HTTPStatusError):
        await client.send("iv-1", {"type": "tick"})


def test_client_default_timeout_covers_three_turns_plus_lock_wait():
    assert OrchestratorClient("http://x")._timeout == 75.0


# ---------- BackendClient.switch_mode ----------

def _backend_with(monkeypatch, handler):
    from app.infra.backend_client import BackendClient

    real = httpx.AsyncClient
    monkeypatch.setattr(
        "app.infra.backend_client.httpx.AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return BackendClient("http://backend/")


async def test_backend_switch_mode_posts_mode_as_query(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={})

    assert await _backend_with(monkeypatch, handler).switch_mode("iv-1", "code") is True
    assert seen == [("POST", "/api/v1/interviews/iv-1/switch-mode", {"mode": "code"})]


async def test_backend_switch_mode_failure_returns_false(monkeypatch):
    backend = _backend_with(monkeypatch, lambda r: httpx.Response(500))
    assert await backend.switch_mode("iv-1", "code") is False


# ---------- R6: the silence clock counts from the end of playout ----------

async def test_playout_reported_after_says():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu 1"}, {"say": "Câu 2"}])]}, report_playout=True)
    await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "agent_spoke"]


async def test_no_playout_event_without_say_or_when_off():
    quiet = Rig({"candidate_spoke": [view("in_qa", [{"switch_mode": "code"}])]}, report_playout=True)
    await quiet.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in quiet.client.events] == ["candidate_spoke"]  # nothing was said
    off = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu 1"}])]})
    await off.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in off.client.events] == ["candidate_spoke"]  # flag off: as before
    ended = Rig({"candidate_spoke": [view("completed", [{"say": "Cảm ơn"}, {"end": True}])]},
                report_playout=True)
    await ended.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in ended.client.events] == ["candidate_spoke"]  # the call ended


async def test_reminder_end_reports_playout():
    rig = Rig(report_playout=True)
    rig.reminding.set()
    await rig.driver.tick_once()
    assert rig.client.events == []  # a reminder is speaking: no tick, not even a plain one
    rig.reminding.clear()
    await rig.driver.tick_once()
    assert rig.client.events == [{"type": "agent_spoke"}]  # in place of that tick
    await rig.driver.tick_once()
    assert rig.client.events[1:] == [{"type": "tick"}]  # back to normal ticks
    off = Rig()
    off.reminding.set()
    await off.driver.tick_once()
    off.reminding.clear()
    await off.driver.tick_once()
    assert off.client.events == [{"type": "tick"}, {"type": "tick"}]  # flag off: ticks as before


async def test_reminder_report_waits_for_the_candidate_to_stop():
    rig = Rig(report_playout=True)
    rig.reminding.set()
    await rig.driver.tick_once()
    rig.reminding.clear()
    rig.busy = True
    await rig.driver.tick_once()
    assert rig.client.events == []  # still held back: the candidate is talking
    rig.busy = False
    await rig.driver.tick_once()
    assert rig.client.events == [{"type": "agent_spoke"}]


# ---------- R8: a line cut by a proctoring reminder is replayed once ----------

PROBLEM = "Bài 1: Hãy dùng vòng lặp để tính tổng"


async def test_say_cut_by_reminder_is_replayed(caplog):
    rig = Rig({"candidate_spoke": [view("in_coding", [{"say": PROBLEM}])]})
    rig.session.cut, rig.session.cut_by_reminder = [True], True
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 3)
    assert rig.said == [PROBLEM, PROBLEM]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and PROBLEM not in warnings[0].getMessage()  # no candidate/agent text


async def test_replay_waits_for_the_reminder_to_finish():
    rig = Rig({"candidate_spoke": [view("in_coding", [{"say": PROBLEM}])]})
    rig.session.cut, rig.session.cut_by_reminder, rig.session.reminder_s = [True], True, 0.3
    task = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.15)
    assert rig.said == [PROBLEM] and not task.done()  # the reminder still holds the line
    await asyncio.wait_for(task, 3)
    assert rig.said == [PROBLEM, PROBLEM]


async def test_cut_say_replayed_at_most_once():
    rig = Rig({"candidate_spoke": [view("in_coding", [{"say": PROBLEM}, {"say": "Dòng sau"}])]})
    rig.session.cut, rig.session.cut_by_reminder = [True, True], True  # the replay is cut as well
    await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 3)
    assert rig.said == [PROBLEM, PROBLEM, "Dòng sau"]  # two plays of the line, then the run goes on


async def test_say_cut_by_candidate_is_logged_not_replayed(caplog):
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.session.cut = [True]  # the candidate talked over it: the reminder flag is not set
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn(ANSWER)
    assert rig.said == ["Câu hỏi"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(r.levelno == logging.INFO and "candidate" in r.getMessage() for r in caplog.records)


async def test_no_replay_after_end():
    rig = Rig({"candidate_spoke": [view("in_coding", [{"say": PROBLEM}])]})
    rig.session.cut, rig.session.cut_by_reminder = [True], True
    rig.session.on_cut = lambda: setattr(rig.driver, "ended", True)  # the call ends during the reminder
    await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 3)
    assert rig.said == [PROBLEM]


async def test_stale_replay_is_skipped_when_a_newer_response_is_pending(caplog):
    # M1: a tick's line is cut by a reminder; a candidate_spoke reply lands during the reminder
    rig = Rig({"tick": [view("in_qa", [{"say": "Câu 3?"}])],
               "candidate_spoke": [view("in_qa", [{"say": "Câu 4?"}])]}, report_playout=True)
    rig.session.cut, rig.session.cut_by_reminder, rig.session.reminder_s = [True], True, 0.3
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        tick = asyncio.create_task(rig.driver.tick_once())
        await asyncio.sleep(0.1)  # the line is cut, the reminder holds the line
        turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
        await asyncio.wait_for(asyncio.gather(tick, turn), 3)
    assert rig.said == ["Câu 3?", "Câu 4?"]
    assert any("newer response pending" in r.getMessage() and r.levelno == logging.INFO
               for r in caplog.records)
    assert not any("Câu" in r.getMessage() for r in caplog.records)


async def test_ui_only_response_does_not_block_the_replay():
    # M6: a response without a say (only ui:timer_warning) is not a newer line: the cut line still replays
    rig = Rig({"tick": [view("in_qa", [{"say": "Câu 3?"}])],
               "candidate_spoke": [view("in_qa", [UI_WARN])]}, report_playout=True)
    rig.session.cut, rig.session.cut_by_reminder, rig.session.reminder_s = [True], True, 0.3
    tick = asyncio.create_task(rig.driver.tick_once())
    await asyncio.sleep(0.1)  # the line is cut, the reminder holds the line
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.wait_for(asyncio.gather(tick, turn), 3)
    assert rig.said == ["Câu 3?", "Câu 3?"]
    assert ("ui_command", "iv-1", "ui:timer_warning", {"phase": "coding"}) in rig.calls


async def test_tick_is_skipped_during_a_multi_say_run_only_when_reporting():
    # M2: a tick between two lines of a run must not start the silence clock too early
    async def ticks_during_run(report: bool) -> list[dict]:
        rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "A"}, {"say": "B"}])]}, report_playout=report)
        rig.session.playout_s = 0.1
        turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
        await asyncio.sleep(0.05)  # inside the first line
        await rig.driver.tick_once()
        await asyncio.sleep(0.1)  # in the gap or inside the second line
        await rig.driver.tick_once()
        await asyncio.wait_for(turn, 3)
        return rig.client.events

    on = await ticks_during_run(True)
    assert [e["type"] for e in on] == ["candidate_spoke", "agent_spoke"]  # no tick in the run
    off = await ticks_during_run(False)
    assert [e["type"] for e in off] == ["candidate_spoke", "tick", "tick"]  # flag off: as before


async def test_one_agent_spoke_follows_a_replayed_line():
    # M5: the reminder seen by tick_once and the replay's own report must not send two agent_spoke
    rig = Rig({"candidate_spoke": [view("in_coding", [{"say": PROBLEM}])]}, report_playout=True)
    rig.session.cut, rig.session.cut_by_reminder = [True], True
    rig.reminding.set()
    await rig.driver.tick_once()  # the reminder is seen: the next tick would report it
    rig.reminding.clear()
    await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 3)
    assert rig.said == [PROBLEM, PROBLEM]
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "agent_spoke"]
    await rig.driver.tick_once()
    assert [e["type"] for e in rig.client.events][-1] == "tick"  # not a second agent_spoke


# ---------- on_view: every server view reaches the room mirror ----------

async def test_every_view_reaches_on_view_including_bootstrap_and_ticks():
    seen: list[str] = []
    rig = Rig({"tick": [{**view("in_qa"), "progress": {"phase": "qa"}}]})
    rig.driver.on_view = lambda v: seen.append(v["state"])
    await rig.driver.bootstrap(view("scheduled"))  # the create view, then candidate_joined's reply
    await rig.driver.tick_once()
    assert seen == ["scheduled", "in_qa", "in_qa"]


async def test_a_failing_on_view_never_breaks_the_call():
    rig = Rig()

    def boom(_v):
        raise RuntimeError("screen hint failed")

    rig.driver.on_view = boom
    await rig.driver.bootstrap(view("scheduled"))
    assert rig.client.events == [{"type": "candidate_joined"}]



# ---------- session flow actions (task 3.6) ----------

async def test_play_and_say_line_are_spoken_and_answers_are_saved_even_offline():
    rig = Rig()
    await rig.driver.run([{"play": {"question_id": "q:0", "text": "Q1?", "audio_key": None}},
                          {"say_line": {"line_id": "are_you_done", "text": "Xong chưa?", "audio_key": None}}])
    assert rig.said == ["Q1?", "Xong chưa?"]
    await rig.driver.run([{"save_answer": {"question_id": "q:0"}}], speak=False)  # nobody in the room
    assert ("save_answer", "iv-1", "q:0") in rig.calls


# ---------- answer timing from the worker (task 3.10) ----------

async def test_in_the_phase_flow_a_turn_is_a_timed_speech_fragment():
    rig = Rig(default_state="in_phase")
    await rig.driver._handle(view("in_phase"))  # the driver learns the session state
    await rig.driver.on_candidate_turn("Em xem kế hoạch", ts_start=100.0, ts_end=104.5)
    assert rig.client.events[-1] == {"type": "speech_fragment", "text": "Em xem kế hoạch",
                                     "ts_start": 100.0, "ts_end": 104.5}


async def test_outside_the_phase_flow_a_turn_stays_candidate_spoke():
    rig = Rig(default_state="in_qa")
    await rig.driver._handle(view("in_qa"))
    await rig.driver.on_candidate_turn("hello", ts_start=1.0, ts_end=2.0)
    assert rig.client.events[-1] == {"type": "candidate_spoke", "text": "hello"}


async def test_speech_started_and_done_are_sent_only_in_the_phase_flow():
    rig = Rig(default_state="in_phase")  # the fake Orchestrator answers in_phase
    await rig.driver._handle(view("in_qa"))
    await rig.driver.on_speech_started()
    await rig.driver.on_answer_done()
    assert rig.client.events == []
    await rig.driver._handle(view("in_phase"))
    await rig.driver.on_speech_started()
    await rig.driver.on_answer_done()
    assert [e["type"] for e in rig.client.events] == ["speech_started", "answer_done"]


# ---------- TTS failure → text on screen (task 3.11) ----------

async def test_a_line_tts_cannot_speak_is_shown_and_reported_and_the_call_goes_on():
    rig = Rig(default_state="in_phase")
    real_say = rig.session.say

    def failing_say(text, allow_interruptions=True):
        handle = real_say(text, allow_interruptions)
        rig.driver.note_tts_error()  # LiveKit's error hook fires while the line plays
        return handle

    rig.session.say = failing_say
    spoke = await asyncio.wait_for(
        rig.driver.run([{"play": {"question_id": "q:0", "text": "Q1?", "audio_key": None}}]), 2)
    await asyncio.sleep(0.05)  # the report is sent once run() released its lock
    assert spoke is True and not rig.driver.ended
    assert ("ui_command", "iv-1", "ui:show_text", {"text": "Q1?"}) in rig.calls
    assert {"type": "tts_failed", "line_id": "q:0"} in rig.client.events


async def test_a_spoken_line_does_not_show_text():
    rig = Rig()
    await rig.driver.run([{"say_line": {"line_id": "are_you_done", "text": "Xong chưa?", "audio_key": None}}])
    assert not any(c[0] == "ui_command" for c in rig.calls)


async def test_a_failed_answer_save_is_resent_and_a_missing_endpoint_is_not(caplog):
    rig = Rig()
    results = [False, False, True]
    tries: list[str] = []

    async def save(session_id, answer):
        tries.append(answer["question_id"])
        return results.pop(0) if results else None

    rig.backend.save_answer = save
    await rig.driver.run([{"save_answer": {"question_id": "q:0"}}])
    assert tries == ["q:0"] * 3
    await rig.driver.run([{"save_answer": {"question_id": "q:1"}}])  # None: no endpoint, once
    assert tries == ["q:0"] * 3 + ["q:1"]

    async def down(session_id, answer):
        tries.append("down")
        return False

    rig.backend.save_answer = down
    with caplog.at_level(logging.ERROR):
        await rig.driver.run([{"save_answer": {"question_id": "q:2"}}])
    assert tries.count("down") == 4
    assert any("q:2" in r.getMessage() for r in caplog.records)



# ---------- cached question audio (task 3.14) ----------

def _wav(seconds: float = 0.1, rate: int = 24000) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x01" * int(rate * seconds))
    return buf.getvalue()


async def test_a_question_with_cached_audio_is_played_from_it_without_tts():
    rig = Rig()
    rig.backend.audio_results = [_wav()]
    await rig.driver.run([{"play": {"question_id": "q:0", "text": "Q1?", "audio_key": "tts/vi/a.wav"}}])
    assert rig.said == ["Q1?"] and rig.session.audio[0] is not None
    frames = [f async for f in rig.session.audio[0]]
    assert sum(f.samples_per_channel for f in frames) == 2400 and frames[0].sample_rate == 24000


async def test_cached_audio_is_fetched_again_then_live_tts_takes_over():
    rig = Rig()
    await rig.driver.run([{"play": {"question_id": "q:0", "text": "Q1?", "audio_key": "tts/vi/a.wav"}}])
    assert [c for c in rig.calls if c[0] == "fetch_audio"] == [("fetch_audio", "tts/vi/a.wav")] * 4
    assert rig.said == ["Q1?"] and rig.session.audio == [None]  # live TTS


async def test_unusable_cached_audio_goes_to_live_tts_at_once():
    rig = Rig()
    rig.backend.audio_results = [b"ID3 not a wav"]
    await rig.driver.run([{"play": {"question_id": "q:0", "text": "Q1?", "audio_key": "tts/vi/a.wav"}}])
    assert len([c for c in rig.calls if c[0] == "fetch_audio"]) == 1
    assert rig.session.audio == [None]


async def test_a_line_without_audio_is_never_fetched():
    rig = Rig()
    await rig.driver.run([{"play": {"question_id": "q:0", "text": "Q1?", "audio_key": None}}])
    assert not [c for c in rig.calls if c[0] == "fetch_audio"] and rig.session.audio == [None]
