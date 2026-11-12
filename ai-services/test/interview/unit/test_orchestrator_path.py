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
    APOLOGY,
    OrchestratorClient,
    OrchestratorDriver,
    OrchestratorUnavailable,
    supersede,
)
from app.contracts import (
    CandidateJoined,
    CandidateLeft,
    CandidateMic,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    PartSubmitted,
    PrecheckResult,
    QuizAnswered,
    Tick,
    Variant,
)
from app.orchestrator.actions import FAILED_LINE, actions_from_trace
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.fsm import MIC_BACK, MIC_OFF, REJOIN, THANKS
from app.orchestrator.graph import Session
from test.orchestrator.factories import T0, make_request

ANSWER = "Em sẽ xem kế hoạch thực thi của truy vấn rồi thêm chỉ mục phù hợp"


# ---------- fakes ----------

def view(state: str, actions: list[dict] | None = None, rejected: list[str] | None = None) -> dict:
    return {"interview_id": "iv-1", "state": state, "created": False,
            "actions": actions or [], "rejected": rejected or []}


class FakeClient:
    """Scripted Orchestrator: ``script[event type]`` is a list of views/exceptions, popped in order."""

    def __init__(self, script: dict[str, list] | None = None, default_state: str = "in_qa") -> None:
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.default_state = default_state
        self.events: list[dict] = []
        self.created: list[dict] = []
        self.create_results: list = []
        self.delay = 0.0
        self.in_flight = 0
        self.max_in_flight = 0
        self.vocab_calls = 0  # GET /vocabulary calls
        self.vocab_terms: list[str] = []
        self.vocab_error: Exception | None = None
        self.vocab_delay = 0.0
        self.vocab_queue: list[tuple[float, list[str]]] = []  # when non-empty: per call (delay, terms), in order
        self.vocab_raw = None  # when set: the exact response to return

    async def vocabulary(self, interview_id: str) -> dict:
        self.vocab_calls += 1
        if self.vocab_queue:
            delay, terms = self.vocab_queue.pop(0)
            await asyncio.sleep(delay)
            return {"interview_id": interview_id, "phase": "qa", "terms": terms}
        if self.vocab_raw is not None:
            return self.vocab_raw
        if self.vocab_delay:
            await asyncio.sleep(self.vocab_delay)
        if self.vocab_error:
            raise self.vocab_error
        return {"interview_id": interview_id, "phase": "qa", "terms": list(self.vocab_terms)}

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
            self.events.append(event)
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
        self.interruptions: list[bool] = []
        self.closed = False
        self.cut: list[bool] = []  # per say, in order: was it cut off (Handle.interrupted)? default no
        self.cut_by_reminder = False  # a cut also raises the proctoring reminder flag
        self.reminder_s = 0.1  # how long that reminder holds the line
        self.on_cut = None  # called when a say is cut, e.g. to end the call meanwhile
        self.reminding = reminding
        self.playout_s = 0.0  # how long each say takes to play out
        self.on_say = None  # called with the 1-based index of each say, at the moment it is issued

    def say(self, text: str, allow_interruptions: bool = True):
        if self.closed:
            raise RuntimeError("AgentSession isn't running")
        self.said.append(text)
        self.interruptions.append(allow_interruptions)
        self.log.append(f"say:{text}")
        if self.on_say:
            self.on_say(len(self.said))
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


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


_RIGS: list = []


@pytest.fixture(autouse=True)
async def _cancel_pending_cut_checks():
    """R4b: a check task left waiting (real 1.5 s grace) by a test must not outlive that test."""
    _RIGS.clear()
    yield
    for rig in _RIGS:
        task = rig.driver._cut_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait([task], timeout=1)
    _RIGS.clear()


class Rig:
    def __init__(self, script=None, *, default_state="in_qa", max_failures=3, unreachable_s=60.0,
                 busy=False, agent_busy=False, ready=True, report_playout=False,
                 speaking=False, stopped_at=None, in_flight=0, on_vocabulary=None) -> None:
        self.log: list[str] = []
        self.client = FakeClient(script, default_state)
        self.backend = FakeBackend(self.log)
        self.reminding = asyncio.Event()
        self.reminder_due = asyncio.Event()  # G2-C: a proctoring reminder is deferred, not yet speaking
        self.session = FakeSession(self.log, self.reminding)
        self.clock = FakeClock()
        self.busy = busy
        self.agent_is_busy = agent_busy
        self.speaking = speaking  # G2: the candidate speaks right now
        self.stopped_at = stopped_at  # G2: when their last speech stopped (None: never)
        self.in_flight = in_flight  # G2: STT requests running
        self.driver = OrchestratorDriver(
            self.client, self.backend, "iv-1", max_failures=max_failures,
            unreachable_s=unreachable_s, reminding=self.reminding,
            reminder_due=self.reminder_due, user_busy=lambda: self.busy, agent_busy=lambda: self.agent_is_busy,
            user_speaking=lambda: self.speaking, user_stopped_at=lambda: self.stopped_at,
            stt_in_flight=lambda: self.in_flight,
            clock=self.clock, report_playout=report_playout, on_vocabulary=on_vocabulary)
        self.driver.session = self.session
        _RIGS.append(self)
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

async def test_start_retries_then_raises_unavailable(monkeypatch):
    monkeypatch.setattr(op, "START_RETRY_S", 0)
    rig = Rig()
    rig.client.create_results = [httpx.ConnectError("down"), httpx.ConnectError("still down")]
    with pytest.raises(OrchestratorUnavailable):
        await rig.driver.start({"interview_id": "iv-1"})
    assert len(rig.client.created) == 2


async def test_start_succeeds_on_second_attempt(monkeypatch):
    monkeypatch.setattr(op, "START_RETRY_S", 0)
    rig = Rig()
    rig.client.create_results = [httpx.ConnectError("down"), view("scheduled")]
    assert (await rig.driver.start({"interview_id": "iv-1"}))["state"] == "scheduled"
    assert len(rig.client.created) == 2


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


async def test_rejoin_too_late_ends():
    s, _ = _qa_session()
    s.send(CandidateLeft(ts=T0 + 130))
    late = _real_view(s, CandidateRejoined(ts=T0 + 900))  # past the 5' window: rejected, session ends
    assert late["rejected"] and late["actions"] == [{"end": True}]
    rig = Rig({"candidate_rejoined": [late]})
    await rig.driver.bootstrap(view("disconnected"))
    assert rig.said == []
    assert rig.calls == [("end",)]


async def test_end_state_without_end_action_still_ends():
    # R21: the driver does not rely on the server having put {"end": True} in the actions.
    rig = Rig({"tick": [view("awaiting_hr", [{"say": "Tạm biệt"}])]})
    await rig.driver.tick_once()
    assert rig.said == ["Tạm biệt"]
    assert rig.calls == [("end",)]


# ---------- bootstrap failures and ordering ----------

BOOM = httpx.ConnectError("down")


async def test_bootstrap_send_is_retried_once(monkeypatch):
    monkeypatch.setattr(op, "BOOTSTRAP_RETRY_S", 0)
    rig = Rig({"candidate_joined": [BOOM, view("in_qa", [{"say": "Chào bạn"}])]}, ready=False)
    await rig.driver.bootstrap(view("scheduled"))
    assert len(rig.client.events) == 2
    assert rig.said == ["Chào bạn"] and rig.calls == []


@pytest.mark.parametrize("state,script", [
    ("scheduled", {"candidate_joined": [BOOM, BOOM]}),
    ("disconnected", {"candidate_rejoined": [BOOM, BOOM]}),
    ("in_qa", {"candidate_left": [BOOM, BOOM]}),
    ("in_coding", {"candidate_left": [view("disconnected")],
                   "candidate_rejoined": [BOOM, BOOM]}),
])
async def test_bootstrap_failing_twice_says_failed_line_and_ends(monkeypatch, state, script):
    monkeypatch.setattr(op, "BOOTSTRAP_RETRY_S", 0)
    rig = Rig(script, ready=False)
    await rig.driver.bootstrap(view(state))
    assert rig.said == [FAILED_LINE]
    assert rig.calls == [("end",)]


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


async def test_turn_failures():
    boom = httpx.ReadTimeout("slow")
    rig = Rig({"candidate_spoke": [boom] * 4}, max_failures=3)
    for _ in range(4):
        await rig.driver.on_candidate_turn(ANSWER)
    assert rig.said == [APOLOGY] * 3
    assert rig.calls == [("end",)]


async def test_success_resets_failure_count():
    boom = httpx.ReadTimeout("slow")
    ok = view("in_qa", [{"say": "Tiếp"}])
    rig = Rig({"candidate_spoke": [boom, boom, ok, boom, boom, boom]}, max_failures=3)
    for _ in range(6):
        await rig.driver.on_candidate_turn(ANSWER)
    assert rig.said == [APOLOGY, APOLOGY, "Tiếp", APOLOGY, APOLOGY, APOLOGY]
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
        rig.client, rig.backend, "iv-2", max_failures=3, unreachable_s=60.0,
        reminding=rig.reminding, user_busy=lambda: False)
    driver._ready.set()
    await driver.tick_once()
    assert rig.client.events == [{"type": "tick"}]


async def test_tick_runs_actions():
    rig = Rig({"tick": [view("in_qa", [{"say": "Bạn còn đó không?"}])]})
    await rig.driver.tick_once()
    assert rig.said == ["Bạn còn đó không?"]


async def test_tick_failure_is_silent_and_not_counted_as_turn_failure():
    boom = httpx.ConnectError("down")
    rig = Rig({"tick": [boom, boom]}, max_failures=1, unreachable_s=60)
    await rig.driver.tick_once()
    await rig.driver.tick_once()
    assert rig.said == [] and rig.calls == []
    await rig.driver.on_candidate_turn(ANSWER)  # a turn failure count starts from zero
    assert rig.calls == []


async def test_tick_outage_ends_after_unreachable_s():
    boom = httpx.ConnectError("down")
    rig = Rig({"tick": [boom] * 3}, unreachable_s=60)
    await rig.driver.tick_once()  # t=0: outage starts
    rig.clock.t = 59
    await rig.driver.tick_once()
    assert rig.calls == []
    rig.clock.t = 60
    await rig.driver.tick_once()
    assert rig.calls == [("end",)]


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


async def test_reply_waits_while_a_reminder_is_due():
    """G2-C: a reminder deferred for the candidate's turn holds the replies made meanwhile."""
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminder_due.set()
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.2)  # several polls
    assert rig.said == [] and not turn.done()
    rig.reminder_due.clear()
    await asyncio.wait_for(turn, 2)
    assert rig.said == ["Câu hỏi"]


async def test_reply_waits_through_the_hand_over_from_due_to_reminding():
    """The wiring sets ``reminding`` BEFORE it clears ``reminder_due``: the line is never free between."""
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminder_due.set()
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.1)
    rig.reminding.set()
    rig.reminder_due.clear()
    await asyncio.sleep(0.15)
    assert rig.said == []
    rig.reminding.clear()
    await asyncio.wait_for(turn, 2)
    assert rig.said == ["Câu hỏi"]


async def test_reminder_due_wait_is_capped(monkeypatch):
    monkeypatch.setattr(op, "_REMINDING_MAX_S", 0.1)
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminder_due.set()  # never cleared
    await asyncio.wait_for(rig.driver.on_candidate_turn(ANSWER), 2)
    assert rig.said == ["Câu hỏi"]


async def test_driver_without_reminder_due_behaves_as_before():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    driver = OrchestratorDriver(rig.client, rig.backend, "iv-1", max_failures=3, unreachable_s=60.0,
                                reminding=rig.reminding, user_busy=lambda: False)
    driver.session = rig.session
    driver._ready.set()
    await asyncio.wait_for(driver.on_candidate_turn(ANSWER), 2)
    assert rig.said == ["Câu hỏi"]


async def test_cut_while_a_reminder_is_due_is_still_the_candidates_cut():
    """G2-C: during the deferral the candidate is the one speaking: a reply they cut (reminder_due set,
    ``reminding`` not) is a candidate cut (R4 continuation), not a reminder cut."""
    rig, client = _real_rig(1.2)
    rig.session.on_cut = lambda: (setattr(rig.clock, "t", 1.2), rig.reminder_due.set())
    await rig.driver.on_candidate_turn("A")  # cut by the candidate while a reminder waits for their turn
    assert rig.driver._continuation
    assert len(rig.said) == 1  # the cut reply is not replayed as if a reminder had cut it
    rig.reminder_due.clear()
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]
    assert client.candidate_turns() == ["A B"]


