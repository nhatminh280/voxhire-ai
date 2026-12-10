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
from app.orchestrator.store.graph import Session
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
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.said: list[str] = []
        self.interruptions: list[bool] = []
        self.closed = False
        self.cut: list[bool] = []  # per say, in order: was it cut off (Handle.interrupted)? default no
        self.on_cut = None  # called when a say is cut, e.g. to end the call meanwhile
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
                 in_flight=0, on_vocabulary=None, language="vi") -> None:
        self.log: list[str] = []
        self.client = FakeClient(script, default_state)
        self.backend = FakeBackend(self.log)
        self.session = FakeSession(self.log)
        self.clock = FakeClock()
        self.busy = busy
        self.agent_is_busy = agent_busy
        self.in_flight = in_flight  # G2: STT requests running
        self.driver = OrchestratorDriver(
            self.client, self.backend, "iv-1", max_failures=max_failures,
            unreachable_s=unreachable_s, user_busy=lambda: self.busy, agent_busy=lambda: self.agent_is_busy,
            stt_in_flight=lambda: self.in_flight,
            clock=self.clock, report_playout=report_playout, on_vocabulary=on_vocabulary, language=language)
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
    await rig.driver.bootstrap(view("completed"))
    await rig.driver.bootstrap(view("completed"))
    assert rig.calls == [("end",)]
    assert rig.client.events == []


async def test_bootstrap_awaiting_hr_leaves_backend_interview_open(caplog):
    # C1: "HR decides": the worker stops but the backend interview is not ended by it
    rig = Rig()
    with caplog.at_level(logging.INFO):
        await rig.driver.bootstrap(view("awaiting_hr"))
    assert rig.calls == [] and rig.said == [] and rig.client.events == []
    assert rig.driver.ended
    assert any("awaiting HR decision: backend interview left open" in r.getMessage() for r in caplog.records)
    await rig.driver.on_session_closed()
    assert rig.calls == []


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
    assert rig.calls == []  # C1: awaiting_hr is "HR decides": the worker leaves, the backend interview stays open
    assert rig.driver.ended


async def test_end_state_without_end_action_still_ends():
    # R21: the driver does not rely on the server having put {"end": True} in the actions.
    rig = Rig({"tick": [view("completed", [{"say": "Tạm biệt"}])]})
    await rig.driver.tick_once()
    assert rig.said == ["Tạm biệt"]
    assert rig.calls == [("end",)]


async def test_awaiting_hr_stops_the_worker_without_backend_end():
    rig = Rig({"tick": [view("awaiting_hr", [{"say": "Tạm biệt"}, {"end": True}])]})
    await rig.driver.tick_once()
    assert rig.said == ["Tạm biệt"] and rig.driver.ended
    assert rig.calls == []
    await rig.driver.on_session_closed()  # the room closes afterwards: still no backend end
    assert rig.calls == []


@pytest.mark.parametrize("state", ["evaluating", "completed", "failed", "canceled", "awaiting_review"])
async def test_other_end_states_still_end_the_backend_once(state):
    rig = Rig({"tick": [view(state, [{"end": True}])]})
    await rig.driver.tick_once()
    assert rig.calls == [("end",)] and rig.driver.ended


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


async def test_english_session_says_english_apology_and_failed_line(monkeypatch):
    # R2: the worker's own lines follow the session language (config.language)
    from app.orchestrator.actions import FAILED_LINE_EN
    from app.text_vi import has_vietnamese_marks

    boom = httpx.ReadTimeout("slow")
    rig = Rig({"candidate_spoke": [boom] * 2}, max_failures=3, language="en")
    for _ in range(2):
        await rig.driver.on_candidate_turn("I would use an index.")
    assert rig.said == [op.APOLOGY_EN] * 2 and not has_vietnamese_marks(op.APOLOGY_EN)
    monkeypatch.setattr(op, "BOOTSTRAP_RETRY_S", 0)
    rig = Rig({"candidate_joined": [BOOM, BOOM]}, ready=False, language="en-US")
    await rig.driver.bootstrap(view("scheduled"))
    assert rig.said == [FAILED_LINE_EN] and rig.calls == [("end",)]


async def test_vietnamese_apology_is_unchanged():
    assert APOLOGY == "Xin lỗi, mình gặp chút trục trặc. Bạn nói lại giúp mình nhé?"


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
        rig.client, rig.backend, "iv-2", max_failures=3, unreachable_s=60.0, user_busy=lambda: False)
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
    await rig.driver._run_lock.acquire()  # holds the run lock, so the close lands while the run waits for the line (before it starts)
    turn = asyncio.create_task(rig.driver.on_candidate_turn(ANSWER))
    while not rig.client.events:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # the turn response is in, the say is waiting
    await rig.driver.on_session_closed()
    rig.driver._run_lock.release()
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
    rig = Rig({"candidate_left": [view("completed")]})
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
    rig = Rig({"tick": [view("completed")]})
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
    assert rig.calls == [] and rig.driver.ended  # C1: awaiting_hr: HR decides, the backend end is not sent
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
    assert rig.calls == []  # C1: the network-drop path ends like the clean leave: HR decides


async def test_window_expiry_retries_after_a_failed_tick():
    rig = Rig({"tick": [httpx.ConnectError("down"), view("completed")]})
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
    await rig.driver._run_lock.acquire()  # holds the run lock, so the cancel lands while the run waits for the line (before it starts)
    tick = asyncio.create_task(rig.driver.tick_once())
    while not rig.client.events:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    tick.cancel()  # the wiring cancels a slow tick when the session closes
    await asyncio.gather(tick, return_exceptions=True)
    rig.driver._run_lock.release()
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


# ---------- a line the candidate cuts is not replayed by the say itself ----------

