"""v2: awaiting_hr has no deadline and never auto-scores; the candidate may join 10' early (spec 3.2, 3.5, 3.6)."""

import pytest

from app.contracts import (
    CandidateJoined,
    CandidateLeft,
    HrChoice,
    HrDecision,
    PartSubmitted,
    PrecheckResult,
    Tick,
    WorkerLost,
)
from app.orchestrator.fsm import transition
from app.orchestrator.fsm.common import _to_awaiting_hr_v2
from test.orchestrator.factories import RULES, S, T0, V2_T0, at_state, make_spec, v2_apply, v2_ctx
from test.orchestrator.test_fsm_v2_flow import _run, _types

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
HOUR = 3600


def _notices(effects, kind):
    return [e for e in effects if e.type == "notify_hr" and e.kind == kind]


def test_v2_no_show_goes_to_awaiting_hr_without_deadline():
    c, effects = _run(v2_ctx(), Tick(ts=V2_T0 + 300))
    assert c.state == S.awaiting_hr and c.hr_reason == "no_show" and c.deadline is None
    assert c.awaiting_hr_since == V2_T0 + 300 and c.end_reason is None
    assert len(_notices(effects, "needs_decision")) == 1 and not _notices(effects, "canceled")


def test_v2_precheck_timeout_goes_to_awaiting_hr():
    c, effects = _run(v2_ctx(), JOIN, Tick(ts=V2_T0 + 900))
    assert c.state == S.awaiting_hr and c.hr_reason == "precheck_failed" and c.deadline is None
    assert c.awaiting_hr_since == V2_T0 + 900 and c.end_reason is None
    assert len(_notices(effects, "needs_decision")) == 1 and not _notices(effects, "canceled")


def test_v2_rejoin_window_expiry_keeps_resume_to():
    c, _ = _run(v2_ctx(), JOIN, PRECHECK)
    assert c.state == S.in_qa
    part_deadline = c.deadline
    c, _ = _run(c, CandidateLeft(ts=V2_T0 + 100))
    assert c.state == S.disconnected and c.saved_deadline == part_deadline
    c, effects = _run(c, Tick(ts=V2_T0 + 100 + 300))
    assert c.state == S.awaiting_hr and c.hr_reason == "candidate_left"
    assert c.resume_to == S.in_qa and c.saved_deadline == part_deadline
    assert c.deadline is None and c.awaiting_hr_since == V2_T0 + 400
    assert len(_notices(effects, "needs_decision")) == 1


def test_v2_awaiting_hr_never_auto_scores():
    c, _ = _run(v2_ctx(), Tick(ts=V2_T0 + 300))
    c, effects = _run(c, Tick(ts=V2_T0 + 300 + 100 * HOUR))
    assert c.state == S.awaiting_hr and c.deadline is None and c.hr_auto_decided is False
    assert "run_evaluation" not in _types(effects) and not _notices(effects, "auto_decided")


def test_v2_score_partial_goes_evaluating_without_inspector():
    c, _ = _run(v2_ctx(), JOIN, PRECHECK, CandidateLeft(ts=V2_T0 + 100), Tick(ts=V2_T0 + 400))
    c, effects = _run(c, HrDecision(ts=V2_T0 + 500, choice=HrChoice.score_partial, actor="hr-1"))
    assert c.state == S.evaluating and c.complete is False and c.deadline is None
    assert c.hr_auto_decided is False
    assert effects == []  # v2: no RunEvaluation, no auto_decided notice (đợt 3 starts the Inspector)


@pytest.mark.parametrize("events", [
    [Tick(ts=V2_T0 + 300)],  # no_show
    [JOIN, Tick(ts=V2_T0 + 900)],  # precheck_failed
])
def test_v2_score_partial_is_rejected_when_hr_may_only_cancel(events):
    c, _ = _run(v2_ctx(), *events)
    assert c.state == S.awaiting_hr and c.hr_reason in ("no_show", "precheck_failed")
    step = transition(c, HrDecision(ts=V2_T0 + 1000, choice=HrChoice.score_partial, actor="hr-1"), RULES)
    assert step.rejected is not None and step.ctx.state == S.awaiting_hr and step.effects == []
    c, _ = _run(c, HrDecision(ts=V2_T0 + 1100, choice=HrChoice.cancel, actor="hr-1"))  # cancel still works
    assert c.state == S.canceled


def test_v2_cancel_from_awaiting_hr_still_cancels():
    c, _ = _run(v2_ctx(), Tick(ts=V2_T0 + 300))
    c, effects = _run(c, HrDecision(ts=V2_T0 + 400, choice=HrChoice.cancel, actor="hr-1"))
    assert c.state == S.canceled and c.end_reason.value == "hr_canceled"
    assert len(_notices(effects, "canceled")) == 1