async def test_reply_is_not_held_for_a_due_reminder_while_the_candidate_speaks():
    """G2-C review I1: a reply the candidate talks over must be able to play and be cut, so that R4 merges
    the next part. Turn A is answered while the candidate speaks again (a reminder is deferred): the reply
    plays, they cut it, B is delivered as a continuation, the server keeps one turn 'A B'."""
    rig, client = _real_rig(1.2)
    rig.reminder_due.set()
    rig.speaking = True  # the candidate went on talking after A
    turn_a = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.wait_for(turn_a, 2)  # not held (it would wait on the due reminder for _REMINDING_MAX_S)
    assert len(rig.said) == 1 and rig.driver._continuation  # played, and cut by the candidate
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]
    assert client.candidate_turns() == ["A B"]


async def test_hold_for_a_due_reminder_ends_when_the_candidate_starts_speaking():
    """The speaking check is repeated on every poll: held while quiet, released once they speak."""
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminder_due.set()
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.15)
    assert rig.said == []  # quiet candidate: held (the c1 race)
    rig.speaking = True
    await asyncio.wait_for(turn, 2)
    assert rig.said == ["Câu hỏi"]


async def test_reminding_holds_even_while_the_candidate_speaks():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.reminding.set()
    rig.speaking = True
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.15)
    assert rig.said == []  # unchanged: the reminder itself holds the line unconditionally
    rig.reminding.clear()
    await asyncio.wait_for(turn, 2)
    assert rig.said == ["Câu hỏi"]


async def test_a_held_reply_is_not_played_when_a_newer_response_arrived():
    """G2-C review I1: a line held for a reminder is stale when the server has moved on meanwhile."""
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}, {"say": "Đáp A tiếp"}])]})
    rig.reminder_due.set()
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.1)
    assert rig.said == []
    rig.driver._responses += 1  # a newer response landed while this one waited
    rig.reminder_due.clear()
    await asyncio.wait_for(turn, 2)
    assert rig.said == []  # neither say of the stale response is played


async def test_a_held_reply_with_no_newer_response_is_played(caplog):
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}])]})
    rig.reminder_due.set()
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    await asyncio.sleep(0.1)
    rig.reminder_due.clear()
    await asyncio.wait_for(turn, 2)
    assert rig.said == ["Đáp A"]


async def test_a_held_replay_is_not_played_when_a_newer_response_arrived():
    """R4b replay: its guard passed before the hold, so the same stale check protects it."""
    rig = Rig()
    rig.driver._cut_reply = (rig.driver._responses, ["Đáp A"])
    rig.driver._continuation = True
    rig.reminder_due.set()
    replay = asyncio.create_task(rig.driver._replay_cut())
    await asyncio.sleep(0.1)
    assert rig.said == []
    rig.driver._responses += 1
    rig.reminder_due.clear()
    await asyncio.wait_for(replay, 2)
    assert rig.said == []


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
    rig = Rig({"candidate_spoke": [boom] * 5, "tick": [boom] * 2}, max_failures=3, unreachable_s=0)
    for _ in range(3):
        await rig.driver.on_candidate_turn(ANSWER)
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

    rig = Rig(max_failures=0)  # the very first failure would be the worker-decided end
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


async def test_window_expired_sends_one_tick_while_away_and_ends_on_terminal_reply():
    rig = Rig({"tick": [view("awaiting_hr")]})
    await rig.driver.on_dropped()
    await rig.driver.tick_once()  # away: nothing
    assert [e["type"] for e in rig.client.events] == ["candidate_left"]
    await rig.driver.on_window_expired()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "tick"]
    assert rig.calls == [("end",)]  # server-driven end (R21), once
    await rig.driver.on_session_closed()
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "tick"]
    assert rig.calls == [("end",)]


async def test_window_expiry_retries_until_not_disconnected():
    rig = Rig({"tick": [view("disconnected"), view("disconnected"), view("awaiting_hr")]})
    await rig.driver.on_dropped()
    await rig.driver.on_window_expired(retry_s=0.0, cap_s=1.0)
    assert [e["type"] for e in rig.client.events] == ["candidate_left", "tick", "tick", "tick"]
    assert rig.calls == [("end",)]  # the terminal reply ends once, as any server-driven end
    assert "candidate_rejoined" not in [e["type"] for e in rig.client.events]  # away: no heal


async def test_window_expiry_gives_up_after_cap(caplog):
    rig = Rig(default_state="disconnected")
    await rig.driver.on_dropped()
    with caplog.at_level(logging.WARNING):
        await rig.driver.on_window_expired(retry_s=0.01, cap_s=0.05)
    ticks = [e for e in rig.client.events if e["type"] == "tick"]
    assert 2 <= len(ticks) <= 6  # bounded: it stopped by itself
    assert rig.calls == []
    assert any("iv-1" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


async def test_window_expiry_single_tick_when_server_moves():
    rig = Rig({"tick": [view("awaiting_hr")]})
    await rig.driver.on_dropped()
    await rig.driver.on_window_expired(retry_s=0.0, cap_s=1.0)
    assert [e["type"] for e in rig.client.events].count("tick") == 1
    assert rig.calls == [("end",)]


async def test_window_expiry_retries_after_a_failed_tick():
    rig = Rig({"tick": [httpx.ConnectError("down"), view("awaiting_hr")]})
    await rig.driver.on_dropped()
    await rig.driver.on_window_expired(retry_s=0.0, cap_s=1.0)
    assert [e["type"] for e in rig.client.events].count("tick") == 2
    assert rig.calls == [("end",)]


async def test_window_expired_with_non_terminal_reply_does_not_end():
    rig = Rig()
    await rig.driver.on_dropped()
    await rig.driver.on_window_expired()
    assert rig.client.events[-1] == {"type": "tick"} and rig.calls == []


async def test_window_expired_after_end_sends_nothing_and_never_raises():
    rig = Rig({"tick": ["oops"]})
    await rig.driver.on_window_expired()  # bad reply: logged, not raised
    rig.driver.mark_ended()
    rig.client.events.clear()
    await rig.driver.on_window_expired()
    assert rig.client.events == []


async def test_session_closed_resends_left_when_the_drop_left_was_not_delivered():
    rig = Rig({"candidate_left": [httpx.ConnectError("down")]})
    await rig.driver.on_dropped()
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


async def test_failed_heal_send_is_retried_on_the_next_disconnected_reply():
    rig = Rig({"candidate_spoke": [view("disconnected"), view("disconnected")],
               "candidate_rejoined": [RuntimeError("down")]})  # the first heal send fails
    await rig.driver.on_candidate_turn(ANSWER)
    await rig.driver.on_candidate_turn(ANSWER)
    assert [e["type"] for e in rig.client.events] == [
        "candidate_spoke", "candidate_rejoined", "candidate_spoke", "candidate_rejoined"]


async def test_no_self_heal_while_away():
    rig = Rig({"candidate_left": [view("disconnected")], "tick": [view("disconnected")],
               "candidate_spoke": [view("disconnected")]})
    await rig.driver.on_dropped()  # away: disconnected is the expected state
    await rig.driver.on_candidate_turn(ANSWER)  # a turn reply landing after the drop: no heal either
    await rig.driver.on_window_expired(retry_s=0.0, cap_s=1.0)  # still away: a tick reply must not rejoin either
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


async def test_window_expired_does_not_speak_to_an_empty_room():
    rig = Rig({"tick": [view("in_qa", [{"say": "Bạn còn đó không?"}, {"switch_mode": "code"}])]})
    await rig.driver.on_dropped()
    await rig.driver.on_window_expired()
    assert rig.said == [] and rig.calls == []


async def test_window_expired_terminal_reply_ends_without_speaking():
    rig = Rig({"tick": [view("completed", [{"say": THANKS}, {"end": True}])]})
    await rig.driver.on_dropped()
    await rig.driver.on_window_expired()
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
    # S4: "hai" arrives while "một" is in flight, so it is merged into it (sent under the same hold of
    # the lock, before the tick that queued behind); still one send at a time, in arrival order
    assert [(e["type"], e.get("merge", False)) for e in rig.client.events] == [
        ("candidate_spoke", False), ("candidate_spoke", True), ("tick", False)]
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


async def test_client_vocabulary_get():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content, request.extensions["timeout"]["read"]))
        return httpx.Response(200, json={"interview_id": "i1", "phase": "qa", "terms": ["FastAPI"]})

    got = await _client(handler).vocabulary("i1")
    assert got == {"interview_id": "i1", "phase": "qa", "terms": ["FastAPI"]}
    # own short deadline: the vocabulary is optional, never the 75 s of a turn
    assert seen == [("GET", "/sessions/i1/vocabulary", b"", op.VOCAB_TIMEOUT_S)] and op.VOCAB_TIMEOUT_S == 2.0


async def test_client_vocabulary_raises_on_http_error():
    client = _client(lambda r: httpx.Response(404, json={"detail": "unknown session"}))
    with pytest.raises(httpx.HTTPStatusError):
        await client.vocabulary("nope")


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


# ---------- S4: fragments of one utterance become one turn ----------

async def test_turn_during_flight_is_merged_into_one_reply():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe mình rõ không")
    await first
    sent = [e for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert [(e["text"], e.get("merge", False)) for e in sent] == [("Alo", False), ("bạn nghe mình rõ không", True)]
    assert rig.said == ["Đáp AB"]


async def test_fragments_held_in_flight_are_joined_in_order():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp ABC"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe")
    await rig.driver.on_candidate_turn("mình rõ không")
    await first
    sent = [e for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert [e["text"] for e in sent] == ["Alo", "bạn nghe mình rõ không"] and sent[1]["merge"] is True
    assert rig.said == ["Đáp ABC"]


async def test_fragment_during_the_merge_send_is_merged_again():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1},
                                   {**view("in_qa", [{"say": "Đáp ABC"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")
    await asyncio.sleep(0.07)  # the merge send of "B" is in flight now
    await rig.driver.on_candidate_turn("C")
    await first
    sent = [(e["text"], e.get("merge", False)) for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert sent == [("A", False), ("B", True), ("C", True)]
    assert rig.said == ["Đáp ABC"]


async def test_turn_after_the_reply_arrived_is_a_new_turn():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]), view("in_qa", [{"say": "Đáp B"}])]})
    await rig.driver.on_candidate_turn("A")
    await rig.driver.on_candidate_turn("B")
    sent = [e for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert [(e["text"], e.get("merge", False)) for e in sent] == [("A", False), ("B", False)]
    assert rig.said == ["Đáp A", "Đáp B"]


async def test_turn_waiting_for_bootstrap_is_merged():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]}, ready=False)
    first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")  # still waiting for bootstrap: held, not a second turn
    rig.driver._ready.set()
    await first
    sent = [(e["text"], e.get("merge", False)) for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert sent == [("A", False), ("B", True)] and rig.said == ["Đáp AB"]


async def test_held_turn_is_dropped_when_the_call_ended_while_waiting():
    rig = Rig(ready=False)
    first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")
    rig.driver.mark_ended()
    await first
    assert rig.client.events == [] and not rig.driver._turn_open and rig.driver._merge_buf == []


async def test_failed_first_send_drops_the_held_text():
    rig = Rig({"candidate_spoke": [httpx.ReadTimeout("slow")]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")
    await first
    assert [e.get("merge", False) for e in rig.client.events] == [False]
    assert rig.said == [APOLOGY] and not rig.driver._turn_open and rig.driver._merge_buf == []


async def test_failed_merge_send_plays_the_held_reply():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]), httpx.ReadTimeout("slow")]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")
    await first
    assert rig.said == ["Đáp A", APOLOGY] and not rig.driver._turn_open and rig.driver._merge_buf == []


async def test_a_failure_leaves_the_merge_window_closed():
    rig = Rig({"candidate_spoke": ["oops"]})  # _handle blows up on a non-view
    await rig.driver.on_candidate_turn("A")
    assert not rig.driver._turn_open
    await rig.driver.on_candidate_turn("B")  # a fresh turn, not held forever
    assert [e["text"] for e in rig.client.events] == ["A", "B"]


async def test_held_text_is_logged_without_the_words(caplog):
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    with caplog.at_level(logging.INFO):
        first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
        await asyncio.sleep(0.01)
        await rig.driver.on_candidate_turn("bí mật")
        await first
    held = [r.getMessage() for r in caplog.records if "held for merging" in r.getMessage()]
    assert held == ["candidate turn held for merging (6 chars)"]
    assert not any("bí mật" in r.getMessage() or "Alo" in r.getMessage() for r in caplog.records)


async def test_merged_response_counts_as_one_for_the_replay_gate():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")
    await first
    assert rig.driver._responses == 1  # the dropped reply never ran


def test_supersede_drops_only_the_retracted_reply_lines():
    prev = view("in_qa", [{"say": "Câu hộp thư"}, {"ui": {"type": "ui:x", "payload": {}}}, {"say": "Đáp A"}])
    out = supersede(prev, {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1})
    assert out["actions"] == [{"say": "Câu hộp thư"}, {"ui": {"type": "ui:x", "payload": {}}}, {"say": "Đáp AB"}]