async def test_say_cut_by_candidate_is_logged_not_replayed(caplog):
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Câu hỏi"}])]})
    rig.session.cut = [True]  # the candidate talked over it
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn(ANSWER)
    assert rig.said == ["Câu hỏi"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(r.levelno == logging.INFO and "candidate" in r.getMessage() for r in caplog.records)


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


def _cut_rig(cut_at_s: float, *, script=None) -> Rig:
    """Rig whose first say starts at t=0 and is cut by the candidate at ``cut_at_s``."""
    rig = Rig(script)
    rig.session.cut = [True]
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
    monkeypatch.setattr(op, "CUT_RECHECK_MAX_S", 0.0)  # one look, then give up (the re-check tests raise it)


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


# ---------- the replay check and the age limit of a cut reply ----------

async def test_replay_is_refused_past_the_ttl(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CONTINUATION_TTL_S", 1.0)
    rig = await _cut_two_says()
    rig.driver.note_dropped_transcript()
    rig.clock.t = 0.2 + op.CONTINUATION_TTL_S + 0.2  # the clock jumps past the window while the check waits
    await _settle(rig)
    assert rig.said == ["Một"] and rig.driver._cut_reply is None


async def test_real_text_during_the_quiet_wait_cancels_the_replay(fast_cut, caplog):
    rig = await _cut_two_says(busy=True)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await asyncio.sleep(0.15)  # past the grace, waiting for the quiet
        rig.driver.note_user_speaking()
        rig.driver.note_user_text()  # real words while the candidate is still busy
        await _settle(rig)
    assert rig.said == ["Một"]
    assert rig.driver._continuation  # the real turn still merges
    assert "cut reply not replayed: text" in [r.getMessage() for r in caplog.records]


async def test_newer_response_during_the_quiet_wait_cancels_the_replay(fast_cut, caplog):
    rig = await _cut_two_says(busy=True)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await asyncio.sleep(0.15)  # waiting for the quiet
        rig.driver._responses += 1  # a newer response was issued meanwhile
        rig.busy = False
        await _settle(rig)
    assert rig.said == ["Một"]
    assert "cut reply not replayed: newer" in [r.getMessage() for r in caplog.records]


async def test_a_newer_refusal_is_logged_once_and_not_retried(fast_cut, caplog):
    rig = await _cut_two_says()
    await rig.driver._run_lock.acquire()  # something else holds the line
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_dropped_transcript()
        await asyncio.sleep(0.15)  # the check is past its grace and queued on the lock
        rig.driver._responses += 1  # a newer response was issued meanwhile
        rig.driver._run_lock.release()  # the guard refuses "newer"
        await asyncio.sleep(0.1)
        await _settle(rig)
    assert rig.said == ["Một"]
    assert [r.getMessage() for r in caplog.records].count("cut reply not replayed: newer") == 1


@pytest.mark.parametrize("how", ["ended", "away"])
async def test_the_wait_stops_when_the_call_ends_or_the_candidate_leaves(fast_cut, how):
    rig = await _cut_two_says(busy=True)  # the check waits for the quiet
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
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert [e["type"] for e in rig.client.events] == ["candidate_spoke", "agent_spoke"]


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


async def test_empty_turn_while_the_candidate_is_busy_waits_then_replays(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)
    rig = await _cut_two_says(busy=True)
    await rig.driver.on_candidate_turn("")
    await asyncio.sleep(0.15)
    assert rig.said == ["Một"]  # the quiet-wait holds the replay
    rig.busy = False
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


# ---------- R4c: a reply is held while the candidate speaks again; B: the resume start survives a cut ----------

HELD = "reply held: the candidate is speaking again"


def _on_first_turn_sent(rig: Rig, during) -> list[dict]:
    """``during()`` runs while the server makes the reply to the first candidate turn sent from now on (after the
    commit, before the reply reaches the driver). Returns the list the candidate_spoke responses are kept in."""
    send, responses = rig.client.send, []

    async def wrapped(interview_id: str, event: dict) -> dict:
        out = await send(interview_id, event)
        if event["type"] == "candidate_spoke":
            responses.append(out)
            if len(responses) == 1:
                during()
        return out

    rig.client.send = wrapped
    return responses


def _says(resp: dict) -> list[str]:
    return [a["say"] for a in resp.get("actions") or [] if "say" in a]


def _resume_rig(during, **kw) -> tuple[Rig, list[dict]]:
    """Rig with a real mock Session: turn A commits at t=10 and ``during(rig)`` runs while its reply is made (at
    t=10.5)."""
    rig = Rig(**kw)
    s, _ = _qa_session()
    rig.client = rig.driver._client = _RealClient(s)
    rig.clock.t = 9.0
    rig.driver.note_user_speaking()  # turn A's own speech, before its commit

    def run() -> None:
        rig.clock.t = 10.5
        during(rig)

    responses = _on_first_turn_sent(rig, run)
    rig.clock.t = 10.0
    return rig, responses


def _resumes(rig: Rig) -> None:
    rig.driver.note_user_speaking()
    rig.session.user_state = "speaking"  # livekit's AgentSession.user_state


def _messages(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records]


async def test_reply_held_while_candidate_speaks_again(fast_cut, caplog):
    rig, responses = _resume_rig(_resumes, report_playout=True)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    held = _says(responses[0])
    assert held and rig.said == []  # nothing spoken over the candidate
    assert HELD in _messages(caplog)
    assert rig.driver._continuation and rig.driver._cut_reply == (rig.driver._responses, held)
    assert rig.driver._cut_gap_s == 0.0 and rig.driver._cut_seen_at == 10.5
    assert rig.driver._cut_candidate_at == 10.5 and rig.driver._turn_speech_at == 10.5
    assert not any(e["type"] == "agent_spoke" for e in rig.client.events)  # nothing played: no agent_spoke
    rig.session.user_state = "listening"
    rig.driver.note_user_text()
    rig.clock.t = 14.0
    await rig.driver.on_candidate_turn("B")
    assert [e.get("merge", False) for e in _spoke_events(rig.client)] == [False, True]
    assert rig.client.candidate_turns() == ["A B"]  # the server folded the pause back and took the held reply back
    assert rig.said == _says(responses[1]) and rig.said  # the reply to the merged turn is played


@pytest.mark.parametrize("on_its_way", ["stt_in_flight", "undelivered_final", "kept_final"])
async def test_reply_held_while_resumed_words_on_their_way(fast_cut, caplog, on_its_way):
    def resumed_and_stopped(rig: Rig) -> None:
        rig.driver.note_user_speaking()
        rig.session.user_state = "listening"  # they stopped again: only their words are still coming
        if on_its_way == "stt_in_flight":
            rig.in_flight = 1
        elif on_its_way == "undelivered_final":
            rig.driver._undelivered_finals = lambda: 1
        else:
            rig.driver.note_user_text()

    rig, responses = _resume_rig(resumed_and_stopped)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    assert rig.said == [] and HELD in _messages(caplog)
    assert rig.driver._cut_reply == (rig.driver._responses, _says(responses[0]))


async def test_reply_plays_when_candidate_silent_in_quiet_tail(fast_cut, caplog):
    def quiet_tail(rig: Rig) -> None:
        rig.busy = True  # user_busy: they spoke less than 3 s ago (turn A itself), no new speech since the commit
        rig.session.user_state = "listening"

    rig, responses = _resume_rig(quiet_tail)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    assert rig.said == _says(responses[0]) and rig.said  # played at once, as before R4c
    assert HELD not in _messages(caplog) and not rig.driver._continuation


async def test_reply_plays_when_resumed_speech_was_noise(fast_cut, caplog):
    def noise(rig: Rig) -> None:
        rig.driver.note_user_speaking()
        rig.clock.t = 11.0
        rig.driver.note_segment_empty()  # the segment ended with no transcript: not the start of a turn

    rig, responses = _resume_rig(noise)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    assert rig.said == _says(responses[0]) and rig.said
    assert HELD not in _messages(caplog) and not rig.driver._continuation


@pytest.mark.parametrize("hook", ["segment_empty", "dropped_transcript", "none"])
async def test_held_reply_replayed_when_continuation_is_noise(fast_cut, caplog, hook):
    rig, responses = _resume_rig(_resumes)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
        assert rig.said == []
        rig.session.user_state = "listening"
        rig.clock.t = 11.5
        if hook == "segment_empty":
            rig.driver.note_segment_empty()
        elif hook == "dropped_transcript":
            rig.driver.note_dropped_transcript()  # "none": livekit dropped an empty recognition with no event
        await _settle(rig)
    held = _says(responses[0])
    assert rig.said == held  # played once, after the quiet
    assert f"cut reply replayed after a dropped or empty turn ({len(held)} says)" in _messages(caplog)
    assert not rig.driver._continuation and rig.driver._cut_reply is None


async def test_held_reply_not_replayed_after_merge(fast_cut, caplog):
    rig, responses = _resume_rig(_resumes, busy=True)  # the check waits for the quiet while they speak
    await rig.driver.on_candidate_turn("A")
    await asyncio.sleep(0.1)  # past the grace: the check is in its quiet-wait
    task = rig.driver._cut_task
    assert task is not None and not task.done() and rig.said == []
    rig.session.user_state = "listening"
    rig.driver.note_user_text()
    rig.clock.t = 14.0
    await rig.driver.on_candidate_turn("B")  # merged and answered
    rig.busy = False
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await asyncio.wait([task], timeout=3)
        await _settle(rig)
    assert rig.said == _says(responses[1])  # the held lines never play on top of the merged answer
    assert not any("cut reply replayed" in m for m in _messages(caplog))
    assert rig.driver._cut_reply is None


@pytest.mark.parametrize("extra", [{"switch_mode": "coding"},
                                   {"ui": {"type": "ui:problem", "payload": {"index": 0}}}])
async def test_non_mergeable_reply_not_held(fast_cut, caplog, extra):
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Một"}, extra])]})
    _on_first_turn_sent(rig, lambda: _resumes(rig))
    rig.clock.t = 10.0
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    assert rig.said == ["Một"] and len(rig.calls) == 1  # runs as before R4c
    assert HELD not in _messages(caplog) and not rig.driver._continuation


async def test_hold_after_a_cut_still_schedules_its_own_check(fast_cut, monkeypatch, caplog):
    """The previous reply was cut and its check still waits; the new response cancels it in the same step as the
    hold. The hold must start a check of its own, or a held reply with no hook after it would never be replayed."""
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 30.0)
    rig = _cut_rig(0.2, script={"candidate_spoke": [TWO_SAYS, view("in_qa", [{"say": "Ba"}])]})
    await rig.driver.on_candidate_turn("A")
    old = rig.driver._cut_task
    assert rig.said == ["Một"] and old is not None and not old.done()
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 0.05)

    def resumes_again() -> None:
        rig.clock.t = 5.0
        _resumes(rig)

    _on_first_turn_sent(rig, resumes_again)
    rig.clock.t = 4.0
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("B")  # the continuation; its reply arrives while they speak again
        assert HELD in _messages(caplog) and rig.driver._cut_task is not old
        rig.session.user_state = "listening"
        await asyncio.wait([old], timeout=1)
        await _settle(rig)
    assert old.cancelled()
    assert rig.said == ["Một", "Ba"]  # the held reply is replayed with no hook at all


