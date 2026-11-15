"""Lifecycle before the session: plan → assignment → link → join → device check."""

import pytest

from app.contracts import (
    AgentFailed,
    AssignmentReady,
    CandidateLeft,
    CandidateJoined,
    EndReason,
    HrChoice,
    HrDecision,
    InterviewState as S,
    LinkReady,
    PartSubmitted,
    PlanReady,
    PrecheckResult,
    Start,
    Tick,
    Variant,
)
from app.orchestrator.fsm import new_context, transition
from test.orchestrator.factories import RULES, T0, apply, at_state, make_assignment, make_plan, make_request


def _types(step):
    return [e.type for e in step.effects]


def test_start_asks_planning():
    step = transition(new_context("t-1", make_request(), Variant.V3), Start(ts=0), RULES)
    assert step.rejected is None and step.ctx.state == S.created
    assert _types(step) == ["call_planning"]


def test_plan_assignment_link_reach_scheduled():
    ctx = new_context("t-1", make_request(), Variant.V3)
    s1 = transition(ctx, PlanReady(ts=1, plan=make_plan()), RULES)
    assert s1.ctx.state == S.planned and _types(s1) == ["call_assignment"]
    s2 = transition(s1.ctx, AssignmentReady(ts=2, assignment=make_assignment(ctx.directive)), RULES)
    assert s2.ctx.state == S.assigned and _types(s2) == ["create_link"]
    s3 = transition(s2.ctx, LinkReady(ts=3, link="mock://t-1"), RULES)
    assert s3.ctx.state == S.scheduled and s3.ctx.deadline == T0 + 300
    assert _types(s3) == ["notify_hr"]


def test_assignment_must_match_directive():
    ctx = apply(new_context("t-1", make_request(), Variant.V3), PlanReady(ts=1, plan=make_plan()))
    bad = make_assignment(ctx.directive)
    bad.problems = bad.problems[:1]
    step = transition(ctx, AssignmentReady(ts=2, assignment=bad), RULES)
    assert step.rejected and step.ctx.state == S.planned


@pytest.mark.parametrize("join_at, late", [(T0 - 300, None), (T0, None), (T0 + 180, 180.0)])
def test_late_flag_only_after_the_scheduled_time(join_at, late):
    ctx = apply(at_state(S.scheduled), CandidateJoined(ts=join_at))
    assert ctx.state == S.precheck and ctx.late_join_s == late


def test_join_earlier_than_10_minutes_is_refused():
    step = transition(at_state(S.scheduled), CandidateJoined(ts=T0 - 601), RULES)
    assert step.rejected and step.ctx.state == S.scheduled


def test_no_show_tells_hr_and_keeps_the_link_open():
    """SOW-08: 5' late is a notice to HR, not a cancellation."""
    ctx = at_state(S.scheduled)
    step = transition(ctx, Tick(ts=T0 + 300), RULES)
    assert step.ctx.state == S.scheduled and step.ctx.deadline is None
    assert [e.kind for e in step.effects] == ["no_show"]


def test_a_late_candidate_can_still_join():
    ctx = apply(at_state(S.scheduled), Tick(ts=T0 + 300), CandidateJoined(ts=T0 + 1800))
    assert ctx.state == S.precheck


def test_a_failed_device_check_may_be_retried_and_hr_is_told_once():
    ctx = apply(at_state(S.scheduled), CandidateJoined(ts=T0 + 120),
                PrecheckResult(ts=T0 + 200, passed=False, detail="2 màn hình"))
    step = transition(ctx, Tick(ts=T0 + 120 + 900), RULES)
    assert step.ctx.state == S.precheck and [e.kind for e in step.effects] == ["precheck_slow"]
    retried = apply(step.ctx, PrecheckResult(ts=T0 + 2000, passed=True, consent=True))
    assert retried.state == S.in_quiz


def test_no_recording_consent_no_session():
    ctx = apply(at_state(S.precheck), PrecheckResult(ts=T0 + 60, passed=True, consent=False))
    assert ctx.state == S.precheck and ctx.consent_at is None


def test_passing_the_check_starts_the_quiz_clock():
    step = transition(at_state(S.precheck), PrecheckResult(ts=T0 + 60, passed=True, consent=True), RULES)
    assert step.ctx.state == S.in_quiz and step.ctx.deadline == T0 + 60 + 8 * 60
    assert step.ctx.consent_at == T0 + 60
    assert _types(step) == ["part_intro"] and step.effects[0].items == 8


def test_reschedule_after_no_show_reuses_material():
    gone = apply(at_state(S.scheduled), Tick(ts=T0 + 300))
    ctx = apply(gone, HrDecision(ts=T0 + 400, choice=HrChoice.reschedule, actor="hr", new_scheduled_at=T0 + 7200))
    assert ctx.state == S.scheduled and ctx.request.scheduled_at == T0 + 7200
    assert ctx.assignment == gone.assignment and ctx.end_reason is None
    assert ctx.deadline == T0 + 7200 + 300


def test_reschedule_needs_future_time():
    late = apply(at_state(S.scheduled), Tick(ts=T0 + 300))
    step = transition(late, HrDecision(ts=T0 + 400, choice=HrChoice.reschedule, actor="hr", new_scheduled_at=T0 + 100), RULES)
    assert step.rejected and step.ctx.state == S.scheduled


def test_hr_can_cancel_before_session_not_during():
    ctx = apply(at_state(S.scheduled), HrDecision(ts=10, choice=HrChoice.cancel, actor="hr"))
    assert ctx.state == S.canceled and ctx.end_reason == EndReason.hr_canceled
    step = transition(at_state(S.in_quiz), HrDecision(ts=T0 + 100, choice=HrChoice.cancel, actor="hr"), RULES)
    assert step.rejected and step.ctx.state == S.in_quiz  # #24


@pytest.mark.parametrize("state", [S.created, S.scheduled, S.precheck, S.in_quiz])
def test_agent_failure_pauses_at_the_same_place(state):
    """SOW-08: a failing agent pauses the session; nothing ends it."""
    ctx = apply(at_state(state), AgentFailed(ts=T0 + 200, agent="planning", error="boom"))
    assert ctx.state == S.paused and ctx.paused_resume_to == state and ctx.end_reason is None


def test_failure_after_the_end_is_refused():
    gone = apply(at_state(S.scheduled), HrDecision(ts=T0 + 10, choice=HrChoice.cancel, actor="hr"))
    assert transition(gone, AgentFailed(ts=T0 + 400, agent="x", error="y"), RULES).rejected


def test_illegal_event_keeps_context():
    ctx = at_state(S.scheduled)
    step = transition(ctx, PartSubmitted(ts=10), RULES)
    assert step.rejected and step.ctx == ctx and step.effects == []


def test_messages_read_the_minutes_from_config():
    rules = RULES.model_copy(update={"late_window_s": 600})  # HR text must follow config, not a typed "5"
    step = transition(at_state(S.scheduled), Tick(ts=T0 + 601), rules)
    assert step.ctx.state == S.scheduled and "10 phút" in step.effects[-1].message


def test_rejection_lists_allowed_states_in_a_fixed_order():
    step = transition(at_state(S.scheduled), CandidateLeft(ts=T0), RULES)  # _left expands a frozenset
    assert step.rejected and "allowed in: precheck, in_quiz, in_qa, in_coding, in_closing, in_phase)" in step.rejected