def test_supersede_keeps_lines_before_the_reply():
    prev = view("in_qa", [{"say": "Câu hộp thư"}, {"say": "Đáp A"}])
    out = supersede(prev, view("in_qa", [{"say": "Đáp AB"}]))  # retracted 0: nothing is lost
    assert out["actions"] == [{"say": "Câu hộp thư"}, {"say": "Đáp A"}, {"say": "Đáp AB"}]


def test_supersede_takes_state_of_the_new_response_and_joins_rejected():
    prev = {**view("in_qa", [{"say": "Đáp A"}]), "rejected": ["a"]}
    out = supersede(prev, {**view("in_coding", [{"say": "Đáp AB"}]), "rejected": ["b"], "retracted": 1})
    assert out["state"] == "in_coding" and out["rejected"] == ["a", "b"]


# ---------- S3: round-trip time of a candidate turn ----------

class _TimedClient(FakeClient):
    """Moves the rig's clock while a send is in flight (a slow reply)."""

    def __init__(self, clock, step_s, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._clock, self._step_s = clock, step_s

    async def send(self, interview_id, event):
        result = await super().send(interview_id, event)
        self._clock.t += self._step_s
        return result


def _timed_rig(script, step_s):
    rig = Rig(script)
    rig.client = rig.driver._client = _TimedClient(rig.clock, step_s, script)
    return rig


async def test_turn_answer_time_is_logged_without_text(caplog):
    rig = _timed_rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}])]}, 2.4)
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("lời bí mật")
    lines = [r.getMessage() for r in caplog.records if "answered in" in r.getMessage()]
    assert lines == ["candidate turn answered in 2.4 s"]
    assert not any("bí mật" in r.getMessage() or "Đáp A" in r.getMessage() for r in caplog.records)


async def test_merged_turn_answer_time_counts_from_the_first_fragment(caplog):
    rig = _timed_rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                          {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]}, 1.5)
    rig.client.delay = 0.05
    with caplog.at_level(logging.INFO):
        first = asyncio.create_task(rig.driver.on_candidate_turn("A"))
        await asyncio.sleep(0.01)
        await rig.driver.on_candidate_turn("B")
        await first
    lines = [r.getMessage() for r in caplog.records if "answered in" in r.getMessage()]
    assert lines == ["candidate turn answered in 3.0 s (merged 2 fragments)"]


async def test_failed_turn_logs_no_answer_time(caplog):
    rig = Rig({"candidate_spoke": [httpx.ReadTimeout("slow")]})
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("A")
    assert not any("answered in" in r.getMessage() for r in caplog.records)


# ---------- S2: the candidate's own mic ----------

async def test_mic_change_is_sent_as_candidate_mic():
    rig = Rig()
    await rig.driver.on_mic(True)
    await rig.driver.on_mic(False)
    assert rig.client.events == [{"type": "candidate_mic", "muted": True},
                                 {"type": "candidate_mic", "muted": False}]


async def test_mic_change_runs_the_returned_actions():
    rig = Rig({"candidate_mic": [view("in_qa", [{"say": "Micro bật lại rồi"}])]})
    await rig.driver.on_mic(False)
    assert rig.said == ["Micro bật lại rồi"]


async def test_mic_change_not_sent_while_away_or_ended():
    rig = Rig()
    rig.driver.away = True
    await rig.driver.on_mic(True)
    rig.driver.away, rig.driver.ended = False, True
    await rig.driver.on_mic(True)
    assert rig.client.events == []


async def test_mic_change_waits_for_bootstrap():
    rig = Rig(ready=False)
    task = asyncio.create_task(rig.driver.on_mic(True))
    await asyncio.sleep(0.01)
    assert rig.client.events == []
    rig.driver._ready.set()
    await asyncio.wait_for(task, 2.0)
    assert rig.client.events == [{"type": "candidate_mic", "muted": True}]


async def test_mic_send_failure_is_swallowed():
    rig = Rig({"candidate_mic": [httpx.ConnectError("down")]})
    await rig.driver.on_mic(True)  # logged, not raised


# ---------- R4: a cut-off reply right after it began makes the next turn a continuation ----------

class _RealClient:
    """Orchestrator client backed by a real mock Session: the transcript it keeps is the server's."""

    def __init__(self, session) -> None:
        self.session = session
        self.events: list[dict] = []
        self._ts = T0 + 140

    async def send(self, interview_id: str, event: dict) -> dict:
        self.events.append(event)
        if event["type"] != "candidate_spoke":  # left / rejoined: nothing to run in these tests
            return view(self.session.ctx.state.value)
        self._ts += 3
        parsed = CandidateSpoke(ts=self._ts, text=event["text"], merge=event.get("merge", False))
        trace = self.session.send(parsed)
        # what the real server adds to the view: how many agent lines the merge took back
        retracted = sum(fx["lines"] for t in trace for fx in t["effects"] if fx.get("type") == "reply_retracted")
        return {**view(self.session.ctx.state.value, actions_from_trace(trace)), "retracted": retracted}

    def candidate_turns(self) -> list[str]:
        return [t.content for t in self.session.ctx.transcript.turns if t.role == "candidate"]


def _cut_rig(cut_at_s: float, *, by_reminder: bool = False, script=None) -> Rig:
    """Rig whose first say starts at t=0 and is cut by the candidate at ``cut_at_s``."""
    rig = Rig(script)
    rig.session.cut = [True]
    rig.session.cut_by_reminder = by_reminder
    rig.session.on_cut = lambda: setattr(rig.clock, "t", cut_at_s)
    return rig


def _real_rig(cut_at_s: float) -> tuple[Rig, _RealClient]:
    rig = _cut_rig(cut_at_s)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    return rig, rig.client


def _spoke_events(client) -> list[dict]:
    return [e for e in client.events if e["type"] == "candidate_spoke"]


async def test_cut_within_window_merges_next_turn():
    rig, client = _real_rig(1.2)
    await rig.driver.on_candidate_turn("A")  # the reply starts at t=0 and is cut at t=1.2
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]
    assert client.candidate_turns() == ["A B"]  # the server folded the pause back into one turn


async def test_cut_after_window_is_a_new_turn():
    rig, client = _real_rig(3.0)
    await rig.driver.on_candidate_turn("A")
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, False]
    assert client.candidate_turns() == ["A", "B"]


async def test_cut_at_the_window_edge_still_merges():
    rig, client = _real_rig(op.MERGE_AFTER_REPLY_S)
    await rig.driver.on_candidate_turn("A")
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]


async def test_continuation_is_used_once():
    rig, client = _real_rig(1.2)
    await rig.driver.on_candidate_turn("A")
    await rig.driver.on_candidate_turn("B")  # merged; its reply plays out untouched
    await rig.driver.on_candidate_turn("C")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True, False]
    assert not rig.driver._continuation


async def test_tick_nudge_cut_does_not_merge():
    rig = _cut_rig(1.2, script={"tick": [view("in_qa", [{"say": "Bạn còn đó không?"}])]})
    await rig.driver.tick_once()  # a silence nudge, cut by the candidate right away
    assert rig.said == ["Bạn còn đó không?"] and not rig.driver._continuation
    await rig.driver.on_candidate_turn("A")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False]


async def test_proctor_cut_does_not_merge():
    rig = _cut_rig(1.2, by_reminder=True,
                   script={"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]), view("in_qa")]})
    rig.session.reminder_s = 0.05
    await rig.driver.on_candidate_turn("A")  # the reply is cut by a proctoring reminder, then replayed
    assert rig.said == ["Đáp A", "Đáp A"] and not rig.driver._continuation
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, False]


async def test_rest_of_response_dropped_after_continuation():
    rig = _cut_rig(1.2, script={"candidate_spoke": [view("in_qa", [{"say": "Được"}, {"say": "Về việc dùng chỉ mục"}])]})
    await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Được"] and rig.driver._continuation


async def test_rest_of_response_still_plays_when_cut_too_late():
    rig = _cut_rig(3.0, script={"candidate_spoke": [view("in_qa", [{"say": "Được"}, {"say": "Về việc dùng chỉ mục"}])]})
    await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Được", "Về việc dùng chỉ mục"] and not rig.driver._continuation


def _line_between(client) -> None:
    """The candidate drops and rejoins after the cut reply: the server says its rejoin line, so B can no
    longer be folded into A."""
    now = client._ts + 1
    client.session.send(CandidateLeft(ts=now))
    client.session.send(CandidateRejoined(ts=now + 30))
    assert client.session.ctx.transcript.turns[-1].role == "agent"


async def test_merge_the_server_refuses_is_a_new_turn(caplog):
    rig, client = _real_rig(1.2)
    await rig.driver.on_candidate_turn("A")
    _line_between(client)
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]
    assert client.candidate_turns() == ["A", "B"] and rig.driver._turn_failures == 0
    messages = [r.getMessage() for r in caplog.records]
    assert "candidate turn merge refused by the server" in messages
    assert not any("merged after reply started" in m for m in messages)


async def test_log_has_no_candidate_text(caplog):
    rig, client = _real_rig(1.2)
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("lời ứng viên một")
        await rig.driver.on_candidate_turn("lời ứng viên hai")
    messages = [r.getMessage() for r in caplog.records]
    assert "candidate turn merged after reply started (1.2 s)" in messages  # only after retracted > 0
    assert not any("ứng viên" in m or "Bạn nói cụ thể" in m for m in messages)


# ---- the window: from playback start to the candidate starting to speak, once per reply ----

def _timeline(rig: Rig, *, playing: float | None, user: float | None, observed: float) -> None:
    """On the cut: the agent started playing at ``playing``, the candidate began speaking at ``user``, the
    cut is observed at ``observed`` (VAD / interruption latency). None: that event never came."""
    def on_cut() -> None:
        if playing is not None:
            rig.clock.t = playing
            rig.driver.note_agent_speaking()
        if user is not None:
            rig.clock.t = user
            rig.driver.note_user_speaking()
        rig.clock.t = observed
    rig.session.on_cut = on_cut


async def _two_turns(rig: Rig) -> list[bool]:
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")
    await rig.driver.on_candidate_turn("B")
    return [e.get("merge", False) for e in _spoke_events(rig.client)]


async def test_window_ends_at_the_candidate_start_not_at_the_observed_cut():
    rig = _cut_rig(0)
    _timeline(rig, playing=0.0, user=2.0, observed=2.8)  # VAD needed 0.8 s to see the cut
    assert await _two_turns(rig) == [False, True]


async def test_tts_start_up_delay_does_not_count():
    rig = _cut_rig(0)
    _timeline(rig, playing=0.7, user=2.7, observed=3.5)  # 2.7 s after the say call, 2.0 s of playback
    assert await _two_turns(rig) == [False, True]


async def test_candidate_start_after_the_window_is_a_new_turn_even_if_cut_is_early():
    rig = _cut_rig(0)
    _timeline(rig, playing=1.0, user=3.6, observed=3.7)  # 2.6 s of playback
    assert await _two_turns(rig) == [False, False]


async def test_second_say_of_the_same_reply_does_not_restart_the_window():
    rig = _cut_rig(0, script={"candidate_spoke": [view("in_qa", [{"say": "Một"}, {"say": "Hai"}])]})
    rig.session.cut = [False, True]  # the first line plays out, the candidate cuts the second

    def on_say(n: int) -> None:
        rig.clock.t = 0.0 if n == 1 else 2.0
        rig.driver.note_agent_speaking()  # the second one must not move the reply's start

    rig.session.on_say = on_say

    def on_cut() -> None:
        rig.clock.t = 3.0
        rig.driver.note_user_speaking()  # 1.0 s into the second say, 3.0 s into the reply
        rig.clock.t = 3.2
    rig.session.on_cut = on_cut
    await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Một", "Hai"] and not rig.driver._continuation


async def test_candidate_speaking_state_from_before_the_reply_is_ignored():
    rig = _cut_rig(0)
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()  # the fragment that started this very turn
    rig.clock.t = 5.0
    _timeline(rig, playing=None, user=None, observed=6.0)  # no events: the say time and the cut time stand in
    assert await _two_turns(rig) == [False, True]


async def test_negative_gap_counts_as_zero_and_merges(caplog):
    rig = _cut_rig(0)
    _timeline(rig, playing=1.0, user=0.5, observed=1.5)  # speaking fell between the say call and playback
    with caplog.at_level(logging.INFO):
        assert await _two_turns(rig) == [False, True]
    assert "candidate turn merged after reply started (0.0 s)" in [r.getMessage() for r in caplog.records]