@pytest.mark.parametrize("how", ["mark_ended", "session_closed", "away"])
async def test_held_reply_not_replayed_after_end_or_drop(fast_cut, how):
    rig, _ = _resume_rig(_resumes)
    await rig.driver.on_candidate_turn("A")
    task = rig.driver._cut_task
    assert task is not None
    rig.session.user_state = "listening"
    if how == "mark_ended":
        rig.driver.mark_ended()
    elif how == "session_closed":
        await rig.driver.on_session_closed()
    else:
        rig.driver.away = True
    await asyncio.wait([task], timeout=3)
    assert task.done() and rig.said == []


def _held_on_a_final(rig: Rig) -> None:
    """Resumed and stopped; a FINAL was yielded to LiveKit and is not delivered (``rig.pending`` of them)."""
    rig.driver.note_user_speaking()
    rig.session.user_state = "listening"
    rig.driver._undelivered_finals = lambda: rig.pending


async def test_held_reply_replayed_after_a_lost_final_expires(fast_cut, monkeypatch, caplog):
    """The check gives up while a FINAL is undelivered (busy); LiveKit loses it and the count expires with no
    driver hook. The check looks again and the held reply is played."""
    monkeypatch.setattr(op, "CUT_RECHECK_MAX_S", 5.0)
    rig, responses = _resume_rig(_held_on_a_final)
    rig.pending = 1
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
        assert rig.said == [] and rig.driver._cut_reply is not None
        await asyncio.sleep(0.5)  # past the grace and the quiet-wait cap: refused "busy"
        assert rig.said == [] and "cut reply not replayed: busy" in _messages(caplog)
        rig.pending = 0  # UNDELIVERED_TTL_S expiry: silent
        await _settle(rig)
    assert rig.said == _says(responses[0])
    assert not rig.driver._continuation and rig.driver._cut_reply is None