def test_v2_early_join_waits_until_minus_10():
    c = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0 - 3600))
    assert c.state == S.scheduled and c.joined_early_at == V2_T0 - 3600 and c.deadline == V2_T0 - 600
    c = v2_apply(c, Tick(ts=V2_T0 - 600))
    assert c.state == S.precheck and c.precheck_started_at == V2_T0 - 600 and c.deadline == V2_T0 - 600 + 900
    assert c.joined_at == V2_T0 - 3600 and c.late_join_s is None


def test_v2_early_join_is_announced_once():
    step = transition(v2_ctx(), CandidateJoined(ts=V2_T0 - 3600), RULES)
    assert step.rejected is None
    assert [e.kind for e in step.effects] == ["joined_early"]


def test_v2_second_early_join_keeps_the_first():
    c = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0 - 3600))
    step = transition(c, CandidateJoined(ts=V2_T0 - 1800), RULES)  # worker restarted while waiting
    assert step.rejected is None and step.effects == []
    assert step.ctx.joined_early_at == V2_T0 - 3600 and step.ctx.deadline == V2_T0 - 600
    assert step.ctx.state == S.scheduled


def test_v2_early_join_without_later_tick_opens_on_next_event():
    # the sweeper is not needed to open the precheck: any event at/after the deadline fires it first
    c = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0 - 3600))
    step = transition(c, PrecheckResult(ts=V2_T0 - 500, passed=True, consent=True), RULES)
    assert step.rejected is None
    assert step.ctx.precheck_started_at == V2_T0 - 600 and step.ctx.state != S.scheduled


def test_v2_join_inside_window_goes_precheck_now():
    c = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0 - 300))
    assert c.state == S.precheck and c.joined_early_at is None
    assert c.joined_at == V2_T0 - 300 and c.precheck_started_at == V2_T0 - 300
    assert c.deadline == V2_T0 - 300 + 900 and c.late_join_s is None


def test_v2_late_join_still_notifies():
    c = v2_ctx()
    step = transition(c, CandidateJoined(ts=V2_T0 + 120), RULES)
    assert step.ctx.state == S.precheck and step.ctx.late_join_s == 120
    assert [e.kind for e in step.effects] == ["late_join"]


def test_v1_early_join_still_rejected():
    c = at_state(S.scheduled)
    step = transition(c, CandidateJoined(ts=T0 - 3600), RULES)
    assert step.rejected is not None and "link opens" in step.rejected
    assert step.ctx.state == S.scheduled and step.ctx.joined_early_at is None


def test_v1_no_show_still_cancels():
    c = at_state(S.scheduled)
    c, effects = _run(c, Tick(ts=T0 + 300))
    assert c.state == S.canceled and c.end_reason.value == "no_show" and c.hr_reason is None
    assert len(_notices(effects, "canceled")) == 1


def test_v1_awaiting_hr_still_auto_scores_after_24h():
    c = at_state(S.in_qa)
    c, _ = _run(c, CandidateLeft(ts=T0 + 200), Tick(ts=T0 + 500))
    assert c.state == S.awaiting_hr and c.deadline == T0 + 500 + RULES.hr_timeout_s and c.hr_reason is None
    c, effects = _run(c, Tick(ts=T0 + 500 + RULES.hr_timeout_s))
    assert c.state == S.evaluating and c.hr_auto_decided is True
    assert "run_evaluation" in _types(effects)


@pytest.mark.parametrize("reason", ["no_show", "precheck_failed", "candidate_left", "worker_lost"])
def test_to_awaiting_hr_v2_helper_per_reason(reason):
    c = v2_ctx().model_copy(update={"resume_to": S.in_qa, "saved_deadline": V2_T0 + 99.0, "deadline": V2_T0 + 5.0})
    effects = _to_awaiting_hr_v2(c, V2_T0 + 7, reason)
    assert c.state == S.awaiting_hr and c.hr_reason == reason and c.awaiting_hr_since == V2_T0 + 7
    assert c.deadline is None and c.resume_to == S.in_qa and c.saved_deadline == V2_T0 + 99.0
    assert [(e.type, e.kind) for e in effects] == [("notify_hr", "needs_decision")]
    assert effects[0].message


def test_to_awaiting_hr_v2_messages_differ_per_reason():
    messages = set()
    for reason in ("no_show", "precheck_failed", "candidate_left", "worker_lost"):
        effects = _to_awaiting_hr_v2(v2_ctx(), V2_T0, reason)
        messages.add(effects[0].message)
    assert len(messages) == 4


# ----- worker lost (spec 3.6) ------------------------------------------------------------------------------


def _oa_in_coding():
    return v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK, PartSubmitted(ts=V2_T0 + 70, part="quiz"))