async def test_long_continuation_that_started_soon_after_the_cut_still_merges():
    rig = _cut_rig(0)
    _timeline(rig, playing=0.0, user=0.8, observed=1.0)  # the cut, noticed at 1.0

    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")
    rig.clock.t = 2.0
    rig.driver.note_user_speaking()  # the continuation starts 1 s after the cut ...
    rig.clock.t = 17.0  # ... lasts 15 s: its turn arrives long after the TTL
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, True]


async def test_long_continuation_that_caused_the_cut_still_merges():
    rig = _cut_rig(0)
    _timeline(rig, playing=0.0, user=2.0, observed=2.8)  # the speech that cut it began at 2.0 (VAD lag)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")
    rig.clock.t = 20.0  # that same speech went on for 18 s: no newer "speaking" since the cut
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, True]


async def _cut_then_turn_a(rig: Rig, *, user: float | None = 0.3, observed: float = 0.4) -> None:
    """The reply to A starts at t=0 and is cut at ``user`` (None: no "speaking" event at the cut)."""
    _timeline(rig, playing=0.0, user=user, observed=observed)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")


async def _turn_b(rig: Rig, at: float, caplog) -> tuple[list[bool], bool]:
    rig.clock.t = at
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("B")
    expired = any("continuation expired" in r.getMessage() for r in caplog.records)
    return [e.get("merge", False) for e in _spoke_events(rig.client)], expired


async def test_new_utterance_long_after_a_cut_with_nothing_following_is_a_new_turn(caplog):
    rig = _cut_rig(0)
    _timeline(rig, playing=0.0, user=1.0, observed=1.2)  # a noise cut the reply, then silence
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")
    rig.clock.t = 2.0
    rig.driver.note_segment_empty()  # live: the meter saw the noise segment end with no transcript
    rig.clock.t = 13.0
    rig.driver.note_user_speaking()  # a new utterance starts 11.8 s after the cut was observed
    rig.clock.t = 14.0
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, False]
    assert any("continuation expired" in r.getMessage() for r in caplog.records)


async def test_continuation_starts_late_expires(caplog):
    """The first speaking since the cut comes 11.8 s after it was observed: a new utterance, not a
    continuation (no speaking event at the cut, so that first speaking is the start)."""
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig, user=None, observed=1.2)
    rig.clock.t = 13.0
    rig.driver.note_user_speaking()
    merges, expired = await _turn_b(rig, 14.0, caplog)
    assert merges == [False, False] and expired


async def test_continuation_long_answer_with_pause_merges(caplog):
    """Live run 07/11: cut 0.3 s into playback, then ~17 s of talk with a pause: the expiry counts from the
    FIRST speaking since the last turn closed (the cut itself), not from the last speech segment."""
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)
    rig.driver.note_user_text()  # the first part of the answer was transcribed
    rig.clock.t = 11.0
    rig.driver.note_user_speaking()  # speaks again after a pause: 10.7 s after the cut
    merges, expired = await _turn_b(rig, 17.0, caplog)
    assert merges == [False, True] and not expired


async def test_long_answer_with_a_trailing_empty_segment_still_merges(caplog):
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)
    rig.driver.note_user_text()
    rig.clock.t = 11.0
    rig.driver.note_user_speaking()
    rig.clock.t = 16.0
    rig.driver.note_segment_empty()  # a trailing breath / noise: the turn has text, nothing to undo
    merges, expired = await _turn_b(rig, 17.0, caplog)
    assert merges == [False, True] and not expired


async def test_continuation_cough_then_new_topic_not_merged(caplog):
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)  # a cough cuts the reply at t=0.3
    rig.clock.t = 1.0
    rig.driver.note_segment_empty()  # live: the segment ended with no transcript
    assert rig.driver._continuation and rig.driver._turn_speech_at is None  # the cut stays open
    rig.clock.t = 12.0
    rig.driver.note_user_speaking()  # a new topic, 11.7 s after the cut
    merges, expired = await _turn_b(rig, 14.0, caplog)
    assert merges == [False, False] and expired


async def test_cough_then_new_topic_when_speaking_is_noted_before_the_empty_signal(caplog):
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)
    rig.clock.t = 12.0
    rig.driver.note_user_speaking()  # the next segment's "speaking" comes first (start stays 0.3) ...
    rig.clock.t = 12.1
    rig.driver.note_segment_empty()  # ... then the meter reports the cough: the start moves to 12.0
    assert rig.driver._turn_speech_at == 12.0
    merges, expired = await _turn_b(rig, 14.0, caplog)
    assert merges == [False, False] and expired


async def test_cough_then_real_speech_soon_after_still_merges(caplog):
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)
    rig.clock.t = 1.0
    rig.driver.note_segment_empty()
    rig.clock.t = 3.3
    rig.driver.note_user_speaking()  # 3 s after the cough: within the TTL
    merges, expired = await _turn_b(rig, 6.0, caplog)
    assert merges == [False, True] and not expired


async def test_noise_before_the_cut_does_not_become_the_turn_start(caplog):
    """Turn A consumed, a noise "speaking" at 0.5 while its reply is made, the reply issued at 2 and cut by
    speech at 3: the turn starts at 3, not at the stale 0.5."""
    rig = _cut_rig(0)
    _timeline(rig, playing=2.0, user=3.0, observed=3.2)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    real_send, first = rig.client.send, [True]

    async def send(interview_id, event):
        if first[0]:
            first[0] = False
            rig.clock.t = 0.5
            rig.driver.note_user_speaking()  # noise while A's turn is open
            rig.clock.t = 2.0  # the reply is issued at 2
        return await real_send(interview_id, event)

    rig.client.send = send
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._turn_speech_at == 3.0
    merges, expired = await _turn_b(rig, 15.0, caplog)
    assert merges == [False, True] and not expired


async def test_empty_turn_after_the_cut_closes_the_turn_speech(fast_cut, caplog):
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)
    await rig.driver.on_candidate_turn("  ")
    await _settle(rig)  # R4b: the check scheduled at the cut decides (here: replays), then the turn is closed
    assert not rig.driver._continuation and rig.driver._turn_speech_at is None
    rig.clock.t = 12.0
    rig.driver.note_user_speaking()
    merges, _ = await _turn_b(rig, 14.0, caplog)
    assert merges == [False, False]


async def test_note_segment_empty_leaves_a_turn_with_text_alone():
    rig = _cut_rig(0)
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    rig.driver.note_user_text()
    rig.clock.t = 2.0
    rig.driver.note_segment_empty()
    assert rig.driver._turn_speech_at == 1.0
    await rig.driver.on_candidate_turn("")  # the turn closes empty
    assert not rig.driver._turn_has_text  # reset together with the start


async def test_turn_speech_start_is_kept_once_and_reset_when_the_turn_closes():
    rig = _cut_rig(0)
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    rig.clock.t = 5.0
    rig.driver.note_user_speaking()  # a later segment of the same turn does not move the start
    assert rig.driver._turn_speech_at == 1.0
    await rig.driver.on_candidate_turn("")  # the turn closes empty
    assert rig.driver._turn_speech_at is None
    rig.driver.note_user_speaking()
    await rig.driver.on_candidate_turn("A")  # consumed: the next turn starts afresh
    assert rig.driver._turn_speech_at is None


async def test_expiry_falls_back_to_the_arrival_time_without_speech_events(caplog):
    rig = _cut_rig(1.2)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._continuation
    rig.clock.t = 1.2 + op.CONTINUATION_TTL_S + 0.1  # no "speaking" event ever came: arrival time counts
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, False]
    assert any("continuation expired" in r.getMessage() for r in caplog.records)


async def test_empty_turn_after_the_cut_clears_the_continuation(fast_cut):
    rig, client = _real_rig(1.2)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._continuation
    await rig.driver.on_candidate_turn("   ")  # the cut was noise: STT gave nothing
    await _settle(rig)  # R4b: the cut reply is replayed once the candidate stays quiet, which ends it
    assert not rig.driver._continuation
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, False]


@pytest.mark.parametrize("event", ["dropped", "reconnected"])
async def test_network_drop_or_rejoin_clears_the_continuation(event):
    rig, _ = _real_rig(1.2)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._continuation
    await (rig.driver.on_dropped() if event == "dropped" else rig.driver.on_reconnected())
    assert not rig.driver._continuation


async def test_continuation_drops_only_the_says_not_the_other_actions():
    timer = {"type": "ui:timer_warning", "payload": {"phase": "qa"}}  # the real action (actions.py)
    rig = _cut_rig(1.2, script={"candidate_spoke": [
        view("in_qa", [{"say": "Được"}, {"say": "Về việc dùng chỉ mục"}, {"ui": timer}, {"say": "Hết"}])]})
    await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Được"] and rig.driver._continuation  # no later say
    assert ("ui_command", "iv-1", "ui:timer_warning", {"phase": "qa"}) in rig.calls  # the ui still ran


# ---- final review I1: only a plain reply (says, at most a timer warning) can become a continuation ----

CODING_INTRO = "Bây giờ là phần làm bài, có 2 bài, tổng 30 phút."
PROBLEM_1 = "Bài 1: Đếm ký tự. Viết hàm đếm số lần xuất hiện của mỗi ký tự trong chuỗi."


async def test_cut_coding_intro_is_not_a_continuation():
    problem = {"type": "ui:problem", "payload": {"index": 0, "total": 2, "deadline": 900}}
    rig = _cut_rig(1.0, script={"candidate_spoke": [
        view("in_coding", [{"switch_mode": "code"}, {"ui": problem}, {"say": CODING_INTRO}, {"say": PROBLEM_1}]),
        view("in_coding")]})
    await rig.driver.on_candidate_turn("A")  # the last answer opens coding; its intro is cut at 1 s
    assert rig.said == [CODING_INTRO, PROBLEM_1]  # as before R4: the problem is still read
    assert not rig.driver._continuation
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, False]


@pytest.mark.parametrize("extra", [{"switch_mode": "code"}, {"end": True},
                                   {"ui": {"type": "ui:problem", "payload": {}}}])
async def test_any_non_say_action_but_a_timer_warning_makes_the_reply_unmergeable(extra):
    rig = _cut_rig(1.0, script={"candidate_spoke": [view("in_qa", [{"say": "Được"}, {"say": "Tiếp"}, extra])]})
    await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Được", "Tiếp"] and not rig.driver._continuation


class _RealClientWithMic(_RealClient):
    """``_RealClient`` that also forwards ticks and mic changes to the real Session (production order)."""

    async def send(self, interview_id: str, event: dict) -> dict:
        if event["type"] == "candidate_mic":
            self.events.append(event)
            self._ts += 1
            return _real_view(self.session, CandidateMic(ts=self._ts, muted=event["muted"]))
        if event["type"] == "tick":
            self.events.append(event)
            self._ts += 6  # past mic_muted_s (5 s)
            return _real_view(self.session, Tick(ts=self._ts))
        return await super().send(interview_id, event)


async def test_production_refusal_after_a_line_between_loses_nothing(caplog):
    """Task 5 minor: the reply to A is cut (continuation), then the worker's own mic events put a re-asked
    line between A and B (MIC_OFF, then MIC_BACK + the question again, trigger ``mic_back``). The server
    cannot fold B into A any more: it refuses the merge, B is a turn of its own and is answered."""
    rig = _cut_rig(1.2)
    s, _ = _qa_session()
    client = rig.client = rig.driver._client = _RealClientWithMic(s)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._continuation
    await rig.driver.on_mic(True)
    await rig.driver.tick_once()  # muted for > 5 s while a question is open: the mic line
    await rig.driver.on_mic(False)  # back: MIC_BACK and the question again, both said by the worker
    assert MIC_OFF in rig.said and MIC_BACK in rig.said
    assert rig.driver._continuation  # nothing so far voided it: B goes out as a merge
    agent_lines = len([t for t in s.ctx.transcript.turns if t.role == "agent"])
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]
    assert client.candidate_turns() == ["A", "B"]  # nothing lost, nothing folded
    assert len([t for t in s.ctx.transcript.turns if t.role == "agent"]) == agent_lines + 1  # B was answered
    assert rig.driver._turn_failures == 0
    messages = [r.getMessage() for r in caplog.records]
    assert "candidate turn merge refused by the server" in messages
    assert not any("merged after reply started" in m for m in messages)


# ---------- R4b: a reply cut by a hallucinated / empty turn is replayed once if nothing real follows ----------

TWO_SAYS = view("in_qa", [{"say": "Một"}, {"say": "Hai"}])


@pytest.fixture
def fast_cut(monkeypatch):
    """No real 1.5 s waits: tiny grace, quiet-wait and poll."""
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 0.05)
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 0.3)
    monkeypatch.setattr(op, "_CUT_POLL_S", 0.02)