async def test_held_reply_rechecks_end_at_the_held_cap(fast_cut, monkeypatch, caplog):
    """Still busy until HELD_REPLY_MAX_S after the hold (a held reply has no 10 s ttl): the checks stop with one
    ``ttl`` line, the reply is not played, the continuation stays for a late real turn."""
    monkeypatch.setattr(op, "CUT_RECHECK_MAX_S", 5.0)
    rig, _ = _resume_rig(_resumes, busy=True)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
        await asyncio.sleep(0.5)
        task = rig.driver._cut_task
        assert task is not None and not task.done() and rig.said == []  # looking again, not given up
        rig.clock.t = 10.5 + op.CONTINUATION_TTL_S + 0.1
        await asyncio.sleep(0.5)  # more than one round of grace + quiet-wait: the guard ran
        assert not task.done() and "cut reply not replayed: ttl" not in _messages(caplog)  # 10 s: still held
        rig.clock.t = 10.5 + op.HELD_REPLY_MAX_S + 0.1
        await _settle(rig)
    assert rig.said == [] and rig.driver._cut_reply is None and rig.driver._continuation
    assert _messages(caplog).count("cut reply not replayed: ttl") == 1


async def test_rechecks_stop_at_the_cap_even_if_the_clock_stands_still(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECHECK_MAX_S", 0.5)
    rig, _ = _resume_rig(_resumes, busy=True)  # busy for good, the injected clock never moves
    await rig.driver.on_candidate_turn("A")
    await _settle(rig)
    assert rig.said == [] and rig.driver._cut_reply is not None  # a later hook can still schedule a check


@pytest.mark.parametrize("hook", ["segment_empty", "dropped_transcript"])
async def test_held_on_words_replays_at_once_when_the_segment_comes_back_empty(fast_cut, monkeypatch, hook):
    """Held only because the resumed segment's STT was running (LiveKit not "speaking"): when it comes back empty,
    the check runs at once, not after the grace."""
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 30.0)  # the grace would hang the test

    def held_on_stt(rig: Rig) -> None:
        rig.driver.note_user_speaking()
        rig.session.user_state = "listening"
        rig.in_flight = 1

    rig, responses = _resume_rig(held_on_stt)
    await rig.driver.on_candidate_turn("A")
    assert rig.said == []
    rig.in_flight = 0
    (rig.driver.note_segment_empty if hook == "segment_empty" else rig.driver.note_dropped_transcript)()
    await _settle(rig)
    assert rig.said == _says(responses[0])


async def test_held_on_words_still_waits_while_another_segment_is_transcribed(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 2.0)

    def held_on_stt(rig: Rig) -> None:
        rig.driver.note_user_speaking()
        rig.session.user_state = "listening"
        rig.in_flight = 1

    rig, responses = _resume_rig(held_on_stt)
    await rig.driver.on_candidate_turn("A")
    rig.driver.note_segment_empty()  # one segment came back empty, another one's STT still runs
    await asyncio.sleep(0.15)
    assert rig.said == []
    rig.in_flight = 0
    await _settle(rig)
    assert rig.said == _says(responses[0])


async def test_held_reply_released_by_its_own_signals_not_the_quiet_tail(fast_cut, monkeypatch):
    """A cough while the reply was being made: held on its STT. It comes back empty, LiveKit is not "speaking",
    no STT runs: played at once, although user_busy's 3 s quiet tail is still on."""
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 30.0)  # waiting out the tail would hang the test

    def cough(rig: Rig) -> None:
        rig.driver.note_user_speaking()
        rig.session.user_state = "listening"
        rig.in_flight = 1

    rig, responses = _resume_rig(cough, busy=True)
    await rig.driver.on_candidate_turn("A")
    rig.in_flight = 0
    rig.driver.note_segment_empty()
    await _settle(rig)
    assert rig.busy and rig.said == _says(responses[0])


async def test_held_while_speaking_released_when_livekit_stops_not_after_the_tail(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 30.0)
    rig, responses = _resume_rig(_resumes, busy=True)
    await rig.driver.on_candidate_turn("A")
    await asyncio.sleep(0.15)  # past the grace: LiveKit still says "speaking"
    assert rig.said == []
    rig.session.user_state = "listening"  # the resumed speech was a noise LiveKit dropped with no event
    await _settle(rig)
    assert rig.busy and rig.said == _says(responses[0])


async def test_a_cut_reply_still_waits_for_the_quiet_tail(fast_cut):
    """R4b unchanged: the candidate heard part of a reply they cut; its replay waits for user_busy's quiet."""
    rig = await _cut_two_says(busy=True)
    rig.session.user_state = "listening"
    rig.driver.note_dropped_transcript()
    await _settle(rig)
    assert rig.said == ["Một"]