def test_worker_lost_in_oa_only_notifies():
    c = _oa_in_coding()
    assert c.state == S.in_coding
    step = transition(c, WorkerLost(ts=V2_T0 + 700, silent_s=600), RULES)
    assert step.rejected is None
    assert step.ctx.state == S.in_coding and step.ctx.hr_reason is None and step.ctx.deadline == c.deadline
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "worker_lost")]
    assert step.effects[0].message == "Không thấy worker trong phòng; BE cần dispatch lại worker"


def test_worker_lost_quan_sat_only_notifies():
    c = v2_apply(v2_ctx(make_spec("human")), JOIN, PRECHECK)
    step = transition(c, WorkerLost(ts=V2_T0 + 400, silent_s=300), RULES)
    assert step.rejected is None and step.ctx.state == c.state and step.ctx.deadline == c.deadline
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "worker_lost")]


def test_worker_lost_screening_ai_after_2m_goes_awaiting_hr():
    c = v2_apply(v2_ctx(), JOIN, PRECHECK)
    assert c.state == S.in_qa
    part_deadline = c.deadline
    step = transition(c, WorkerLost(ts=V2_T0 + 200, silent_s=120), RULES)
    assert step.rejected is None
    assert step.ctx.state == S.awaiting_hr and step.ctx.hr_reason == "worker_lost" and step.ctx.deadline is None
    assert step.ctx.resume_to == S.in_qa and step.ctx.saved_deadline == part_deadline
    assert step.ctx.awaiting_hr_since == V2_T0 + 200 and step.ctx.end_reason is None
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "needs_decision")]


def test_worker_lost_screening_ai_before_2m_only_notifies():
    c = v2_apply(v2_ctx(), JOIN, PRECHECK)
    step = transition(c, WorkerLost(ts=V2_T0 + 200, silent_s=119.9), RULES)
    assert step.rejected is None and step.ctx.state == S.in_qa and step.ctx.hr_reason is None
    assert step.ctx.deadline == c.deadline and step.ctx.resume_to is None
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "worker_lost")]


def test_worker_lost_in_precheck_never_goes_awaiting_hr():
    """M2: nobody has joined the interview yet; the 15' precheck limit ends it as precheck_failed, not worker_lost."""
    c = v2_apply(v2_ctx(), JOIN)
    assert c.state == S.precheck
    step = transition(c, WorkerLost(ts=V2_T0 + 100, silent_s=600), RULES)
    assert step.rejected is None and step.ctx.state == S.precheck and step.ctx.hr_reason is None
    assert step.ctx.deadline == c.deadline and step.ctx.resume_to is None and step.ctx.saved_deadline is None
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "worker_lost")]


@pytest.mark.parametrize("session_type, mode", [("screening", "ai"), ("oa", None), ("human", "quan_sat")])
def test_worker_lost_in_precheck_is_a_notice_for_every_type(session_type, mode):
    c = v2_apply(v2_ctx(make_spec(session_type, mode)), JOIN)
    assert c.state == S.precheck
    step = transition(c, WorkerLost(ts=V2_T0 + 100, silent_s=600), RULES)
    assert step.ctx.state == S.precheck and [e.kind for e in step.effects] == ["worker_lost"]


def test_worker_lost_does_not_fire_part_deadlines():
    c = v2_apply(v2_ctx(), JOIN, PRECHECK)  # screening/ai: only the worker moves the part clocks
    step = transition(c, WorkerLost(ts=c.deadline + 3600, silent_s=60), RULES)
    assert step.rejected is None and step.ctx.state == S.in_qa and step.ctx.deadline == c.deadline
    assert [e.type for e in step.effects] == ["notify_hr"]


def test_worker_lost_oa_never_goes_awaiting_hr_however_long():
    step = transition(_oa_in_coding(), WorkerLost(ts=V2_T0 + 1000, silent_s=900), RULES)
    assert step.ctx.state == S.in_coding and [e.kind for e in step.effects] == ["worker_lost"]


@pytest.mark.parametrize("state", ["scheduled", "disconnected", "awaiting_hr", "evaluating", "completed"])
def test_worker_lost_outside_the_room_is_rejected(state):
    c = v2_ctx().model_copy(update={"state": S(state)})
    step = transition(c, WorkerLost(ts=V2_T0 + 100, silent_s=200), RULES)
    assert step.rejected is not None and step.effects == []
    assert step.ctx.state == S(state) and step.ctx.hr_reason is None


def test_worker_lost_in_a_v1_session_is_rejected():
    c = at_state(S.in_qa)
    step = transition(c, WorkerLost(ts=T0 + 200, silent_s=500), RULES)
    assert step.rejected is not None and step.effects == []
    assert step.ctx.state == S.in_qa and step.ctx.hr_reason is None