async def _cut_two_says(**kw) -> Rig:
    """The reply "Một", "Hai" starts at t=0 and the candidate cuts it 0.2 s in: a continuation is open."""
    rig = _cut_rig(0.2, script={"candidate_spoke": [TWO_SAYS]})
    for k, v in kw.items():
        setattr(rig, k, v)
    await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Một"] and rig.driver._continuation
    return rig


async def _settle(rig: Rig) -> None:
    """Wait for the scheduled check (if any) to finish, however it ends."""
    task = rig.driver._cut_task
    if task is not None:
        await asyncio.wait([task], timeout=3)
        assert task.done()


async def test_cut_by_hallucination_then_quiet_replays_once(fast_cut, caplog):
    rig = await _cut_two_says()
    assert rig.driver._cut_reply == (1, ["Một", "Hai"])  # the cut say and the one dropped after it
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        rig.driver.note_dropped_transcript()  # a second dropped piece does not schedule a second check
        await _settle(rig)
        rig.driver.note_dropped_transcript()  # nothing left to replay
        await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert not rig.driver._continuation and rig.driver._cut_reply is None
    messages = [r.getMessage() for r in caplog.records]
    assert messages.count("cut reply replayed after a dropped or empty turn (2 says)") == 1
    assert not any("Một" in m or "Hai" in m for m in messages)  # lengths and counts only


async def test_a_dropped_transcript_does_not_clear_the_continuation_at_once(fast_cut):
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    assert rig.driver._continuation and rig.driver._cut_reply is not None
    await _settle(rig)


async def test_cut_by_hallucination_then_real_text_merges_no_replay(fast_cut):
    rig, client = _real_rig(0.2)
    await rig.driver.on_candidate_turn("A")  # the reply is cut by what turns out to be "Amen"
    said = list(rig.said)
    assert rig.driver._continuation
    rig.driver.note_dropped_transcript()  # "Amen" filtered
    rig.clock.t = 0.6
    rig.driver.note_user_speaking()  # real speech inside the grace
    rig.driver.note_user_text()
    await _settle(rig)
    assert rig.said == said  # nothing replayed
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]
    assert client.candidate_turns() == ["A B"]


async def test_dropped_transcript_is_not_the_start_of_the_turn(fast_cut):
    """The cut by "Amen" is not where the real answer starts: the TTL counts from the real speech."""
    rig = _cut_rig(0)
    _timeline(rig, playing=0.0, user=0.3, observed=0.4)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._turn_speech_at == 0.3
    rig.driver.note_dropped_transcript()
    assert rig.driver._turn_speech_at is None
    await _settle(rig)  # it replays (the candidate stayed quiet), ending the continuation


async def test_no_replay_when_user_busy_at_check(fast_cut):
    rig = await _cut_two_says(busy=True)
    rig.driver.note_dropped_transcript()
    await _settle(rig)  # busy through the grace and the whole quiet-wait
    assert rig.said == ["Một"]
    assert rig.driver._continuation  # a real turn after this still merges


async def test_replay_waits_for_the_quiet_window_to_pass(fast_cut, monkeypatch):
    # live: user_busy stays true ~3 s after the candidate stops, longer than the grace
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)  # generous: CI load must not hit the deadline
    rig = await _cut_two_says(busy=True)
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.12)  # past the grace, still busy
    assert rig.said == ["Một"]
    rig.busy = False
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_no_replay_after_newer_response(fast_cut):
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    await rig.driver._handle(view("in_qa", [{"say": "Mới"}]))  # a newer response lands in the grace
    await _settle(rig)
    assert rig.said == ["Một", "Mới"] and rig.driver._cut_reply is None


async def test_replay_waiting_for_the_line_is_dropped_when_a_response_lands(fast_cut):
    rig = await _cut_two_says()
    await rig.driver._run_lock.acquire()  # something else holds the line
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)  # the check is past its grace and queued on the lock
    rig.driver._responses += 1  # a newer response was issued meanwhile
    rig.driver._run_lock.release()
    await _settle(rig)
    assert rig.said == ["Một"]


async def test_no_replay_while_reminding(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "_REMINDING_MAX_S", 0.1)  # F1: the check now waits for the reminder, up to this
    rig = await _cut_two_says()
    rig.reminding.set()
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một"]


# ---------- F1: a proctoring reminder that outlasts the quiet-wait must not eat the replay ----------

async def test_replay_after_a_reminder_longer_than_the_quiet_wait(fast_cut, caplog):
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.02)
    rig.reminding.set()  # before the grace (0.05 s) is over
    await asyncio.sleep(0.5)  # longer than CUT_RECOVERY_BUSY_MAX_S (0.3 s)
    assert rig.said == ["Một"]
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.reminding.clear()
        await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert not rig.driver._continuation and rig.driver._cut_reply is None
    messages = [r.getMessage() for r in caplog.records]
    assert messages.count("cut reply replayed after a dropped or empty turn (2 says)") == 1


async def test_reminder_that_starts_during_the_quiet_wait_does_not_eat_the_wait(fast_cut):
    rig = await _cut_two_says(busy=True)
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)  # past the grace, waiting for the quiet
    rig.reminding.set()
    await asyncio.sleep(0.5)  # the reminder speaks longer than the whole quiet-wait cap
    assert rig.said == ["Một"]
    rig.reminding.clear()
    await asyncio.sleep(0.04)  # still busy after it: only this counts toward the cap (0.3 s), not the 0.5 s
    assert rig.said == ["Một"]
    rig.busy = False
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_reminder_time_does_not_count_toward_the_replay_ttl(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CONTINUATION_TTL_S", 1.0)
    ttl_s = op.CONTINUATION_TTL_S
    # control: the same clock jump with no reminder is past the TTL, so the replay is refused
    ctl = await _cut_two_says()
    ctl.driver.note_dropped_transcript()
    ctl.clock.t = 0.2 + ttl_s + 0.2
    await _settle(ctl)
    assert ctl.said == ["Một"] and ctl.driver._cut_reply is None
    # the whole jump happens while the reminder speaks (0.5 s real held, 1.2 s on the rig clock): replay
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.02)
    rig.reminding.set()
    rig.clock.t = 0.2 + ttl_s + 0.2
    await asyncio.sleep(0.5)
    rig.reminding.clear()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_no_replay_when_the_reminder_outlasts_the_cap(fast_cut, monkeypatch, caplog):
    monkeypatch.setattr(op, "_REMINDING_MAX_S", 0.1)
    rig = await _cut_two_says()
    rig.reminding.set()  # never cleared
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await _settle(rig)  # the task ends, it does not hang on the reminder
    assert rig.said == ["Một"]
    messages = [r.getMessage() for r in caplog.records]
    assert "cut reply not replayed: reminding" in messages
    assert not any("Một" in m or "Hai" in m for m in messages)


async def test_real_text_during_the_reminder_wait_cancels_the_replay(fast_cut, caplog):
    rig = await _cut_two_says()
    rig.reminding.set()
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await asyncio.sleep(0.15)  # past the grace, holding for the reminder
        rig.driver.note_user_speaking()
        rig.driver.note_user_text()  # real words while it speaks
        await _settle(rig)
    assert rig.said == ["Một"]
    assert rig.driver._continuation  # the real turn still merges
    assert "cut reply not replayed: text" in [r.getMessage() for r in caplog.records]
    rig.reminding.clear()


async def test_newer_response_during_the_reminder_wait_cancels_the_replay(fast_cut, caplog):
    rig = await _cut_two_says()
    rig.reminding.set()
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await asyncio.sleep(0.15)  # holding for the reminder
        rig.driver._responses += 1  # a newer response was issued meanwhile
        rig.reminding.clear()
        await _settle(rig)
    assert rig.said == ["Một"]
    assert "cut reply not replayed: newer" in [r.getMessage() for r in caplog.records]


async def test_a_reminder_cutting_the_replay_does_not_replay_a_third_time(fast_cut, caplog):
    rig = await _cut_two_says()
    rig.session.cut, rig.session.cut_by_reminder = [True], True  # the replayed "Một" is cut by a reminder
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await _settle(rig)
    assert rig.said == ["Một", "Một", "Một", "Hai"]  # that say once more (R8), then the rest: no third replay
    assert [r.getMessage() for r in caplog.records].count(
        "cut reply replayed after a dropped or empty turn (2 says)") == 1
    assert rig.driver._cut_reply is None


@pytest.mark.parametrize("busy", [False, True])
async def test_a_reminder_that_starts_while_the_replay_waits_for_the_line_is_waited_for(fast_cut, busy):
    rig = await _cut_two_says(busy=busy)
    await rig.driver._run_lock.acquire()  # something else holds the line
    rig.driver.note_dropped_transcript()
    # the check is past its grace (and, when busy, past the whole quiet cap) and queued on the lock
    await asyncio.sleep(0.5)
    rig.reminding.set()  # a reminder starts meanwhile
    rig.driver._run_lock.release()  # the guard now refuses "reminding", even with the busy tail still on
    await asyncio.sleep(0.5)  # longer than the quiet cap (0.3 s): the reminder does not use it up, the check still waits
    assert rig.said == ["Một"]
    rig.reminding.clear()
    rig.busy = False  # the candidate's busy tail ends after the reminder
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_a_newer_refusal_while_a_reminder_is_on_does_not_retry(fast_cut, caplog):
    rig = await _cut_two_says()
    await rig.driver._run_lock.acquire()  # something else holds the line
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await asyncio.sleep(0.15)  # the check is past its grace and queued on the lock
        rig.reminding.set()
        rig.driver._responses += 1  # a newer response was issued meanwhile
        rig.driver._run_lock.release()  # the guard refuses "newer" (not "reminding")
        await asyncio.sleep(0.1)
        rig.reminding.clear()
        await _settle(rig)
    assert rig.said == ["Một"]
    assert [r.getMessage() for r in caplog.records].count("cut reply not replayed: newer") == 1


@pytest.mark.parametrize("how", ["ended", "away"])
async def test_the_wait_stops_when_the_call_ends_or_the_candidate_leaves(fast_cut, how):
    rig = await _cut_two_says()
    rig.reminding.set()  # the check holds for the reminder (cap 30 s)
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)
    task = rig.driver._cut_task
    assert not task.done()
    if how == "ended":
        rig.driver.ended = True  # the ``end`` action sets it without clearing the cut
    else:
        rig.driver.away = True
    await asyncio.wait([task], timeout=1)
    assert task.done() and rig.said == ["Một"]
    rig.reminding.clear()


async def test_no_replay_while_away(fast_cut):
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    rig.driver.away = True
    await _settle(rig)
    assert rig.said == ["Một"]


@pytest.mark.parametrize("how", ["mark_ended", "session_closed", "dropped", "reconnected"])
async def test_no_replay_after_end_or_drop(fast_cut, how):
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    task = rig.driver._cut_task
    if how == "mark_ended":
        rig.driver.mark_ended()
    elif how == "session_closed":
        await rig.driver.on_session_closed()
    elif how == "dropped":
        await rig.driver.on_dropped()
    else:
        await rig.driver.on_reconnected()
    await asyncio.wait([task], timeout=3)
    assert task.done() and rig.said == ["Một"]
    assert rig.driver._cut_reply is None


async def test_ended_during_the_check_wait_cancels_the_task(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 30.0)  # would hang if the task were not cancelled
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    task = rig.driver._cut_task
    rig.driver.mark_ended()
    await asyncio.wait([task], timeout=3)
    assert task.cancelled()


async def test_empty_turn_after_cut_replays(fast_cut):
    rig = await _cut_two_says()
    await rig.driver.on_candidate_turn("")  # the turn that cut the reply came out empty
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert not rig.driver._continuation and rig.driver._cut_reply is None


async def test_empty_turn_while_candidate_still_busy_replays_when_quiet(fast_cut):
    rig = await _cut_two_says(busy=True)
    await rig.driver.on_candidate_turn("  ")
    assert rig.said == ["Một"] and rig.driver._continuation  # not forgotten, not played over them
    rig.busy = False
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_empty_turn_without_a_cut_reply_just_closes():
    rig = Rig()
    rig.driver.note_user_speaking()
    await rig.driver.on_candidate_turn("")
    assert rig.said == [] and rig.driver._turn_speech_at is None and rig.driver._cut_task is None


async def test_empty_segment_then_quiet_replays(fast_cut):
    rig = await _cut_two_says()
    rig.clock.t = 1.0
    rig.driver.note_segment_empty()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"] and not rig.driver._continuation


async def test_empty_segment_then_real_speech_merges(fast_cut):
    rig, client = _real_rig(0.2)
    await rig.driver.on_candidate_turn("A")
    said = list(rig.said)
    rig.driver.note_segment_empty()  # a cough
    rig.driver.note_user_speaking()
    rig.driver.note_user_text()  # real words inside the grace
    await _settle(rig)
    assert rig.said == said
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]


