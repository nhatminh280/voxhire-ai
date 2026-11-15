"""SOW-08 (task 3.3): pause instead of ending, resume at the same place, drop resends."""

from app.contracts import (
    AgentFailed,
    CandidateLeft,
    CandidateSpoke,
    EndReason,
    HrChoice,
    HrDecision,
    InterviewState,
    Resume,
    TicketRaised,
)
from app.orchestrator.fsm import transition
from test.orchestrator.factories import RULES, T0, apply, at_state
from test.orchestrator.test_fsm_answer_capture import START, started

S = InterviewState


def test_a_resent_event_is_applied_once():
    ctx, _ = started()
    ev = CandidateSpoke(ts=START + 5, text="một lần", event_id="e-1")
    once = transition(ctx, ev, RULES).ctx
    again = transition(once, ev, RULES)
    assert again.rejected == "duplicate event e-1" and again.ctx == once
    assert once.cursor.fragments == ["một lần"]


def test_a_blocking_ticket_pauses_and_resume_rereads_the_question():
    ctx, _ = started()
    ctx = apply(ctx, CandidateSpoke(ts=START + 5, text="nửa câu"))
    step = transition(ctx, TicketRaised(ts=START + 9, ticket_id="t1", category="audio", blocking=True), RULES)
    assert step.ctx.state == S.paused and [e.kind for e in step.effects] == ["ticket", "paused"]
    back = transition(step.ctx, Resume(ts=START + 200, by="candidate"), RULES)
    assert back.ctx.state == S.in_phase
    assert [e.type for e in back.effects] == ["notify_hr", "play_question"]


def test_a_non_blocking_ticket_only_tells_hr():
    ctx, _ = started()
    step = transition(ctx, TicketRaised(ts=START + 9, ticket_id="t2", category="other"), RULES)
    assert step.ctx.state == S.in_phase and [e.kind for e in step.effects] == ["ticket"]


def test_resume_redoes_the_step_that_failed():
    ctx = apply(at_state(S.created), AgentFailed(ts=5, agent="planning", error="boom"))
    step = transition(ctx, Resume(ts=60), RULES)
    assert step.ctx.state == S.created and [e.type for e in step.effects] == ["notify_hr", "call_planning"]


def test_hr_may_cancel_or_score_a_paused_session():
    paused = apply(at_state(S.in_coding), AgentFailed(ts=T0 + 200, agent="interview", error="x"))
    gone = apply(paused, HrDecision(ts=T0 + 300, choice=HrChoice.cancel, actor="hr"))
    assert gone.state == S.canceled and gone.end_reason == EndReason.hr_canceled
    scored = apply(paused, HrDecision(ts=T0 + 300, choice=HrChoice.score_partial, actor="hr"))
    assert scored.state == S.evaluating and scored.complete is False


def test_pausing_while_disconnected_keeps_the_saved_item_clock():
    away = apply(at_state(S.in_coding), CandidateLeft(ts=T0 + 200))
    paused = apply(away, AgentFailed(ts=T0 + 210, agent="proctor", error="x"))
    assert paused.saved_deadline == away.saved_deadline  # not overwritten by the pause
    back = apply(paused, Resume(ts=T0 + 260))
    assert back.state == S.disconnected and back.saved_deadline == away.saved_deadline


def test_nothing_can_be_said_while_paused():
    ctx, _ = started()
    paused = apply(ctx, AgentFailed(ts=START + 5, agent="interview", error="x"))
    assert transition(paused, CandidateSpoke(ts=START + 6, text="?"), RULES).rejected