async def test_held_reply_replayed_once_after_livekit_lost_the_text(fast_cut, caplog):
    """Held while the candidate speaks (t=10.5); they go on 2 s, the FINAL is kept (text flag) and yielded to
    LiveKit, which loses that turn: the undelivered FINAL expires 8 s later (UNDELIVERED_TTL_S) and the agent calls
    ``note_turn_lost``, past CONTINUATION_TTL_S from the hold. The held question is asked once (their words are
    gone: better than silence), no "text" loop, no "ttl"."""
    def held_while_speaking(rig: Rig) -> None:
        _resumes(rig)
        rig.driver._undelivered_finals = lambda: rig.pending

    rig, responses = _resume_rig(held_while_speaking)
    rig.pending = 0
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
        assert rig.said == []
        rig.clock.t = 12.5  # 2 s more speech, then the FINAL is kept and yielded
        rig.session.user_state = "listening"
        rig.driver.note_user_text()
        rig.pending = 1
        await _settle(rig)  # refused "text": the turn is on its way
        assert rig.said == []
        rig.clock.t = 12.5 + 8.0 + 0.3  # UNDELIVERED_TTL_S after the FINAL (+ the timer's slack): LiveKit lost it
        assert rig.clock.t - rig.driver._cut_seen_at > op.CONTINUATION_TTL_S
        rig.pending = 0
        rig.driver.note_turn_lost()
        await _settle(rig)
    assert rig.said == _says(responses[0])
    messages = _messages(caplog)
    assert messages.count("cut reply not replayed: text") == 1 and "cut reply not replayed: ttl" not in messages
    assert messages.count(f"cut reply replayed after a dropped or empty turn ({len(rig.said)} says)") == 1


async def test_held_reply_lost_turn_still_waits_while_livekit_says_speaking(fast_cut, monkeypatch):
    """The lost-turn release keeps the guard's other checks: the candidate speaks again -> it waits, then plays."""
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 30.0)
    rig, responses = _resume_rig(_resumes)
    await rig.driver.on_candidate_turn("A")
    rig.driver.note_user_text()
    rig.clock.t = 30.0
    rig.driver.note_turn_lost()  # LiveKit still says "speaking"
    await asyncio.sleep(0.15)
    assert rig.said == []
    rig.session.user_state = "listening"
    await _settle(rig)
    assert rig.said == _says(responses[0])


async def test_a_lost_held_reply_is_not_replayed_past_its_hard_cap(fast_cut, caplog):
    """The lost-turn path has no 10 s ttl, but a hard cap: a check that gave up "busy" leaves the reply pending,
    and an empty hook HELD_REPLY_MAX_S after the hold must not ask the question that late."""
    rig, _ = _resume_rig(_resumes)
    await rig.driver.on_candidate_turn("A")
    rig.driver.note_user_text()
    rig.clock.t = 21.0
    rig.driver.note_turn_lost()  # LiveKit still says "speaking": the check gives up "busy"
    await _settle(rig)
    assert rig.said == [] and rig.driver._cut_reply is not None
    rig.session.user_state = "listening"
    rig.clock.t = 10.5 + op.HELD_REPLY_MAX_S + 1.0
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_segment_empty()
        await _settle(rig)
    assert rig.said == [] and rig.driver._cut_reply is None
    assert _messages(caplog).count("cut reply not replayed: ttl") == 1


async def test_a_cut_reply_keeps_its_ttl_when_livekit_lost_the_turn(fast_cut, caplog):
    """R4b unchanged: the candidate heard part of a reply they cut; past the ttl it is not replayed."""
    rig = await _cut_two_says()
    rig.driver.note_user_text()
    await _settle(rig)  # refused "text"
    rig.clock.t = 0.2 + op.CONTINUATION_TTL_S + 1.0
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        rig.driver.note_turn_lost()
        await _settle(rig)
    assert rig.said == ["Một"] and "cut reply not replayed: ttl" in _messages(caplog)


def test_turn_lost_with_nothing_pending_changes_nothing():
    rig = Rig()
    rig.clock.t = 3.0
    rig.driver.note_user_speaking()
    rig.driver.note_user_text()
    rig.driver.note_turn_lost()
    assert rig.driver._turn_speech_at == 3.0 and rig.driver._turn_has_text
    assert rig.driver._cut_task is None and not rig.driver._continuation


async def test_held_while_speaking_rechecks_at_once_after_an_empty_segment(fast_cut, monkeypatch):
    """F2: held while LiveKit said "speaking"; that segment comes back empty: checked at once, without the grace,
    and released only once LiveKit is not "speaking" any more."""
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 30.0)  # the grace would hang the test
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 30.0)
    rig, responses = _resume_rig(_resumes)
    await rig.driver.on_candidate_turn("A")
    rig.driver.note_segment_empty()  # LiveKit still says "speaking"
    await asyncio.sleep(0.15)
    assert rig.said == []
    rig.session.user_state = "listening"
    await _settle(rig)
    assert rig.said == _says(responses[0])


async def test_held_reply_replayed_after_a_long_resumed_speech_that_ends_empty(fast_cut, monkeypatch, caplog):
    """M1: held while speaking; they speak 12 s more, the segment comes back empty: replayed, no 10 s ttl."""
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 30.0)
    rig, responses = _resume_rig(_resumes)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
        rig.clock.t = 10.5 + 12.0
        rig.session.user_state = "listening"
        rig.driver.note_segment_empty()
        await _settle(rig)
    assert rig.said == _says(responses[0]) and "cut reply not replayed: ttl" not in _messages(caplog)


async def test_empty_turn_rechecks_a_held_reply_at_once(fast_cut, monkeypatch):
    """M2: the resumed speech became an empty LiveKit turn: the held reply is checked at once, not after the grace."""
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 30.0)
    rig, responses = _resume_rig(_resumes)
    await rig.driver.on_candidate_turn("A")
    rig.session.user_state = "listening"
    await rig.driver.on_candidate_turn("")
    await _settle(rig)
    assert rig.said == _says(responses[0])


