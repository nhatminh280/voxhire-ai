"""v2 ``cv_plan_ready``: the store attaches the CV analysis (a ``PlanContract``) to a running session; it changes
no state, moves no clock and makes no effect."""

import pytest

from app.contracts import EVENT_ADAPTER, EXTERNAL_EVENTS, STORE_EVENTS, CandidateJoined, CvPlanReady, PrecheckResult
from app.orchestrator.fsm import transition
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_plan, make_spec, v2_apply, v2_ctx


def _in_qa():
    return v2_apply(v2_ctx(make_spec("screening", "ai")), CandidateJoined(ts=V2_T0),
                    PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))


def _send(ctx, at=V2_T0 + 70):
    step = transition(ctx, CvPlanReady(ts=at, plan=make_plan()), RULES)
    assert step.rejected is None, step.rejected
    assert step.effects == []
    return step.ctx


def test_cv_plan_is_attached_in_scheduled_and_in_qa():
    scheduled = v2_ctx()
    assert scheduled.state == S.scheduled and scheduled.plan is None
    after = _send(scheduled, at=V2_T0 - 10)
    assert after.plan == make_plan() and after.state == S.scheduled

    in_part = _in_qa()
    assert in_part.plan is None
    after = _send(in_part)
    assert after.plan == make_plan() and after.state == in_part.state


def test_cv_plan_does_not_replace_an_existing_plan():
    first = make_plan().model_copy(update={"summary": "first"})
    ctx = v2_ctx(plan=first)
    after = _send(ctx, at=V2_T0 - 10)
    assert after.plan == first


@pytest.mark.parametrize("state", [S.completed, S.canceled])
def test_cv_plan_after_the_session_ended_is_ignored(state):
    ctx = v2_ctx(state=state, deadline=None)
    after = _send(ctx, at=V2_T0 + 10)
    assert after.plan is None and after.state == state


def test_cv_plan_on_a_v1_session_is_ignored():
    ctx = at_state(S.planned)
    ctx = ctx.model_copy(update={"plan": None})
    assert ctx.spec is None
    after = _send(ctx, at=10)
    assert after.plan is None and after.state == S.planned


def test_cv_plan_moves_no_clock():
    ctx = _in_qa()
    assert ctx.deadline is not None
    late = ctx.deadline + 1000
    after = _send(ctx, at=late)
    assert after.state == ctx.state and after.deadline == ctx.deadline
    assert after.plan == make_plan()


def test_cv_plan_ready_is_a_store_event():
    assert "cv_plan_ready" in STORE_EVENTS
    assert "cv_plan_ready" not in EXTERNAL_EVENTS
    event = EVENT_ADAPTER.validate_python({"type": "cv_plan_ready", "ts": 1.0, "plan": make_plan().model_dump()})
    assert isinstance(event, CvPlanReady)