async def test_the_replay_opens_no_new_merge_window_and_runs_once(fast_cut):
    rig = await _cut_two_says()
    rig.session.cut = [True]  # the replayed line is cut by the candidate again
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một"]  # a cut replay drops its remaining says, like a cut reply ...
    assert not rig.driver._continuation and rig.driver._cut_reply is None  # ... and opens no merge
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một"]


async def test_replay_does_not_run_after_the_candidate_started_a_real_turn(fast_cut):
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    rig.driver.note_user_text()  # real text arrived: its turn will merge
    await _settle(rig)
    assert rig.said == ["Một"] and rig.driver._continuation


async def test_non_reply_cut_keeps_no_replay_state():
    rig = _cut_rig(1.2, script={"tick": [view("in_qa", [{"say": "Bạn còn đó không?"}])]})
    await rig.driver.tick_once()
    assert rig.driver._cut_reply is None
    rig.driver.note_dropped_transcript()
    assert rig.driver._cut_task is None


# ---------- R4b fix round 1 ----------

async def test_whole_turn_dropped_after_text_then_quiet_replays_once(fast_cut):
    # on_user_turn_completed dropped a merged turn whose FINALs all passed the stt_node: text was noted
    rig = await _cut_two_says()
    rig.driver.note_user_speaking()
    rig.driver.note_user_text()
    rig.driver.note_dropped_turn()
    assert rig.driver._turn_speech_at is None and not rig.driver._turn_has_text  # the turn closed
    assert rig.driver._continuation  # kept: a real turn right after still merges
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert not rig.driver._continuation and rig.driver._cut_reply is None


async def test_whole_turn_dropped_then_late_real_turn_is_not_merged(fast_cut, caplog):
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)  # cut at 0.3, observed 0.4
    rig.driver.note_user_text()
    rig.busy = True  # still "busy" through the whole wait: no replay, the continuation stays open
    rig.driver.note_dropped_turn()
    await _settle(rig)
    assert rig.driver._continuation
    rig.busy = False
    merges, expired = await _turn_b(rig, 25.0, caplog)  # a new answer 25 s after the cut
    assert merges == [False, False] and expired


async def test_replay_reports_playout(fast_cut):
    rig = Rig({"candidate_spoke": [TWO_SAYS]}, report_playout=True)
    rig.session.cut = [True]
    rig.session.on_cut = lambda: setattr(rig.clock, "t", 0.2)
    await rig.driver.on_candidate_turn("A")
    rig.driver._reminded = True
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "agent_spoke"]
    assert rig.driver._reminded is False


async def test_quiet_wait_also_waits_for_a_speaking_reminder(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)
    rig = await _cut_two_says()
    rig.reminding.set()
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)  # past the grace: the reminder is still speaking
    assert rig.said == ["Một"]
    rig.reminding.clear()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


# ---------- R4b final review: the check starts at the cut, not at a hook ----------

async def test_cut_with_no_hook_at_all_replays_once_when_quiet(fast_cut):
    # live cough: livekit drops the empty recognition without any event, no hook is ever called
    rig = await _cut_two_says()
    assert rig.driver._cut_task is not None  # scheduled by the cut itself
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert not rig.driver._continuation and rig.driver._cut_reply is None


async def test_cut_then_real_text_during_the_wait_merges_without_a_hook(fast_cut):
    rig, client = _real_rig(0.2)
    await rig.driver.on_candidate_turn("A")
    said = list(rig.said)
    rig.clock.t = 0.6
    rig.driver.note_user_speaking()
    rig.driver.note_user_text()  # real words settle it, no dropped transcript involved
    await _settle(rig)
    assert rig.said == said
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(client)] == [False, True]


async def test_dropped_transcript_after_the_quiet_wait_gave_up_rearms_the_check(fast_cut):
    rig = await _cut_two_says(busy=True)
    await _settle(rig)  # busy through grace + quiet-wait: gave up, nothing replayed
    assert rig.said == ["Một"] and rig.driver._continuation
    rig.busy = False
    rig.clock.t = 3.0  # still within CONTINUATION_TTL_S of the cut
    first = rig.driver._cut_task
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"] and rig.driver._cut_task is not first


async def test_dropped_transcript_after_the_ttl_does_not_replay(fast_cut):
    rig = await _cut_two_says(busy=True)
    await _settle(rig)
    rig.busy = False
    rig.clock.t = op.CONTINUATION_TTL_S + 1.0  # the continuation window is over
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một"]
    assert rig.driver._cut_reply is None  # nothing to replay; the continuation itself is left to the merge TTL


async def test_empty_turn_while_a_reminder_speaks_waits_then_replays(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)
    rig = await _cut_two_says()
    rig.reminding.set()
    await rig.driver.on_candidate_turn("")
    await asyncio.sleep(0.15)
    assert rig.said == ["Một"]  # the reminder holds the line
    rig.reminding.clear()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


# ---------- R4b re-review: the replay's age limit must not end a long real continuation ----------

@pytest.mark.parametrize("hook", ["dropped_transcript", "segment_empty"])
async def test_late_hook_during_a_long_real_continuation_keeps_the_merge(fast_cut, caplog, hook):
    # cut at 0.3 s, a 20 s answer split in several segments: first FINAL at 11 s, a hook at 12 s re-arms the
    # check past CONTINUATION_TTL_S; the check must not void the continuation of the turn still being said
    rig = _cut_rig(0)
    await _cut_then_turn_a(rig)
    rig.busy = True
    await _settle(rig)  # the cut-time check gave up: the candidate is talking
    rig.clock.t = 11.0
    rig.driver.note_user_text()
    rig.clock.t = 12.0
    (rig.driver.note_dropped_transcript if hook == "dropped_transcript" else rig.driver.note_segment_empty)()
    await _settle(rig)
    assert rig.driver._continuation  # no replay, and the continuation is not touched
    merges, expired = await _turn_b(rig, 20.0, caplog)
    assert merges == [False, True] and not expired


async def test_no_replay_while_busy_at_check_whatever_the_hook_timing(fast_cut):
    # also covered by test_no_replay_when_user_busy_at_check; here with hooks arriving in the middle
    rig = await _cut_two_says(busy=True)
    rig.driver.note_segment_empty()
    await asyncio.sleep(0.1)
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một"]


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



# ---------- M2: R20 in the closing part ----------

async def test_worker_restart_in_the_closing_part_rejoins_like_any_part():
    """The server's rejoin in in_closing says REJOIN and asks for the invitation again (FSM ``_rejoined``,
    test_rejoining_the_closing_part_reinvites); the worker only has to send left + rejoined and run it."""
    from app.agents.interview_core.lines import CLOSING_INVITE

    rig = Rig({"candidate_left": [view("disconnected")],
               "candidate_rejoined": [view("in_closing", [{"say": REJOIN}, {"say": CLOSING_INVITE}])]})
    await rig.driver.bootstrap(view("in_closing"))
    assert rig.client.events == [{"type": "candidate_left"}, {"type": "candidate_rejoined"}]
    assert rig.said == [REJOIN, CLOSING_INVITE] and rig.calls == []


async def test_worker_restart_in_the_closing_part_with_a_real_session():
    """M2 + M6 end to end: the server's real rejoin in in_closing re-invites through the Runner."""
    from app.agents.interview_core.lines import CLOSING_INVITE
    from app.contracts import HrOverrides

    s = Session.create("s-1", make_request(overrides=HrOverrides(skip_coding=True, closing_minutes=5)),
                       Variant.V3, mock_ports())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))
    for i in range(8):
        s.send(QuizAnswered(ts=T0 + 70 + i, index=i, choice="A"))
    s.send(PartSubmitted(ts=T0 + 120))
    t = T0 + 130
    while s.ctx.state.value == "in_qa":
        s.send(CandidateSpoke(ts=t, text=ANSWER))
        s.send(Tick(ts=t + 5))  # R5: the last answer is heard out on a tick
        t += 20
    assert s.ctx.state.value == "in_closing"
    left = _real_view(s, CandidateLeft(ts=t))
    rejoined = _real_view(s, CandidateRejoined(ts=t + 30))
    rig = Rig({"candidate_left": [left], "candidate_rejoined": [rejoined]})
    await rig.driver.bootstrap(view("in_closing"))
    assert rig.client.events == [{"type": "candidate_left"}, {"type": "candidate_rejoined"}]
    assert rig.said == [REJOIN, CLOSING_INVITE] and rig.calls == []


# ---------- G2: a proctoring reminder keeps the pending turn ----------

def test_has_pending_turn_false_when_quiet_and_no_text():
    rig = Rig()
    assert rig.driver.has_pending_turn() is False and rig.driver.turn_has_text is False


def test_has_pending_turn_true_with_a_kept_final():
    rig = Rig()
    rig.driver.note_user_text()
    assert rig.driver.has_pending_turn() is True and rig.driver.turn_has_text is True


def test_has_pending_turn_true_while_the_candidate_speaks():
    rig = Rig(busy=True, speaking=True)
    assert rig.driver.has_pending_turn() is True and rig.driver.turn_has_text is False


async def test_has_pending_turn_false_once_the_turn_is_consumed():
    rig = Rig()
    rig.driver.note_user_text()
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.driver.has_pending_turn() is False


async def test_a_held_fragment_no_longer_keeps_the_turn_pending():
    """G2-C review: a fragment held for merging is taken by the merge: it is not an unsent FINAL any more.
    The turn start stays (R4), and the merge still sends both fragments together."""
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)  # the first send is in flight: the turn is open
    rig.clock.t = 5.0
    rig.driver.note_user_speaking()  # the next fragment's speech starts ...
    rig.driver.note_user_text()  # ... and its FINAL is kept
    assert rig.driver.turn_has_text is True
    await rig.driver.on_candidate_turn("bạn nghe mình rõ không")  # held for merging
    assert rig.driver.turn_has_text is False  # the merge owns the text now
    assert rig.driver.has_pending_turn() is False  # quiet, nothing else in flight
    assert rig.driver._turn_speech_at == 5.0  # R4: the start is kept across holds
    await first
    sent = [(e["text"], e.get("merge", False)) for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert sent == [("Alo", False), ("bạn nghe mình rõ không", True)]  # both fragments, together
    assert rig.said == ["Đáp AB"]


async def test_has_pending_turn_false_run7_final_after_the_stop_and_turn_delivered():
    """G2 live test (run7): the FINAL came after the stop, LiveKit delivered the turn, nothing in flight."""
    rig = Rig(busy=True, stopped_at=10.0)  # quiet window, speech stopped at t=10
    rig.clock.t = 10.1
    rig.driver.note_user_text()  # the FINAL outcome, after the stop
    rig.clock.t = 10.2
    await rig.driver.on_candidate_turn(ANSWER)  # the natural end of turn delivered it
    rig.clock.t = 10.3
    assert rig.driver.has_pending_turn() is False


async def test_has_pending_turn_true_two_segments_second_stt_in_flight():
    """An answer with a pause: segment 1 was delivered after segment 2 stopped, segment 2 is recognised."""
    rig = Rig(busy=True)
    rig.clock.t = 5.0
    rig.driver.note_user_text()  # segment 1's FINAL
    rig.stopped_at = 10.0  # segment 2 ended
    rig.in_flight = 1  # its recognition is running
    rig.clock.t = 10.3
    await rig.driver.on_candidate_turn(ANSWER)  # EOU delivered segment 1 only
    rig.clock.t = 10.4
    assert rig.driver.has_pending_turn() is True


async def test_has_pending_turn_true_two_segments_between_vad_end_and_recognize_start():
    """Same timing, but the recognition has not started yet (in_flight 0) and segment 2 has no outcome."""
    rig = Rig(busy=True)
    rig.clock.t = 5.0
    rig.driver.note_user_text()
    rig.stopped_at = 10.0
    rig.clock.t = 10.3
    await rig.driver.on_candidate_turn(ANSWER)
    rig.clock.t = 10.4
    assert rig.in_flight == 0
    assert rig.driver.has_pending_turn() is True


def test_has_pending_turn_true_when_an_stt_request_is_in_flight_outside_the_quiet_window():
    rig = Rig(busy=False, stopped_at=10.0)
    rig.in_flight = 1
    assert rig.driver.has_pending_turn() is True


def test_has_pending_turn_true_when_no_outcome_was_recorded_yet():
    rig = Rig(busy=True, stopped_at=10.0)
    assert rig.driver.has_pending_turn() is True


def test_has_pending_turn_true_when_the_stop_and_the_outcome_are_equal():
    rig = Rig(busy=True, stopped_at=10.0)
    rig.clock.t = 10.0
    rig.driver.note_segment_empty()  # an outcome at exactly the stop time
    assert rig.driver.has_pending_turn() is True


@pytest.mark.parametrize("outcome", ["empty", "dropped"])
def test_has_pending_turn_false_once_an_empty_or_dropped_segment_outcome_came_after_the_stop(outcome):
    rig = Rig(busy=True, stopped_at=10.0)
    rig.clock.t = 10.1
    (rig.driver.note_segment_empty if outcome == "empty" else rig.driver.note_dropped_transcript)()
    assert rig.driver.has_pending_turn() is False


def test_has_pending_turn_false_outside_the_quiet_window_even_if_the_speech_is_newer():
    rig = Rig(busy=False, stopped_at=10.0)
    assert rig.driver.has_pending_turn() is False


def test_has_pending_turn_false_with_nothing_at_all():
    rig = Rig()
    assert rig.driver.has_pending_turn() is False


def test_has_pending_turn_falls_back_to_user_busy_without_the_hooks():
    driver = OrchestratorDriver(FakeClient(None, "in_qa"), FakeBackend([]), "iv-1", max_failures=3,
                                unreachable_s=60.0, reminding=asyncio.Event(), user_busy=lambda: True)
    assert driver.has_pending_turn() is True


# ---------- asr: the audit trail of what the ASR fixer changed (Task 7) ----------

SEG_A = {"raw": "em dùng phát a pi", "replacements": [{"original": "phát a pi", "replacement": "FastAPI",
                                                        "layer": "match", "score": 0.857}]}
SEG_B = {"raw": "bản đồ", "replacements": [{"original": "bản đồ", "replacement": "pandas", "layer": "llm"}]}
SEG_C = {"raw": "cát và", "replacements": [{"original": "cát và", "replacement": "cache", "layer": "match"}]}


async def test_candidate_turn_sends_asr_field():
    rig = Rig()
    await rig.driver.on_candidate_turn("t", [SEG_A])
    assert rig.client.events[0] == {"type": "candidate_spoke", "text": "t", "asr": [SEG_A]}


async def test_turn_without_asr_has_no_asr_key():
    rig = Rig()
    await rig.driver.on_candidate_turn("t")
    await rig.driver.on_candidate_turn("t", None)
    await rig.driver.on_candidate_turn("t", [])
    assert rig.client.events == [{"type": "candidate_spoke", "text": "t"}] * 3


async def test_merged_fragments_carry_their_asr():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp ABC"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo", [SEG_A]))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe", [SEG_B])
    await rig.driver.on_candidate_turn("mình rõ không", [SEG_C])
    await first
    sent = _spoke_events(rig.client)
    assert sent[0]["asr"] == [SEG_A]
    assert sent[1]["text"] == "bạn nghe mình rõ không" and sent[1]["merge"] is True
    assert sent[1]["asr"] == [SEG_B, SEG_C]
    assert rig.driver._merge_asr == [] and rig.driver._merge_buf == []


