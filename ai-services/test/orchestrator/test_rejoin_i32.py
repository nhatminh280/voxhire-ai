"""I32: on rejoin the agent greets, then re-asks the question left hanging."""

from langgraph.checkpoint.memory import MemorySaver

from app.contracts import (
    AgentReply,
    CandidateLeft,
    CandidateRejoined,
    CandidateJoined,
    GuardResult,
    InterviewState as S,
    PartSubmitted,
    PrecheckResult,
    QuestionDraft,
    QuestionSource,
    SeniorityLevel,
    Tick,
    Variant,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.interview import MockInterview
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import REJOIN, TIME_UP
from app.orchestrator.graph import Session
from test.orchestrator.factories import T0, make_request

NUDGE = "Bạn còn đó không?"


class NudgingInterview(MockInterview):
    """The mock agent, plus a logged nudge line on Q&A silence (the mock stays quiet)."""

    def next_turn(self, ctx, trigger):
        if trigger == "qa_silence":
            return AgentReply(text=NUDGE, log=QuestionDraft(
                source=QuestionSource.fixed, guard=GuardResult.not_applicable,
                final_source="fixed", move="nudge"))
        return super().next_turn(ctx, trigger)


def says(trace):
    return [e["text"] for step in trace for e in step["effects"] if e["type"] == "say"]


def _agent_turns(trace, trigger):
    return [s["event"] for s in trace if s["event"]["type"] == "agent_turn" and s["event"]["trigger"] == trigger]


def _session(interview=None):
    ports = mock_ports()
    if interview is not None:
        ports.interview = interview
    s = Session.create("i32", make_request(SeniorityLevel.junior), Variant.V3, ports,
                       TimingRules(), MemorySaver())
    s.send(CandidateJoined(ts=T0))
    s.send(PrecheckResult(ts=T0 + 1, passed=True, consent=True))
    return s


def _to_qa(interview=None):
    s = _session(interview)
    trace = s.send(PartSubmitted(ts=T0 + 2))
    return s, _agent_turns(trace, "qa_start")[0]["text"]


def _to_coding():
    s, q0 = _to_qa()
    s.send(Tick(ts=s.ctx.deadline + 121))  # Q&A deadline + grace: coding opens at +120
    assert s.ctx.state == S.in_coding
    return s, q0


def test_rejoin_in_qa_repeats_last_question_and_restarts_silence():
    s, q0 = _to_qa()
    s.send(CandidateLeft(ts=T0 + 10))
    trace = s.send(CandidateRejoined(ts=T0 + 60))
    assert says(trace) == [REJOIN, q0]
    assert s.ctx.silence_due == T0 + 60 + TimingRules().qa_silence_s


def test_rejoin_with_new_speech_does_not_repeat():
    s, q0 = _to_coding()
    d = s.ctx.deadline
    s.send(CandidateLeft(ts=d - 60))
    trace = s.send(CandidateRejoined(ts=d + 60))
    assert says(trace) == [REJOIN, TIME_UP]
    assert _agent_turns(trace, "problem_submitted")
    assert q0 not in says(trace)


def test_rejoin_in_coding_after_review_question_keeps_silence_off():
    s, _ = _to_coding()
    sub = s.ctx.deadline - 600
    trace = s.send(PartSubmitted(ts=sub))
    review = _agent_turns(trace, "problem_submitted")[0]["text"]
    s.send(CandidateLeft(ts=sub + 10))
    trace = s.send(CandidateRejoined(ts=sub + 50))
    assert says(trace) == [REJOIN, review]
    assert s.ctx.silence_due is None


def test_rejoin_after_qa_opened_while_leaving_asks_first_question():
    s = _session()
    qd = s.ctx.deadline
    s.send(CandidateLeft(ts=qd + 1))  # the quiz ends and Q&A opens in this same step
    trace = s.send(CandidateRejoined(ts=qd + 30))
    assert s.ctx.state == S.in_qa
    assert says(trace) == [REJOIN]
    assert _agent_turns(trace, "qa_start")[0]["text"]


def test_rejoin_after_coding_opened_while_leaving_reads_problem():
    s, q0 = _to_qa()
    at = s.ctx.deadline + 121 + 1
    s.send(CandidateLeft(ts=at))  # grace ends, coding opens, the candidate is gone
    trace = s.send(CandidateRejoined(ts=at + 30))
    assert s.ctx.state == S.in_coding
    assert _agent_turns(trace, "problem_start")[0]["text"]
    assert q0 not in says(trace)


def test_rejoin_skips_nudge_as_last_line():
    s, q0 = _to_qa(NudgingInterview())
    s.send(Tick(ts=T0 + 2 + TimingRules().qa_silence_s + 1))
    assert s.ctx.transcript.turns[-1].content == NUDGE
    s.send(CandidateLeft(ts=T0 + 30))
    trace = s.send(CandidateRejoined(ts=T0 + 60))
    assert says(trace) == [REJOIN, q0]


def test_rejoin_during_qa_grace_keeps_silence_due():
    s, q0 = _to_qa()
    qd = s.ctx.deadline
    s.send(Tick(ts=qd + 1))  # the candidate is mid-answer: grace period
    assert s.ctx.qa_time_up
    s.send(CandidateLeft(ts=qd + 10))
    trace = s.send(CandidateRejoined(ts=qd + 50))
    assert s.ctx.state == S.in_qa and s.ctx.qa_time_up
    assert says(trace) == [REJOIN, q0]
    assert s.ctx.silence_due is None


def test_rejoin_too_late_has_no_rejoin_line():
    s, _ = _to_qa()
    s.send(CandidateLeft(ts=T0 + 10))
    trace = s.send(CandidateRejoined(ts=T0 + 400))
    assert s.ctx.state == S.awaiting_hr
    assert REJOIN not in says(trace)


def test_silence_nudge_fires_after_rejoin():
    s, _ = _to_qa(NudgingInterview())
    s.send(CandidateLeft(ts=T0 + 10))
    s.send(CandidateRejoined(ts=T0 + 60))
    trace = s.send(Tick(ts=T0 + 60 + TimingRules().qa_silence_s + 1))
    assert _agent_turns(trace, "qa_silence")
