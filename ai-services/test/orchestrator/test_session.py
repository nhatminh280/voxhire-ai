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
from app.orchestrator.store.graph import Session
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
    assert s.ctx.state == S.failed and s.ctx.end_reason == EndReason.agent_failed
    assert Broken.calls == 3  # 1 try + 2 retries


def test_bad_agent_output_fails_the_session():
    class Short(MockAssignment):
        def assign(self, *args, **kw):
            a = super().assign(*args, **kw)
            a.problems = a.problems[:1]
            return a

    ports = mock_ports()
    ports.assignment = Short()
    assert Session.create("s-4", make_request(), Variant.V3, ports).ctx.state == S.failed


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


# --- M6: the Runner runs the closing part's agent turns ----------------------------------------

def _to_closing(s):
    """Quiz, then Q&A answered to the end; skip_coding opens the candidate's questions part."""
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 60, passed=True, consent=True))
    for i in range(8):
        s.send(QuizAnswered(ts=T0 + 70 + i, index=i, choice="A"))
    s.send(PartSubmitted(ts=T0 + 120))
    t = T0 + 130
    while s.ctx.state == S.in_qa:
        s.send(CandidateSpoke(ts=t, text=ANSWER))
        s.send(Tick(ts=t + 5))  # R5: the last answer is heard out on a tick
        t += 20
    return t - 15  # ts of the tick that opened the closing part


def _closing_session(interview_id="s-c"):
    from app.contracts import HrOverrides

    request = make_request(overrides=HrOverrides(skip_coding=True, closing_minutes=5))
    s = Session.create(interview_id, request, Variant.V3, mock_ports())
    return s, _to_closing(s)


def test_entering_the_closing_part_runs_the_invitation_turn():
    from app.agents.interview_core.lines import CLOSING_INVITE
    from app.contracts import SessionPhase
    from app.orchestrator.config import TimingRules

    s, opened = _closing_session()
    ctx = s.ctx
    assert ctx.state == S.in_closing
    last = ctx.transcript.turns[-1]
    assert (last.role, last.phase, last.content) == ("agent", SessionPhase.closing, CLOSING_INVITE)
    assert [q.trigger for q in ctx.question_log if q.phase == SessionPhase.closing] == ["closing_start"]
    assert ctx.silence_due == opened + TimingRules().qa_silence_s


def test_a_candidate_question_in_the_closing_part_gets_one_answer():
    from app.agents.interview_core.lines import CLOSING_DEFER
    from app.contracts import SessionPhase

    s, opened = _closing_session()
    s.send(CandidateSpoke(ts=opened + 10, text="Team mình làm việc remote không ạ?"))
    ctx = s.ctx
    closing = [q.trigger for q in ctx.question_log if q.phase == SessionPhase.closing]
    assert closing == ["closing_start", "closing_answer"]
    assert ctx.state == S.in_closing and ctx.transcript.turns[-1].content == CLOSING_DEFER
    s.send(CandidateSpoke(ts=opened + 30, text="Dạ em không có câu hỏi nào nữa ạ"))
    assert s.ctx.state not in (S.in_closing, S.in_qa)  # the part ended: evaluation follows


def test_a_closing_request_after_the_part_ended_is_dropped():
    from app.contracts import RequestAgentTurn
    from app.orchestrator.config import TimingRules
    from app.orchestrator.store.runner import Runner

    calls = []

    class Spy:
        def next_turn(self, ctx, trigger):
            calls.append(trigger)
            raise AssertionError("a stale request reached the interview port")

    ports = mock_ports()
    ports.interview = Spy()
    runner = Runner(ports, TimingRules())
    s, opened = _closing_session()
    ended = s.ctx.model_copy(update={"state": S.evaluating})
    for ctx, trigger in ((ended, "closing_start"), (ended, "closing_answer"),
                         (s.ctx.model_copy(update={"state": S.in_qa}), "closing_start"),
                         (s.ctx, "qa_start")):  # nor a Q&A request inside the closing part
        assert runner.execute(ctx, RequestAgentTurn(trigger=trigger), opened) == []
    assert calls == []


def test_mic_off_line_in_the_closing_part_through_the_runner():
    # M1 end to end: one MIC_OFF line, then silence ends the part counted from that line
    from app.contracts import CandidateMic
    from app.orchestrator.actions import actions_from_trace
    from app.orchestrator.config import TimingRules
    from app.orchestrator.fsm import MIC_OFF

    r = TimingRules()
    s, opened = _closing_session()
    s.send(CandidateMic(ts=opened + 2, muted=True))
    line_at = opened + 2 + r.mic_muted_s
    said = [a.get("say") for a in actions_from_trace(s.send(Tick(ts=line_at)))]
    assert said == [MIC_OFF] and s.ctx.state == S.in_closing
    assert actions_from_trace(s.send(Tick(ts=line_at + 3))) == []  # not repeated
    s.send(Tick(ts=opened + r.qa_silence_s))
    assert s.ctx.state == S.in_closing  # the window was restarted by the line
    s.send(Tick(ts=line_at + r.qa_silence_s))
    assert s.ctx.state not in (S.in_closing, S.in_qa)


def test_a_closing_question_in_two_fragments_gets_one_answer():
    # M8.1: the second fragment (merge=True) folds into the first; its unplayed answer is retracted
    from app.agents.interview_core.lines import CLOSING_DEFER
    from app.contracts import SessionPhase

    s, opened = _closing_session()
    s.send(CandidateSpoke(ts=opened + 10, text="Dạ em muốn hỏi là"))
    trace = s.send(CandidateSpoke(ts=opened + 11, text="team mình có làm remote không ạ?", merge=True))
    effects = [fx for step in trace for fx in step["effects"]]
    assert [fx["lines"] for fx in effects if fx["type"] == "reply_retracted"] == [1]
    ctx = s.ctx
    assert [q.trigger for q in ctx.question_log if q.phase == SessionPhase.closing] == \
        ["closing_start", "closing_answer"]
    closing = [t for t in ctx.transcript.turns if t.phase == SessionPhase.closing]
    assert [(t.role, t.content) for t in closing[1:]] == [
        ("candidate", "Dạ em muốn hỏi là team mình có làm remote không ạ?"), ("agent", CLOSING_DEFER)]


def test_a_merged_closing_fragment_that_says_no_more_questions_ends_the_part():
    from app.contracts import SessionPhase

    s, opened = _closing_session()
    s.send(CandidateSpoke(ts=opened + 10, text="Dạ"))
    s.send(CandidateSpoke(ts=opened + 11, text="em không có câu hỏi nào nữa ạ", merge=True))
    assert s.ctx.state not in (S.in_closing, S.in_qa)
    assert [q.trigger for q in s.ctx.question_log if q.phase == SessionPhase.closing] == ["closing_start"]