async def test_merged_fragments_without_asr_have_no_asr_key():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp AB"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo", [SEG_A]))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe mình rõ không")
    await first
    assert "asr" not in _spoke_events(rig.client)[1]


async def test_continuation_turn_carries_asr():
    rig, client = _real_rig(1.2)
    await rig.driver.on_candidate_turn("A")  # cut inside the window
    await rig.driver.on_candidate_turn("B", [SEG_A])
    sent = _spoke_events(client)
    assert sent[0] == {"type": "candidate_spoke", "text": "A"}
    assert sent[1] == {"type": "candidate_spoke", "text": "B", "merge": True, "asr": [SEG_A]}


async def test_dropped_held_fragments_drop_their_asr():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]), httpx.ReadTimeout("slow")]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A", [SEG_A]))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B", [SEG_B])
    await first
    assert rig.said == ["Đáp A", APOLOGY]
    assert rig.driver._merge_buf == [] and rig.driver._merge_asr == []


async def test_failed_first_send_drops_held_asr():
    rig = Rig({"candidate_spoke": [httpx.ReadTimeout("slow")]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A", [SEG_A]))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B", [SEG_B])
    await first
    assert rig.driver._merge_buf == [] and rig.driver._merge_asr == []


async def test_asr_is_clamped_before_sending():
    big = {"raw": "x" * 5000, "replacements": [
        {"original": f"o{i}", "replacement": f"r{i}", "layer": "match"} for i in range(25)]
        + [{"original": "o" * 81, "replacement": "ok", "layer": "match"},
           {"original": "ok", "replacement": "r" * 81, "layer": "llm"}]}
    rig = Rig()
    await rig.driver.on_candidate_turn("t", [big] + [SEG_A] * 40)
    asr = rig.client.events[0]["asr"]
    assert len(asr) == 30
    assert len(asr[0]["raw"]) == 4000 and len(asr[0]["replacements"]) == 20
    assert all(len(r["original"]) <= 80 and len(r["replacement"]) <= 80 for r in asr[0]["replacements"])
    assert asr[1] == SEG_A


async def test_asr_with_oversize_replacement_text_is_trimmed_not_sent_raw():
    long_one = {"raw": "r", "replacements": [{"original": "o" * 81, "replacement": "ok", "layer": "match"},
                                             {"original": "a", "replacement": "b", "layer": "match"}]}
    rig = Rig()
    await rig.driver.on_candidate_turn("t", [long_one])
    assert rig.client.events[0]["asr"] == [{"raw": "r", "replacements": [
        {"original": "a", "replacement": "b", "layer": "match"}]}]


# ---------- vocabulary: fetched in the background, never on the turn's path ----------

async def _drain(driver) -> None:
    while driver._bg:
        await asyncio.gather(*list(driver._bg))


async def test_vocabulary_fetched_after_bootstrap_and_on_coding():
    got: list[list[str]] = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig({"candidate_joined": [view("in_qa")]}, on_vocabulary=on_vocab)
    rig.client.vocab_terms = ["FastAPI"]
    await rig.driver.bootstrap(view("scheduled"))
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 1 and got == [["FastAPI"]]
    rig.client.vocab_terms = ["FastAPI", "pandas"]
    await rig.driver._handle(view("in_coding"))
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 2 and got == [["FastAPI"], ["FastAPI", "pandas"]]
    await rig.driver._handle(view("in_coding"))  # the first sight only
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 2


async def test_vocabulary_is_fetched_even_when_bootstrap_has_nothing_to_send():
    rig = Rig(on_vocabulary=lambda terms: asyncio.sleep(0))
    await rig.driver.bootstrap(view("precheck"))
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 1


async def test_vocabulary_not_fetched_without_on_vocabulary():
    rig = Rig()
    await rig.driver.bootstrap(view("scheduled"))
    await rig.driver._handle(view("in_coding"))
    await asyncio.sleep(0.01)
    assert rig.client.vocab_calls == 0 and not rig.driver._bg


async def test_vocabulary_unchanged_terms_are_not_pushed_again():
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_terms = ["FastAPI"]
    await rig.driver.refresh_vocabulary()
    await rig.driver.refresh_vocabulary()
    assert rig.client.vocab_calls == 2 and got == [["FastAPI"]]


async def test_vocabulary_fetch_failure_keeps_old_terms(caplog):
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_error = httpx.ConnectError("secret-host-name")
    with caplog.at_level(logging.WARNING):
        await rig.driver.refresh_vocabulary()  # does not raise
    assert got == [] and rig.client.vocab_calls == 1
    assert "vocabulary fetch failed: ConnectError" in caplog.text and "secret-host-name" not in caplog.text
    rig.client.vocab_error = None
    rig.client.vocab_terms = ["FastAPI"]
    await rig.driver.refresh_vocabulary()  # a later fetch still works
    assert got == [["FastAPI"]]


async def test_vocabulary_fetch_has_a_hard_total_timeout(monkeypatch):
    monkeypatch.setattr(op, "VOCAB_TIMEOUT_S", 0.05)
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_delay = 5.0
    rig.client.vocab_terms = ["FastAPI"]
    t0 = asyncio.get_running_loop().time()
    await rig.driver.refresh_vocabulary()
    assert asyncio.get_running_loop().time() - t0 < 1.0 and got == []


async def test_vocabulary_callback_failure_is_swallowed():
    async def on_vocab(terms):
        raise RuntimeError("bad")

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_terms = ["FastAPI"]
    await rig.driver.refresh_vocabulary()  # does not raise


async def test_vocabulary_fetch_never_blocks_a_turn():
    rig = Rig({"candidate_joined": [view("in_qa")]}, on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_delay = 5.0  # a hanging GET
    await asyncio.wait_for(rig.driver.bootstrap(view("scheduled")), 1)  # bootstrap returns, the fetch runs on
    await asyncio.wait_for(rig.driver.on_candidate_turn("t"), 1)
    assert [e["type"] for e in rig.client.events] == ["candidate_joined", "candidate_spoke"]
    for task in list(rig.driver._bg):
        task.cancel()


async def test_client_get_zero_timeout_is_not_replaced_by_the_default():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={})

    client = _client(handler)
    await client._get("/x", timeout=0)
    await client._get("/x")
    await client._get("/x", timeout=1.5)
    assert seen == [0, 75.0, 1.5]


async def test_last_said_tracks_spoken_line():
    rig = Rig()
    assert rig.driver.last_said == ""
    await rig.driver.run([{"say": "Câu một"}, {"say": "Câu hai"}])
    assert rig.driver.last_said == "Câu hai" and rig.said == ["Câu một", "Câu hai"]


# ---------- review fixes: asr data never loses a turn (I-1) ----------

NAN_SEG = {"raw": "x", "replacements": [{"original": "a", "replacement": "b", "layer": "llm", "score": float("nan")}]}


def _real_client_rig(*, delay: float = 0.0):
    """Rig whose client is a real OrchestratorClient on a MockTransport: bodies are really JSON-encoded."""
    bodies: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        if delay:
            await asyncio.sleep(delay)
        extra = {"retracted": 1} if len(bodies) > 1 else {}
        return httpx.Response(200, json={**view("in_qa", [{"say": f"Đáp {len(bodies)}"}]), **extra})

    rig = Rig()
    rig.client = rig.driver._client = _client(handler)
    return rig, bodies


async def test_unserializable_asr_never_loses_the_first_send(caplog):
    rig, bodies = _real_client_rig()
    with caplog.at_level(logging.INFO):
        await rig.driver.on_candidate_turn("lời ứng viên", [NAN_SEG])
    assert bodies == [{"type": "candidate_spoke", "text": "lời ứng viên"}]  # sent, no asr key
    assert rig.said == ["Đáp 1"]  # no apology
    assert "asr dropped" in caplog.text and "lời ứng viên" not in caplog.text


async def test_unserializable_asr_never_loses_the_merge_send():
    rig, bodies = _real_client_rig(delay=0.05)
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo", [SEG_A]))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe", [NAN_SEG])
    await first
    assert bodies[0]["asr"] == [SEG_A]
    assert bodies[1] == {"type": "candidate_spoke", "text": "bạn nghe", "merge": True}
    assert rig.said == ["Đáp 2"]


async def test_unserializable_asr_on_a_continuation_turn_is_dropped_too():
    rig, bodies = _real_client_rig()
    rig.driver._continuation = True
    rig.driver._cut_seen_at = rig.clock.t
    await rig.driver.on_candidate_turn("B", [NAN_SEG])
    assert bodies == [{"type": "candidate_spoke", "text": "B", "merge": True}]


def test_asr_body_drops_what_will_not_serialize():
    assert op._asr_body([NAN_SEG]) == {}
    assert op._asr_body([{"raw": "x", "replacements": [{"original": "a", "replacement": object()}]}]) == {}
    assert op._asr_body([{"raw": "x", "replacements": [{"original": "a", "replacement": "b", "score": 0.5}]}])["asr"]
    assert op._asr_body(None) == {} and op._asr_body([]) == {}


# ---------- review fixes: vocabulary retries, ordering, shape ----------

