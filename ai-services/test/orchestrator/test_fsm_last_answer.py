"""R5: the answer to the last main question ends Q&A only when the candidate has finished speaking.

The first fragment no longer opens the coding part: it sets ``qa_end_due`` and the part opens on the
first tick at or after that mark. Every further fragment (merged or not) pushes the mark back, capped
by ``qa_answer_grace_s`` from the first fragment. Pure FSM tests, no model.
"""

from app.contracts import (
    AgentTurn,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    InterviewState as S,
    Tick,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import transition
from app.orchestrator.store.sessions import next_due
from test.orchestrator.factories import RULES, T0, apply, at_state

QUIET = RULES.qa_last_answer_quiet_s
ANSWER = "Em sẽ xem kế hoạch thực thi rồi thêm chỉ mục"


def _types(step):
    return [e.type for e in step.effects]


def _last_asked():
    """Q&A with the "câu cuối nhé" main question asked (its answer ends Q&A, #9)."""
    ctx = at_state(S.in_qa)
    ctx.qa_last_asked = True
    ctx.silence_due = T0 + 150
    return ctx


def test_quiet_window_is_two_seconds():
    assert TimingRules().qa_last_answer_quiet_s == 2.0


def test_last_answer_waits_for_quiet_tick():
    t = T0 + 160
    step = transition(_last_asked(), CandidateSpoke(ts=t, text=ANSWER), RULES)
    assert step.rejected is None and step.effects == [] and step.ctx.state == S.in_qa
    assert step.ctx.qa_end_due == t + QUIET
    ctx = apply(step.ctx, Tick(ts=t + 1.9))
    assert ctx.state == S.in_qa
    step = transition(ctx, Tick(ts=t + 2.0), RULES)
    assert step.ctx.state == S.in_coding and step.ctx.problem_started_at == t + 2.0
    assert _types(step) == ["part_intro", "request_agent_turn"]
    assert step.ctx.qa_end_due is None  # the wait is over


def test_waiting_has_no_silence_clock_and_no_nudge():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text=ANSWER))
    assert ctx.silence_due is None
    assert transition(ctx, Tick(ts=t + 1.0), RULES).effects == []


def test_second_fragment_extends_wait():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text="Em sẽ xem kế hoạch thực thi"),
                CandidateSpoke(ts=t + 1.5, text="rồi thêm chỉ mục cho cột đó"))
    assert ctx.qa_end_due == t + 1.5 + QUIET
    ctx = apply(ctx, Tick(ts=t + 2.0))
    assert ctx.state == S.in_qa  # the old mark has passed, the new one has not
    step = transition(ctx, Tick(ts=t + 3.5), RULES)
    assert step.ctx.state == S.in_coding
    said = [x.content for x in step.ctx.transcript.turns if x.role == "candidate"]
    assert said == ["Em sẽ xem kế hoạch thực thi", "rồi thêm chỉ mục cho cột đó"]


def test_merged_fragment_extends_wait_too():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text="Em sẽ xem kế hoạch"))
    step = transition(ctx, CandidateSpoke(ts=t + 1.5, text="thực thi", merge=True), RULES)
    assert step.rejected is None and step.effects == []
    assert step.ctx.qa_end_due == t + 1.5 + QUIET
    assert [x.content for x in step.ctx.transcript.turns if x.role == "candidate"] == [
        "Em sẽ xem kế hoạch thực thi"]
    assert transition(step.ctx, Tick(ts=t + 3.5), RULES).ctx.state == S.in_coding


def test_filler_fragment_during_wait_is_part_of_the_answer():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text=ANSWER))
    step = transition(ctx, CandidateSpoke(ts=t + 1.0, text="ừm"), RULES)
    assert step.effects == [] and step.ctx.qa_end_due == t + 1.0 + QUIET  # no qa_answer turn is requested


def test_wait_capped_by_grace():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text=ANSWER))
    cap = t + RULES.qa_answer_grace_s
    ts = t
    while ts < cap - 1:  # a candidate who never stops: a fragment every 1.5 s
        ts += 1.5
        ctx = apply(ctx, CandidateSpoke(ts=ts, text="và nữa", merge=True))
        assert ctx.qa_end_due <= cap
    assert ctx.qa_end_due == cap
    assert apply(ctx, Tick(ts=cap - 0.1)).state == S.in_qa
    assert apply(ctx, Tick(ts=cap)).state == S.in_coding