async def test_a_cut_reply_rechecks_after_busy_in_production_config(fast_cut, monkeypatch, caplog):
    """R4b with the real re-check budget: busy at the grace and through the quiet-wait cap, quiet later -> the cut
    reply is replayed once, with no hook."""
    monkeypatch.setattr(op, "CUT_RECHECK_MAX_S", op.CONTINUATION_TTL_S)
    rig = await _cut_two_says(busy=True)
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await asyncio.sleep(0.6)  # grace + cap passed at least once: refused "busy"
        assert rig.said == ["Một"] and "cut reply not replayed: busy" in _messages(caplog)
        rig.busy = False
        await _settle(rig)
    assert rig.said == ["Một", "Một", "Hai"]
    assert _messages(caplog).count("cut reply replayed after a dropped or empty turn (2 says)") == 1


# ---- final review I1: a reply that changes part is never held ----

def _progress(phase: str, index: int | None) -> dict:
    return {"phase": phase, "parts": [{"phase": phase, "status": "current", "index": index, "total": 3}]}


@pytest.mark.parametrize("before,after", [
    (view("in_qa"), view("in_closing", [{"say": "Bạn có câu hỏi nào không?"}])),
    ({**view("in_coding"), "progress": _progress("coding", 1)},
     {**view("in_coding", [{"say": "Bài tiếp theo"}]), "progress": _progress("coding", 2)}),
])
async def test_reply_that_changes_part_is_played_not_held(fast_cut, caplog, before, after):
    """v2 strips switch_mode / ui, so the says of a part change look mergeable; the server would refuse the merge
    (another phase / not a reply trigger) and the line would be lost. A new state or current part: played."""
    rig = Rig({"candidate_spoke": [after]})
    await rig.driver._handle(before)
    _on_first_turn_sent(rig, lambda: _resumes(rig))
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    assert rig.said == _says(after) and HELD not in _messages(caplog)


async def test_next_main_question_in_qa_is_still_held(fast_cut, caplog):
    """In Q&A the next main question is a reply trigger the server can take back: the index change does not count."""
    rig = Rig({"candidate_spoke": [{**view("in_qa", [{"say": "Câu 2"}]), "progress": _progress("qa", 2)}]})
    await rig.driver._handle({**view("in_qa"), "progress": _progress("qa", 1)})
    _on_first_turn_sent(rig, lambda: _resumes(rig))
    with caplog.at_level(logging.INFO, logger=op.logger.name):
        await rig.driver.on_candidate_turn("A")
    assert rig.said == [] and HELD in _messages(caplog)


# ---- final review I2: a VAD segment still open counts as speaking ----

async def test_open_segment_holds_and_keeps_holding_until_its_words_settle(fast_cut, monkeypatch):
    monkeypatch.setattr(op, "CUT_RECOVERY_GRACE_S", 0.0)
    monkeypatch.setattr(op, "CUT_RECOVERY_BUSY_MAX_S", 30.0)

    def open_segment(rig: Rig) -> None:
        rig.driver.note_user_speaking()
        rig.session.user_state = "listening"  # the session VAD ended first
        rig.segment_open = True  # the STT stream's own VAD segment is still open
        rig.driver._speech_open = lambda: rig.segment_open

    rig, responses = _resume_rig(open_segment)
    await rig.driver.on_candidate_turn("A")
    assert rig.said == []  # held: the segment is open
    await asyncio.sleep(0.1)
    assert rig.said == []  # not released while it is open
    rig.segment_open, rig.in_flight = False, 1  # the segment closes, its STT starts
    await asyncio.sleep(0.1)
    assert rig.said == []
    rig.in_flight = 0
    rig.driver.note_segment_empty()
    await _settle(rig)
    assert rig.said == _says(responses[0])


def test_a_failing_open_segment_hook_counts_as_closed():
    rig = Rig()

    def boom() -> bool:
        raise RuntimeError("probe gone")

    rig.driver._speech_open = boom
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    assert rig.driver._segment_open() is False and rig.driver._speaking_again() is False


class _ResumeDuringSend(_RealClient):
    """The candidate's "speaking" fires at ``speak_at``: while the server makes the reply to turn A (before the
    reply's first say is issued at ``issue_at``), or at the cut (after it)."""

    def __init__(self, session, rig: Rig, speak_at: float, issue_at: float) -> None:
        super().__init__(session)
        self.rig, self.speak_at, self.issue_at, self.n = rig, speak_at, issue_at, 0

    async def send(self, interview_id: str, event: dict) -> dict:
        out = await super().send(interview_id, event)
        if event["type"] == "candidate_spoke" and self.n == 0:
            self.n += 1
            if self.speak_at < self.issue_at:  # resumed before the say (livekit no longer "speaking" by then)
                self.rig.clock.t = self.speak_at
                self.rig.driver.note_user_speaking()
            else:
                self.rig.session.on_cut = self._speaks_then_cut
            self.rig.clock.t = self.issue_at
        return out

    def _speaks_then_cut(self) -> None:
        self.rig.clock.t = self.speak_at
        self.rig.driver.note_user_speaking()
        self.rig.clock.t = 11.2


def _resume_cut_rig(speak_at: float) -> Rig:
    rig = _cut_rig(11.2)  # the reply's first say is issued at 11.0 and cut at 11.2
    s, _ = _qa_session()
    rig.client = rig.driver._client = _ResumeDuringSend(s, rig, speak_at, 11.0)
    rig.clock.t = 10.0
    return rig


async def test_cut_reply_merges_when_resumed_before_say_issued_long_continuation(caplog):
    rig = _resume_cut_rig(10.8)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._continuation
    assert rig.driver._turn_speech_at == 10.8 and rig.driver._cut_candidate_at == 10.8
    merges, expired = await _turn_b(rig, 11.2 + 10.5, caplog)  # one long segment, committed 10.5 s after the cut
    assert merges == [False, True] and not expired
    assert rig.client.candidate_turns() == ["A B"]