async def test_coding_vocabulary_fetch_retries_after_a_failure_at_most_twice():
    rig = Rig(on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_error = httpx.ReadTimeout("slow")
    for _ in range(6):  # six in_coding responses, every fetch fails
        await rig.driver._handle(view("in_coding"))
        await _drain(rig.driver)
    assert rig.client.vocab_calls == 3  # the first try + 2 retries


async def test_coding_vocabulary_retry_stops_after_a_success():
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_error = httpx.ReadTimeout("slow")
    await rig.driver._handle(view("in_coding"))
    await _drain(rig.driver)
    rig.client.vocab_error = None
    rig.client.vocab_terms = ["pandas"]
    await rig.driver._handle(view("in_coding"))  # retry succeeds
    await _drain(rig.driver)
    await rig.driver._handle(view("in_coding"))  # no more
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 2 and got == [["pandas"]]


async def test_coding_vocabulary_is_not_retried_on_404():
    rig = Rig(on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_error = httpx.HTTPStatusError(
        "nope", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
    for _ in range(3):
        await rig.driver._handle(view("in_coding"))
        await _drain(rig.driver)
    assert rig.client.vocab_calls == 1  # an old server: do not poll it on every tick


async def test_vocabulary_refreshes_are_serialized_older_never_wins():
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_queue = [(0.1, ["old"]), (0.0, ["new"])]  # the first call is slow
    older = asyncio.create_task(rig.driver.refresh_vocabulary())
    await asyncio.sleep(0.01)
    await rig.driver.refresh_vocabulary()  # started later: must be applied after the older one
    await older
    assert got == [["old"], ["new"]] and rig.driver._vocab_terms == ["new"]


@pytest.mark.parametrize("raw", [{"terms": "FastAPI"}, {"terms": [1, 2]}, {"terms": None}, {}, ["FastAPI"]])
async def test_malformed_vocabulary_response_is_a_failed_fetch(raw, caplog):
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_raw = raw
    with caplog.at_level(logging.WARNING):
        await rig.driver.refresh_vocabulary()
    assert got == [] and "vocabulary fetch failed" in caplog.text


# ---------- Task 7 review (M-8, M-9, M-3, M-10): httpx-exact check, bootstrap retries, early fetch, per-segment drop ----------

LONE_SURROGATE_SEG = {"raw": "x\ud800y", "replacements": []}  # json.dumps escapes it, httpx's utf-8 encode refuses it


def test_asr_body_check_matches_httpx_on_a_lone_surrogate():
    """M-8: httpx encodes with ensure_ascii=False, so a lone surrogate raises there: it must be caught here."""
    assert op._asr_body([LONE_SURROGATE_SEG]) == {}
    with pytest.raises(UnicodeEncodeError):  # what the real client would have raised on the send
        json.dumps([LONE_SURROGATE_SEG], ensure_ascii=False, allow_nan=False).encode("utf-8")


async def test_a_lone_surrogate_in_asr_never_loses_the_turn():
    rig, bodies = _real_client_rig()
    await rig.driver.on_candidate_turn("lời ứng viên", [LONE_SURROGATE_SEG])
    assert bodies == [{"type": "candidate_spoke", "text": "lời ứng viên"}]
    assert rig.said == ["Đáp 1"]  # sent, no apology


def test_asr_body_keeps_the_good_segments_and_drops_only_the_bad_ones():
    """M-10"""
    assert op._asr_body([SEG_A, NAN_SEG, SEG_B, LONE_SURROGATE_SEG]) == {"asr": [SEG_A, SEG_B]}
    assert op._asr_body([NAN_SEG, LONE_SURROGATE_SEG]) == {}


async def test_a_merged_send_drops_only_the_unserializable_segments(caplog):
    rig, bodies = _real_client_rig(delay=0.05)
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo", [SEG_A]))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe", [NAN_SEG, SEG_B])  # held: one bad, one good segment
    with caplog.at_level(logging.INFO):
        await first
    assert bodies[0]["asr"] == [SEG_A]
    assert bodies[1] == {"type": "candidate_spoke", "text": "bạn nghe", "merge": True, "asr": [SEG_B]}
    assert rig.said == ["Đáp 2"]
    assert "asr dropped" in caplog.text and "bạn nghe" not in caplog.text  # counts only


# M-9: the bootstrap (Q&A) fetch is retried like the coding one

async def test_bootstrap_vocabulary_fetch_retries_after_a_failure_at_most_twice():
    rig = Rig(on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_error = httpx.ReadTimeout("slow")
    await rig.driver.bootstrap(view("scheduled"))
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 1  # no response yet: nothing to retry on
    for _ in range(6):  # six responses, every fetch fails
        await rig.driver._handle(view("in_qa"))
        await _drain(rig.driver)
    assert rig.client.vocab_calls == 3  # the first try + 2 retries


async def test_bootstrap_vocabulary_retry_stops_after_a_success():
    got: list = []

    async def on_vocab(terms):
        got.append(terms)

    rig = Rig(on_vocabulary=on_vocab)
    rig.client.vocab_error = httpx.ReadTimeout("slow")
    await rig.driver.bootstrap(view("scheduled"))
    await _drain(rig.driver)
    rig.client.vocab_error = None
    rig.client.vocab_terms = ["FastAPI"]
    for _ in range(4):
        await rig.driver._handle(view("in_qa"))
        await _drain(rig.driver)
    assert rig.client.vocab_calls == 2 and got == [["FastAPI"]]


async def test_bootstrap_vocabulary_is_not_retried_on_404():
    rig = Rig(on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_error = httpx.HTTPStatusError(
        "nope", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
    await rig.driver.bootstrap(view("scheduled"))
    for _ in range(3):
        await rig.driver._handle(view("in_qa"))
        await _drain(rig.driver)
    assert rig.client.vocab_calls == 1


async def test_bootstrap_vocabulary_retry_is_skipped_once_terms_are_loaded():
    """Terms came from another fetch (the coding one) meanwhile: the pending Q&A retry has nothing left to do."""
    rig = Rig(on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_error = httpx.ReadTimeout("slow")
    await rig.driver.bootstrap(view("scheduled"))
    await _drain(rig.driver)
    rig.driver._vocab_terms = ["pandas"]  # loaded by a refresh in between
    await rig.driver._handle(view("in_qa"))
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 1


# M-3: the fetch starts once the bootstrap sends have returned, before the greeting plays

async def test_bootstrap_vocabulary_fetch_starts_before_the_greeting_plays():
    rig = Rig({"candidate_joined": [view("in_qa", [{"say": "Chào bạn"}])]},
              on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.session.playout_s = 0.05  # the greeting takes a while to play
    real_send, real_vocab = rig.client.send, rig.client.vocabulary

    async def send(interview_id, event):
        resp = await real_send(interview_id, event)
        rig.log.append(f"sent:{event['type']}")
        return resp

    async def vocabulary(interview_id):
        rig.log.append("vocab")
        return await real_vocab(interview_id)

    rig.client.send, rig.client.vocabulary = send, vocabulary
    await rig.driver.bootstrap(view("scheduled"))
    await _drain(rig.driver)
    assert rig.client.vocab_calls == 1  # still exactly one fetch
    # after the worker's own send returned (the GET waits for the server's session lock), before the playout
    assert rig.log.index("sent:candidate_joined") < rig.log.index("vocab") < rig.log.index("playout")


async def test_a_slow_early_fetch_does_not_hold_the_greeting():
    rig = Rig({"candidate_joined": [view("in_qa", [{"say": "Chào bạn"}])]},
              on_vocabulary=lambda terms: asyncio.sleep(0))
    rig.client.vocab_delay = 5.0
    await asyncio.wait_for(rig.driver.bootstrap(view("scheduled")), 1)
    assert rig.said == ["Chào bạn"]
    for task in list(rig.driver._bg):
        task.cancel()


# ---------- Task 8 review: R4b treats an ASR fix in flight as busy (asr_in_flight hook) ----------

async def test_replay_waits_for_an_asr_fix_in_flight_then_a_real_turn_merges(fast_cut, monkeypatch, caplog):
    """The quiet tail is over, but a fix is running: the FINAL it works on is a real turn, no replay over it."""
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)  # generous: CI load must not hit the deadline
    rig = await _cut_two_says()  # user_busy False: the quiet tail is over
    fix = {"n": 1}
    rig.driver._asr_in_flight = lambda: fix["n"]
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)  # past the grace (0.05 s): without the hook the reply is replayed here
    assert rig.said == ["Một"]
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        fix["n"] = 0
        rig.driver.note_user_text()  # the fix ended, the kept FINAL reached the driver
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: text" in caplog.text
    assert rig.driver._continuation  # the turn that follows still merges
    await rig.driver.on_candidate_turn("B")
    assert rig.client.events[-1].get("merge") is True and rig.said == ["Một"]


async def test_replay_happens_after_the_fix_when_nothing_real_came(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)
    rig = await _cut_two_says()
    fix = {"n": 1}
    rig.driver._asr_in_flight = lambda: fix["n"]
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)
    assert rig.said == ["Một"]
    fix["n"] = 0  # the fix ended with no kept text (e.g. the FINAL was a hallucination)
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_a_fix_that_never_ends_cannot_hold_the_replay_guard(fast_cut, caplog):
    """The wait is still bounded by CUT_RECOVERY_BUSY_MAX_S, and the guard then refuses as "busy"."""
    rig = await _cut_two_says()
    rig.driver._asr_in_flight = lambda: 1
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: busy" in caplog.text


async def test_without_the_hook_the_replay_is_as_before(fast_cut):
    rig = await _cut_two_says()
    assert rig.driver._asr_in_flight is None
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_a_failing_asr_hook_counts_as_not_busy(fast_cut):
    rig = await _cut_two_says()

    def boom() -> int:
        raise RuntimeError("bug")

    rig.driver._asr_in_flight = boom
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


# ---------- Task 8 review round 2: R4b also waits while the candidate's STT request is in flight ----------

async def test_replay_waits_while_the_stt_is_in_flight_then_a_real_text_blocks_it(fast_cut, monkeypatch, caplog):
    """Quiet tail over, no fixer: the answer is still in STT. No replay over it; its text refuses the replay."""
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)  # generous: CI load must not hit the deadline
    rig = await _cut_two_says(in_flight=1)  # user_busy False, one STT request running
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)  # past the grace (0.05 s): without the check the reply is replayed here
    assert rig.said == ["Một"]
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.in_flight = 0
        rig.driver.note_user_text()  # the STT outcome: a kept FINAL
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: text" in caplog.text
    assert rig.driver._continuation  # the turn that follows still merges


async def test_replay_happens_after_an_empty_stt_outcome(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)
    rig = await _cut_two_says(in_flight=1)
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)
    assert rig.said == ["Một"]
    rig.in_flight = 0
    rig.driver.note_segment_empty()  # the request ended with nothing
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_an_stt_request_that_never_ends_cannot_hold_the_replay_guard(fast_cut, caplog):
    rig = await _cut_two_says(in_flight=1)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: busy" in caplog.text


async def test_replay_without_an_stt_hook_is_as_before(fast_cut):
    rig = await _cut_two_says()
    rig.driver._stt_in_flight = None  # a driver built without the hook
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


# ---------- live run g2: a FINAL yielded to LiveKit but not delivered yet is a turn on its way ----------

async def test_r4b_waits_for_an_undelivered_final(fast_cut, monkeypatch, caplog):
    """The quiet tail is over and nothing is in flight, but a FINAL waits inside LiveKit: no replay over it."""
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)  # generous: CI load must not hit the deadline
    rig = await _cut_two_says()
    waiting = {"n": 1}
    rig.driver._undelivered_finals = lambda: waiting["n"]
    rig.driver.note_dropped_transcript()
    await asyncio.sleep(0.15)  # past the grace (0.05 s): without the hook the reply is replayed here
    assert rig.said == ["Một"]
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        waiting["n"] = 0  # LiveKit delivered it
        rig.driver.note_user_text()
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: text" in caplog.text
    assert rig.driver._continuation  # the turn that follows still merges


async def test_an_undelivered_final_that_never_arrives_cannot_hold_the_replay_guard(fast_cut, caplog):
    rig = await _cut_two_says()
    rig.driver._undelivered_finals = lambda: 1
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: busy" in caplog.text


async def test_a_failing_undelivered_hook_counts_as_not_busy(fast_cut):
    rig = await _cut_two_says()

    def boom() -> int:
        raise RuntimeError("bug")

    rig.driver._undelivered_finals = boom
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]


async def test_has_pending_turn_true_while_a_final_waits_inside_livekit():
    """Turn 1 was delivered (its text consumed, the quiet window over); seg2's FINAL is yielded, not delivered."""
    rig = Rig(busy=False, stopped_at=1.0)
    waiting = {"n": 0}
    rig.driver._undelivered_finals = lambda: waiting["n"]
    rig.clock.t = 10.0
    rig.driver.note_user_text()
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.driver.has_pending_turn() is False and rig.driver.turn_has_text is False
    waiting["n"] = 1
    assert rig.driver.has_pending_turn() is True and rig.driver.turn_has_text is True
    waiting["n"] = 0
    assert rig.driver.has_pending_turn() is False and rig.driver.turn_has_text is False


async def test_has_pending_turn_ignores_a_failing_undelivered_hook():
    rig = Rig(busy=False, stopped_at=1.0)

    def boom() -> int:
        raise RuntimeError("bug")

    rig.driver._undelivered_finals = boom
    assert rig.driver.has_pending_turn() is False and rig.driver.turn_has_text is False