def test_time_up_answer_also_waits():
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 700, trigger="qa_answer", text="Câu cuối nhé: ...?"),
                Tick(ts=T0 + 720))
    assert ctx.state == S.in_qa and ctx.qa_time_up and ctx.deadline == T0 + 720 + RULES.qa_answer_grace_s
    t = T0 + 750
    step = transition(ctx, CandidateSpoke(ts=t, text=ANSWER), RULES)
    assert step.effects == [] and step.ctx.state == S.in_qa and step.ctx.qa_end_due == t + QUIET
    assert apply(step.ctx, Tick(ts=t + 1.9)).state == S.in_qa
    assert apply(step.ctx, Tick(ts=t + 2.0)).state == S.in_coding


def test_time_up_wait_is_capped_by_the_existing_grace_deadline():
    ctx = apply(at_state(S.in_qa), AgentTurn(ts=T0 + 700, trigger="qa_answer", text="Câu cuối nhé: ...?"),
                Tick(ts=T0 + 720))
    t = T0 + 839  # one second before the grace deadline
    ctx = apply(ctx, CandidateSpoke(ts=t, text=ANSWER))
    assert ctx.qa_end_due == T0 + 840  # not t + 2
    assert apply(ctx, Tick(ts=T0 + 840)).state == S.in_coding


def test_deadline_during_wait_keeps_waiting_for_the_candidate():
    ctx = apply(_last_asked(), CandidateSpoke(ts=T0 + 719, text=ANSWER))
    ctx = apply(ctx, Tick(ts=T0 + 720))  # the Q&A clock runs out mid-answer
    assert ctx.state == S.in_qa and ctx.qa_time_up
    assert apply(ctx, Tick(ts=T0 + 721)).state == S.in_coding  # the mark, not the Q&A deadline


def test_filler_on_last_question_does_not_start_wait():
    step = transition(_last_asked(), CandidateSpoke(ts=T0 + 160, text="ừm"), RULES)
    assert step.ctx.qa_end_due is None and step.ctx.state == S.in_qa
    assert [e.trigger for e in step.effects] == ["qa_answer"]


def test_ordinary_answer_is_not_a_wait():
    step = transition(at_state(S.in_qa), CandidateSpoke(ts=T0 + 160, text=ANSWER), RULES)
    assert step.ctx.qa_end_due is None and [e.trigger for e in step.effects] == ["qa_answer"]


def test_next_due_includes_qa_end_due():
    ctx = apply(_last_asked(), CandidateSpoke(ts=T0 + 160, text=ANSWER))
    assert ctx.silence_due is None and ctx.deadline > T0 + 162
    assert next_due(ctx.model_copy(update={"warned": True}), RULES) == T0 + 162.0


def test_leave_and_rejoin_during_wait_keeps_answer_and_reaches_coding():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text=ANSWER), CandidateLeft(ts=t + 1.0))
    assert ctx.state == S.disconnected and ctx.qa_end_due == t + QUIET
    step = transition(ctx, CandidateRejoined(ts=t + 30), RULES)  # the mark passed while away
    assert step.rejected is None and step.ctx.state == S.in_qa
    assert "request_agent_turn" not in _types(step)  # the last question is not asked again
    assert step.ctx.silence_due is None
    nxt = transition(step.ctx, Tick(ts=t + 31), RULES)
    assert nxt.ctx.state == S.in_coding
    assert [x.content for x in nxt.ctx.transcript.turns if x.role == "candidate"] == [ANSWER]


def test_rejoin_before_the_mark_keeps_waiting():
    t = T0 + 160
    ctx = apply(_last_asked(), CandidateSpoke(ts=t, text=ANSWER), CandidateLeft(ts=t + 0.5))
    step = transition(ctx, CandidateRejoined(ts=t + 1.0), RULES)
    assert step.ctx.state == S.in_qa and "request_agent_turn" not in _types(step)
    assert apply(step.ctx, Tick(ts=t + 1.5)).state == S.in_qa
    assert apply(step.ctx, Tick(ts=t + 2.0)).state == S.in_coding