async def test_cut_reply_resumed_after_say_issued_unchanged(caplog):
    rig = _resume_cut_rig(11.1)
    await rig.driver.on_candidate_turn("A")
    assert rig.driver._continuation
    assert rig.driver._turn_speech_at == 11.1 and rig.driver._cut_candidate_at == 11.1
    merges, expired = await _turn_b(rig, 11.2 + 10.5, caplog)
    assert merges == [False, True] and not expired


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


# ---------- G2: the open turn (turn_has_text) and the STT work in flight (_stt_busy) ----------

def test_turn_has_text_false_and_stt_idle_when_quiet_and_no_text():
    rig = Rig()
    assert rig.driver.turn_has_text is False and rig.driver._stt_busy() is False


def test_turn_has_text_true_with_a_kept_final():
    rig = Rig()
    rig.driver.note_user_text()
    assert rig.driver.turn_has_text is True


async def test_turn_has_text_false_once_the_turn_is_consumed():
    rig = Rig()
    rig.driver.note_user_text()
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.driver.turn_has_text is False and rig.driver._stt_busy() is False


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
    assert rig.driver._stt_busy() is False  # nothing else in flight
    assert rig.driver._turn_speech_at == 5.0  # R4: the start is kept across holds
    await first
    sent = [(e["text"], e.get("merge", False)) for e in rig.client.events if e["type"] == "candidate_spoke"]
    assert sent == [("Alo", False), ("bạn nghe mình rõ không", True)]  # both fragments, together
    assert rig.said == ["Đáp AB"]


def test_stt_busy_true_while_an_stt_request_is_in_flight():
    rig = Rig(busy=False, in_flight=1)
    assert rig.driver._stt_busy() is True and rig.driver.turn_has_text is False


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


async def test_turn_has_text_and_stt_busy_while_a_final_waits_inside_livekit():
    """Turn 1 was delivered (its text consumed, the quiet window over); seg2's FINAL is yielded, not delivered."""
    rig = Rig(busy=False)
    waiting = {"n": 0}
    rig.driver._undelivered_finals = lambda: waiting["n"]
    rig.clock.t = 10.0
    rig.driver.note_user_text()
    await rig.driver.on_candidate_turn(ANSWER)
    assert rig.driver._stt_busy() is False and rig.driver.turn_has_text is False
    waiting["n"] = 1
    assert rig.driver._stt_busy() is True and rig.driver.turn_has_text is True
    waiting["n"] = 0
    assert rig.driver._stt_busy() is False and rig.driver.turn_has_text is False


async def test_turn_state_ignores_a_failing_undelivered_hook():
    rig = Rig(busy=False)

    def boom() -> int:
        raise RuntimeError("bug")

    rig.driver._undelivered_finals = boom
    assert rig.driver._stt_busy() is False and rig.driver.turn_has_text is False


# ---------- report STT: each committed turn's pieces (ref + live text) go with candidate_spoke ----------

async def test_candidate_spoke_carries_parts():
    rig = Rig()
    await rig.driver.on_candidate_turn("em chào anh", ref="AJ_1-t1")
    await rig.driver.on_candidate_turn("t", [SEG_A], ref="AJ_1-t2")
    await rig.driver.on_candidate_turn("không ref")  # the report STT off: no parts, the event as before
    sent = _spoke_events(rig.client)
    assert sent[0] == {"type": "candidate_spoke", "text": "em chào anh",
                       "parts": [{"ref": "AJ_1-t1", "text": "em chào anh"}]}
    assert sent[1] == {"type": "candidate_spoke", "text": "t", "asr": [SEG_A],
                       "parts": [{"ref": "AJ_1-t2", "text": "t"}]}
    assert sent[2] == {"type": "candidate_spoke", "text": "không ref"}


async def test_merge_buffer_sends_all_pieces_in_order_and_text_is_their_join():
    from app.contracts.events import CandidateSpoke

    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp ABC"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo", ref="j-t1"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn(" bạn nghe ", ref="j-t2")  # held while the reply is being made
    await rig.driver.on_candidate_turn("mình rõ không", [SEG_C], ref="j-t3")
    await first
    sent = _spoke_events(rig.client)
    assert sent[0]["parts"] == [{"ref": "j-t1", "text": "Alo"}]
    merged = sent[1]
    assert merged["merge"] is True and merged["text"] == " bạn nghe  mình rõ không"
    assert merged["parts"] == [{"ref": "j-t2", "text": " bạn nghe "}, {"ref": "j-t3", "text": "mình rõ không"}]
    assert " ".join(p["text"] for p in merged["parts"]) == merged["text"]
    # the server keeps them (its check: the pieces joined are the text)
    parsed = CandidateSpoke.model_validate({**merged, "ts": 1.0})
    assert [p.ref for p in parsed.parts] == ["j-t2", "j-t3"]
    assert rig.driver._merge_buf == [] and rig.driver._merge_refs == []


