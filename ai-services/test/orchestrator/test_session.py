"""The whole loop: LangGraph + runner + mock ports, resume after a crash, failures."""

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.assignment import MockAssignment
from app.contracts import (
    AgentTurn,
    CandidateJoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    EndReason,
    InterviewState as S,
    PartSubmitted,
    PrecheckResult,
    QuizAnswered,
    SessionValidity,
    Tick,
    Variant,
)
from app.orchestrator.graph import Session
from app.orchestrator.ports import ListNotifier
from test.orchestrator.factories import T0, make_request

ANSWER = "Em sẽ xem kế hoạch thực thi của truy vấn rồi thêm chỉ mục phù hợp"


def _to_coding(s):
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))
    for i in range(8):
        s.send(QuizAnswered(ts=T0 + 70 + i, index=i, choice="A"))
    s.send(PartSubmitted(ts=T0 + 120))
    t = T0 + 130
    while s.ctx.state == S.in_qa:
        s.send(CandidateSpoke(ts=t, text=ANSWER))
        t += 20
    return t


def _finish_coding(s, t):
    while s.ctx.state == S.in_coding:
        s.send(CodeSnapshot(ts=t, code="def solution():\n    return 1\n"))
        s.send(CodeRun(ts=t + 5, passed=3, total=3))
        s.send(PartSubmitted(ts=t + 10))
        s.send(CandidateSpoke(ts=t + 20, text="O(n), em nghĩ khó tối ưu hơn nữa"))
        t += 30
    return t


def test_happy_path_completes_with_a_valid_report():
    s = Session.create("s-1", make_request(), Variant.V3, mock_ports())
    assert s.ctx.state == S.scheduled
    _finish_coding(s, _to_coding(s))
    ctx = s.ctx
    assert ctx.state == S.completed and ctx.report.validity == SessionValidity.valid
    assert len(ctx.problem_results) == 2 and ctx.quiz_result.correct == 8
    assert {q.phase.value for q in ctx.question_log} == {"qa", "coding"}


def test_resume_with_a_new_graph_and_the_same_checkpointer():
    saver = MemorySaver()
    s1 = Session.create("s-2", make_request(), Variant.V3, mock_ports(), checkpointer=saver)
    t = _to_coding(s1)
    assert s1.ctx.state == S.in_coding
    s2 = Session.attach("s-2", mock_ports(), checkpointer=saver)  # e.g. after the process crashed
    assert s2.ctx == s1.ctx
    _finish_coding(s2, t)
    assert s2.ctx.state == S.completed


def test_a_failing_agent_is_retried_then_the_session_fails():
    class Broken:
        calls = 0

        def plan(self, request):
            Broken.calls += 1
            raise RuntimeError("LLM timeout")

    ports = mock_ports()
    ports.planning = Broken()
    s = Session.create("s-3", make_request(), Variant.V3, ports)
    assert s.ctx.state == S.paused and s.ctx.paused_resume_to == S.created  # SOW-08
    assert Broken.calls == 3  # 1 try + 2 retries


def test_bad_agent_output_fails_the_session():
    class Short(MockAssignment):
        def assign(self, *args, **kw):
            a = super().assign(*args, **kw)
            a.problems = a.problems[:1]
            return a

    ports = mock_ports()
    ports.assignment = Short()
    assert Session.create("s-4", make_request(), Variant.V3, ports).ctx.state == S.paused


def test_stale_agent_requests_are_skipped_on_a_long_fast_forward():
    s = Session.create("s-5", make_request(), Variant.V3, mock_ports())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))
    s.send(Tick(ts=T0 + 1141))  # crosses the quiz and Q&A deadlines in one step
    assert s.ctx.state == S.in_coding
    assert [q.trigger for q in s.ctx.question_log] == ["problem_start"]


def test_internal_events_cannot_be_sent_from_outside():
    s = Session.create("s-6", make_request(), Variant.V3, mock_ports())
    with pytest.raises(ValueError):
        s.send(AgentTurn(ts=T0, trigger="qa_start", text="x"))


def test_the_notifier_receives_hr_messages():
    notifier = ListNotifier()
    Session.create("s-7", make_request(), Variant.V3, mock_ports(notifier))
    assert [e.kind for _, e in notifier.items if e.type == "notify_hr"] == ["scheduled"]


def test_an_event_after_a_crashed_step_is_not_lost():
    class FlakyNotifier(ListNotifier):
        broken = True

        def emit(self, interview_id, effect):
            if self.broken and effect.type == "part_intro":
                raise RuntimeError("push service down")
            super().emit(interview_id, effect)

    saver, notifier = MemorySaver(), FlakyNotifier()
    s = Session.create("s-8", make_request(), Variant.V3, mock_ports(notifier), checkpointer=saver)
    s.send(CandidateJoined(ts=T0))
    with pytest.raises(RuntimeError):
        s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))  # crashes while announcing the quiz
    notifier.broken = False
    s2 = Session.attach("s-8", mock_ports(notifier), checkpointer=saver)
    trace = s2.send(QuizAnswered(ts=T0 + 70, index=0, choice="A"))
    assert s2.ctx.state == S.in_quiz and s2.ctx.quiz_draft == {0: "A"}  # the half-done step ran first
    assert [t["event"]["type"] for t in trace] == ["precheck_result", "quiz_answered"]  # both visible in the trace


def test_create_and_attach_check_the_session_id():
    saver = MemorySaver()
    Session.create("s-9", make_request(), Variant.V3, mock_ports(), checkpointer=saver)
    with pytest.raises(ValueError):
        Session.create("s-9", make_request(), Variant.V3, mock_ports(), checkpointer=saver)
    with pytest.raises(ValueError):
        Session.attach("no-such-id", mock_ports(), checkpointer=saver)