async def test_a_held_piece_without_a_ref_goes_ref_less_and_none_at_all_sends_no_parts():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]),
                                   {**view("in_qa", [{"say": "Đáp ABC"}]), "retracted": 1},
                                   view("in_qa", [{"say": "Đáp D"}]),
                                   {**view("in_qa", [{"say": "Đáp DEF"}]), "retracted": 1}]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A", ref="j-t1"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B")
    await rig.driver.on_candidate_turn("C", ref="j-t3")
    await first
    assert _spoke_events(rig.client)[1]["parts"] == [{"ref": None, "text": "B"}, {"ref": "j-t3", "text": "C"}]
    first = asyncio.create_task(rig.driver.on_candidate_turn("D"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("E")
    await rig.driver.on_candidate_turn("F")
    await first
    assert "parts" not in _spoke_events(rig.client)[2] and "parts" not in _spoke_events(rig.client)[3]


async def test_dropped_held_fragments_drop_their_refs():
    rig = Rig({"candidate_spoke": [view("in_qa", [{"say": "Đáp A"}]), httpx.ReadTimeout("slow")]})
    rig.client.delay = 0.05
    first = asyncio.create_task(rig.driver.on_candidate_turn("A", ref="j-t1"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("B", ref="j-t2")
    await first
    assert rig.driver._merge_buf == [] and rig.driver._merge_refs == []


# ---------- speech_s: how long the candidate had been speaking when the turn went out ----------


async def test_the_turn_body_carries_the_speech_duration():
    rig, bodies = _real_client_rig()
    rig.clock.t = 2.0
    rig.driver.note_user_speaking()  # the first "speaking" of the turn
    rig.clock.t = 3.0
    rig.driver.note_user_speaking()  # a later pause inside the same answer does not move the start
    rig.clock.t = 9.126
    await rig.driver.on_candidate_turn("lời ứng viên")
    assert bodies[0]["speech_s"] == 7.13 and bodies[0]["text"] == "lời ứng viên"


async def test_no_speaking_event_means_no_speech_s():
    rig, bodies = _real_client_rig()
    rig.clock.t = 9.0
    await rig.driver.on_candidate_turn("lời ứng viên")  # a rejoin / an old wiring: nothing noted
    assert "speech_s" not in bodies[0]


async def test_a_start_after_now_is_not_sent():
    rig, bodies = _real_client_rig()
    rig.clock.t = 10.0
    rig.driver.note_user_speaking()
    rig.clock.t = 4.0  # the clock went backwards: never a negative duration
    await rig.driver.on_candidate_turn("lời ứng viên")
    assert "speech_s" not in bodies[0]


async def test_a_continuation_after_a_cut_sends_its_own_speech_start():
    rig, bodies = _real_client_rig()
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    rig.clock.t = 3.0
    await rig.driver.on_candidate_turn("phần một")  # the turn began at 1.0
    rig.clock.t = 4.0
    rig.driver.note_user_speaking()  # the candidate goes on (the reply was cut): the server keeps the earliest start
    rig.driver._continuation, rig.driver._cut_seen_at, rig.driver._cut_candidate_at = True, 3.5, 3.5
    rig.clock.t = 6.0
    await rig.driver.on_candidate_turn("phần hai")
    assert [(b.get("merge", False), b["speech_s"]) for b in bodies] == [(False, 2.0), (True, 2.0)]


async def test_fragments_held_in_flight_send_the_speech_start_of_the_first_held_one():
    rig, bodies = _real_client_rig(delay=0.05)
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)  # the first send is in flight, its start consumed
    rig.clock.t = 5.0
    rig.driver.note_user_speaking()  # the next fragment starts here ...
    rig.clock.t = 6.0
    await rig.driver.on_candidate_turn("bạn nghe")  # ... and is held for merging
    rig.clock.t = 8.0
    rig.driver.note_user_speaking()  # a later fragment does not move it
    rig.clock.t = 9.0
    await rig.driver.on_candidate_turn("rõ không")
    rig.clock.t = 10.0
    await first
    assert bodies[0]["speech_s"] == 0.0
    assert bodies[1]["merge"] is True and bodies[1]["text"] == "bạn nghe rõ không"
    assert bodies[1]["speech_s"] == 5.0  # 10.0 - 5.0, from the first held fragment


async def test_a_held_fragment_with_no_speaking_event_sends_no_speech_s():
    rig, bodies = _real_client_rig(delay=0.05)
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    await rig.driver.on_candidate_turn("bạn nghe")
    await first
    assert "speech_s" not in bodies[1]


async def _held_merge_then_a_later_turn(rig):
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    rig.clock.t = 5.0
    rig.driver.note_user_speaking()  # the next fragment starts ...
    rig.clock.t = 6.0
    await rig.driver.on_candidate_turn("ban nghe")  # ... and is held, then merged
    rig.clock.t = 10.0
    await first
    # the reply played to the end (nothing cut it); the candidate answers again
    rig.clock.t = 28.0
    rig.driver.note_user_speaking()
    rig.clock.t = 45.0
    await rig.driver.on_candidate_turn("cau tra loi tiep theo")


async def test_the_turn_after_a_held_merge_measures_speech_s_from_its_own_first_speaking():
    rig, bodies = _real_client_rig(delay=0.05)
    await _held_merge_then_a_later_turn(rig)
    assert [b["text"] for b in bodies] == ["Alo", "ban nghe", "cau tra loi tiep theo"]
    assert [b["speech_s"] for b in bodies] == [0.0, 5.0, 17.0]


async def test_an_empty_segment_after_a_held_merge_undoes_only_its_own_start():
    rig, bodies = _real_client_rig(delay=0.05)
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    first = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    rig.clock.t = 5.0
    rig.driver.note_user_speaking()
    await rig.driver.on_candidate_turn("ban nghe")  # held
    await first
    rig.clock.t = 20.0
    rig.driver.note_user_speaking()  # a cough ...
    rig.driver.note_segment_empty()  # ... no transcript: not the start of the answer
    rig.clock.t = 28.0
    rig.driver.note_user_speaking()
    rig.clock.t = 45.0
    await rig.driver.on_candidate_turn("cau tra loi")
    assert bodies[-1]["speech_s"] == 17.0


async def test_a_wait_for_the_send_lock_does_not_shorten_speech_s():
    rig, bodies = _real_client_rig()
    rig.clock.t = 1.0
    rig.driver.note_user_speaking()
    await rig.driver._send_lock.acquire()  # a tick or another event holds the lock
    sending = asyncio.create_task(rig.driver.on_candidate_turn("Alo"))
    await asyncio.sleep(0.01)
    rig.clock.t = 9.0  # the wait: the body is built when the lock is taken
    rig.driver._send_lock.release()
    await sending
    assert bodies[0]["speech_s"] == 8.0
