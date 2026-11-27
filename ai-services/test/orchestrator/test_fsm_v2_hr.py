"""v2: what HR can decide in awaiting_hr / failed: continue, reschedule, rescore, cancel (spec 3.5, 5.1, M3)."""

import pytest

from app.contracts import (
    AgentFailed,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    EndReason,
    HrChoice,
    HrDecision,
    PartSubmitted,
    PrecheckResult,
    Tick,
    WorkerLost,
)
from app.orchestrator.fsm import remaining_s, transition
from app.orchestrator.hr_decision import HR_OPTIONS_V2, hr_decision_of
from test.orchestrator.factories import RULES, S, T0, V2_T0, at_state, make_spec, v2_apply, v2_ctx

HR = "hr:u1"
JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
L = V2_T0 + 100  # the candidate leaves here in most tests
REJOIN_WINDOW = RULES.rejoin_window_s  # 300


def _hr(ts, choice, **kw):
    return HrDecision(ts=ts, choice=choice, actor=HR, **kw)


def _in_qa():
    return v2_apply(v2_ctx(), JOIN, PRECHECK)


def _oa_in_coding():
    quiz = PartSubmitted(ts=V2_T0 + 70, part="quiz")
    return v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK, quiz)


def _human_in_qa():
    return v2_apply(v2_ctx(make_spec("human")), JOIN, PRECHECK)


def _left_and_waiting(c, left_at=L):
    """The candidate left at ``left_at`` and the rejoin window ran out: awaiting_hr / candidate_left."""
    c = v2_apply(c, CandidateLeft(ts=left_at), Tick(ts=left_at + REJOIN_WINDOW))
    assert c.state == S.awaiting_hr and c.hr_reason == "candidate_left"
    return c


# ----- continue (spec 3.5) -------------------------------------------------------------------------------


def test_continue_qa_keeps_the_time_left_when_the_candidate_left():
    c = _in_qa()
    d = c.deadline
    c = _left_and_waiting(c)
    t = L + 5000
    c = v2_apply(c, _hr(t, HrChoice.continue_))
    assert c.state == S.disconnected and c.deadline == t + REJOIN_WINDOW and c.resume_to == S.in_qa
    assert c.hr_reason is None and c.awaiting_hr_since is None and c.disconnected_at == t
    assert c.saved_deadline == t + (d - L)
    c = v2_apply(c, CandidateRejoined(ts=t + 10))
    assert c.state == S.in_qa and c.deadline == t + 10 + (d - L)
    assert c.resume_to is None and c.saved_deadline is None and c.disconnected_at is None


def test_continue_says_nothing():
    c = _left_and_waiting(_in_qa())
    step = transition(c, _hr(L + 5000, HrChoice.continue_), RULES)
    assert step.rejected is None and step.effects == []


def test_continue_oa_counts_time_until_awaiting_hr():
    c = _oa_in_coding()
    d = c.deadline
    c = _left_and_waiting(c)  # awaiting_hr since L + 300
    t = L + 5000
    c = v2_apply(c, _hr(t, HrChoice.continue_), CandidateRejoined(ts=t + 10))
    assert c.state == S.in_coding and c.deadline == t + (d - (L + REJOIN_WINDOW))  # no extra shift (oa clock)


def test_continue_oa_with_no_time_left_closes_the_problem_on_rejoin():
    c = _oa_in_coding()
    left_at = c.deadline - 100  # the problem runs out while the candidate is away and HR is deciding
    c = _left_and_waiting(c, left_at=left_at)
    assert remaining_s(c) == -200
    t = left_at + 5000
    c = v2_apply(c, _hr(t, HrChoice.continue_), CandidateRejoined(ts=t + 10))
    assert c.problem_results[-1].auto_submitted and c.problem_results[-1].index == 0
    assert c.problem_index == 1 and c.state == S.in_coding
    assert c.deadline == t + 10 + 20 * 60  # the next problem starts its own clock at the rejoin
    assert [(p.part, p.problem_index, p.reason, p.closed_at) for p in c.closed_parts][1:] == [
        ("coding", 0, "time_up", left_at + 100)]  # [0] is the quiz  # closed at its real deadline, not after HR's wait


def test_continue_after_worker_lost_uses_awaiting_hr_since():
    c = _in_qa()
    d = c.deadline
    c = v2_apply(c, WorkerLost(ts=V2_T0 + 200, silent_s=120))
    assert c.hr_reason == "worker_lost" and c.disconnected_at is None
    assert remaining_s(c) == d - (V2_T0 + 200)
    t = V2_T0 + 9000
    c = v2_apply(c, _hr(t, HrChoice.continue_))
    assert c.state == S.disconnected and c.saved_deadline == t + (d - (V2_T0 + 200))
    c = v2_apply(c, CandidateRejoined(ts=t + 10))
    assert c.state == S.in_qa and c.deadline == t + 10 + (d - (V2_T0 + 200))


def test_continue_quan_sat_keeps_the_cap_left():
    c = _human_in_qa()
    cap = c.deadline
    c = _left_and_waiting(c)
    t = L + 5000
    c = v2_apply(c, _hr(t, HrChoice.continue_), CandidateRejoined(ts=t + 10))
    assert c.state == S.in_qa and c.deadline == t + 10 + (cap - L)


def test_continue_window_runs_out_again_back_to_awaiting_hr():
    c = _in_qa()
    d = c.deadline
    c = _left_and_waiting(c)
    first = remaining_s(c)
    assert first == d - L
    t = L + 5000
    c = v2_apply(c, _hr(t, HrChoice.continue_), Tick(ts=t + REJOIN_WINDOW))
    assert c.state == S.awaiting_hr and c.hr_reason == "candidate_left" and c.resume_to == S.in_qa
    assert c.awaiting_hr_since == t + REJOIN_WINDOW and remaining_s(c) == first  # the Q&A clock stayed stopped
    c = v2_apply(c, _hr(t + 9000, HrChoice.continue_))  # and HR may continue again from here
    assert c.state == S.disconnected


def test_second_continue_is_rejected():
    c = _left_and_waiting(_in_qa())
    t = L + 5000
    c = v2_apply(c, _hr(t, HrChoice.continue_))
    step = transition(c, _hr(t + 5, HrChoice.continue_), RULES)
    assert step.rejected is not None and step.effects == []
    assert step.ctx.state == S.disconnected and step.ctx.deadline == c.deadline == t + REJOIN_WINDOW


@pytest.mark.parametrize("reason", ["no_show", "precheck_failed"])
def test_continue_is_rejected_before_any_content(reason):
    events = [Tick(ts=V2_T0 + 300)] if reason == "no_show" else [JOIN, Tick(ts=V2_T0 + 900)]
    c = v2_apply(v2_ctx(), *events)
    assert c.hr_reason == reason
    step = transition(c, _hr(V2_T0 + 2000, HrChoice.continue_), RULES)
    assert step.rejected is not None and step.ctx.state == S.awaiting_hr and step.effects == []


def test_continue_outside_awaiting_hr_is_rejected():
    for c in (v2_ctx(), _in_qa()):
        step = transition(c, _hr(V2_T0 + 10, HrChoice.continue_), RULES)
        assert step.rejected is not None and step.ctx.state == c.state


# ----- remaining_s ---------------------------------------------------------------------------------------


def test_remaining_s_is_none_without_a_saved_deadline():
    c = v2_apply(v2_ctx(), Tick(ts=V2_T0 + 300))  # no_show: nothing was running
    assert remaining_s(c) is None


# ----- reschedule ----------------------------------------------------------------------------------------

NEW = V2_T0 + 7200


def test_reschedule_from_scheduled_keeps_the_material():
    c = v2_ctx()
    step = transition(c, _hr(V2_T0 - 3600, HrChoice.reschedule, new_scheduled_at=NEW), RULES)
    assert step.rejected is None
    n = step.ctx
    assert n.state == S.scheduled and n.request.scheduled_at == NEW and n.deadline == NEW + RULES.late_window_s
    assert n.assignment == c.assignment and n.spec == c.spec and n.create_hash == c.create_hash
    assert n.history == []


@pytest.mark.parametrize("reason", ["no_show", "precheck_failed"])
def test_reschedule_from_awaiting_hr(reason):
    events = [Tick(ts=V2_T0 + 300)] if reason == "no_show" else [CandidateJoined(ts=V2_T0 - 3600), Tick(ts=V2_T0 - 600),
                                                                  Tick(ts=V2_T0 - 600 + 900)]
    c = v2_apply(v2_ctx(), *events)
    assert c.state == S.awaiting_hr and c.hr_reason == reason
    c2 = v2_apply(c, _hr(V2_T0 + 5000, HrChoice.reschedule, new_scheduled_at=V2_T0 + 90_000))
    assert c2.state == S.scheduled and c2.hr_reason is None and c2.joined_early_at is None
    assert c2.awaiting_hr_since is None and c2.joined_at is None and c2.precheck_started_at is None
    assert c2.deadline == V2_T0 + 90_000 + RULES.late_window_s and c2.request.scheduled_at == V2_T0 + 90_000
    assert c2.assignment == c.assignment and c2.create_hash == c.create_hash
    # the new date works like a fresh one: a join at the new time opens the device check
    c3 = v2_apply(c2, CandidateJoined(ts=V2_T0 + 90_000))
    assert c3.state == S.precheck


@pytest.mark.parametrize("new", [None, "past", 1794600000000.0])
def test_reschedule_needs_a_future_time_in_seconds(new):
    c = v2_ctx()
    ts = V2_T0 - 3600
    new = ts - 1 if new == "past" else new  # in the range, but not after the decision
    step = transition(c, _hr(ts, HrChoice.reschedule, new_scheduled_at=new), RULES)
    assert step.rejected is not None and step.ctx.state == S.scheduled and step.effects == []
    assert step.ctx.request.scheduled_at == V2_T0 and step.ctx.deadline == c.deadline


def test_reschedule_after_candidate_left_is_rejected():
    c = _left_and_waiting(_in_qa())
    step = transition(c, _hr(L + 5000, HrChoice.reschedule, new_scheduled_at=L + 90_000), RULES)
    assert step.rejected is not None and step.ctx.state == S.awaiting_hr and step.effects == []


def test_reschedule_during_the_session_is_rejected():
    step = transition(_in_qa(), _hr(V2_T0 + 100, HrChoice.reschedule, new_scheduled_at=NEW), RULES)
    assert step.rejected is not None and step.ctx.state == S.in_qa


# ----- cancel / rescore at failed ------------------------------------------------------------------------


def _failed():
    c = _in_qa()
    return v2_apply(c, AgentFailed(ts=V2_T0 + 500, agent="interview", error="boom"))


def test_agent_failed_stamps_failed_at():
    c = _failed()
    assert c.state == S.failed and c.end_reason == EndReason.agent_failed and c.failed_at == V2_T0 + 500


def test_cancel_from_failed():
    c = v2_apply(_failed(), _hr(V2_T0 + 900, HrChoice.cancel))
    assert c.state == S.canceled and c.end_reason == EndReason.hr_canceled


def test_cancel_during_the_session_is_still_rejected():
    step = transition(_in_qa(), _hr(V2_T0 + 100, HrChoice.cancel), RULES)
    assert step.rejected is not None and step.ctx.state == S.in_qa


def test_rescore_from_failed_goes_evaluating_without_inspector():
    failed = _failed()
    step = transition(failed, _hr(V2_T0 + 900, HrChoice.rescore), RULES)
    assert step.rejected is None and step.effects == []  # v2: no RunEvaluation; a grading job instead
    assert step.ctx.state == S.evaluating and step.ctx.complete == failed.complete and step.ctx.deadline is None


def test_rescore_of_completed_regrades_and_stays_completed():
    c = v2_ctx().model_copy(update={"state": S.completed, "deadline": None})
    step = transition(c, _hr(V2_T0 + 900, HrChoice.rescore), RULES)
    assert step.rejected is None and step.ctx.state == S.completed  # wave 3: a regrade job (test_fsm_v2_evaluating)
    assert [j.trigger for j in step.ctx.pending_jobs] == ["rescore"]


def test_rescore_in_awaiting_hr_is_rejected():
    c = _left_and_waiting(_in_qa())
    step = transition(c, _hr(L + 5000, HrChoice.rescore), RULES)
    assert step.rejected is not None and step.ctx.state == S.awaiting_hr


def test_score_partial_still_works_after_candidate_left():
    c = _left_and_waiting(_in_qa())
    c = v2_apply(c, _hr(L + 5000, HrChoice.score_partial))
    assert c.state == S.evaluating and c.complete is False


@pytest.mark.parametrize("choice", [HrChoice.continue_, HrChoice.rescore])
def test_v1_rejects_continue_and_rescore(choice):
    c = at_state(S.in_qa)
    step = transition(c, _hr(T0 + 200, choice), RULES)
    assert step.rejected == "v2 only" and step.ctx.state == S.in_qa


# ----- the early-join pin (F8) ---------------------------------------------------------------------------


def test_early_join_then_leave_ends_as_precheck_failed():
    """Pin test: green before this task too. CandidateLeft is not accepted in ``scheduled``."""
    c = v2_apply(v2_ctx(), CandidateJoined(ts=V2_T0 - 3600))
    step = transition(c, CandidateLeft(ts=V2_T0 - 3000), RULES)
    assert step.rejected is not None and step.ctx.state == S.scheduled
    c = v2_apply(c, Tick(ts=V2_T0 - 600))
    assert c.state == S.precheck
    c = v2_apply(c, Tick(ts=V2_T0 - 600 + 900))
    assert c.state == S.awaiting_hr and c.hr_reason == "precheck_failed"


# ----- hr_decision_of (spec 4.2, M3) ---------------------------------------------------------------------


def test_options_table():
    assert dict(HR_OPTIONS_V2) == {
        "no_show": ("reschedule", "cancel"), "precheck_failed": ("reschedule", "cancel"),
        "candidate_left": ("continue", "score_partial", "cancel"),
        "worker_lost": ("continue", "score_partial", "cancel"),
        "agent_failed": ("rescore", "cancel"), "evaluation_failed": ("rescore", "cancel"),
    }


def test_hr_decision_of_awaiting_hr():
    c = _left_and_waiting(_in_qa())
    assert hr_decision_of(c) == {"reason": "candidate_left", "since": L + REJOIN_WINDOW,
                                 "options": ["continue", "score_partial", "cancel"]}


def test_hr_decision_of_failed():
    assert hr_decision_of(_failed()) == {"reason": "agent_failed", "since": V2_T0 + 500,
                                         "options": ["rescore", "cancel"]}


def test_hr_decision_of_failed_without_failed_at_has_null_since():
    c = _failed().model_copy(update={"failed_at": None})  # a wave-1 session that failed before failed_at existed
    assert hr_decision_of(c)["since"] is None


@pytest.mark.parametrize("state", [S.scheduled, S.in_qa, S.evaluating, S.completed, S.canceled])
def test_hr_decision_of_is_none_elsewhere(state):
    assert hr_decision_of(v2_ctx().model_copy(update={"state": state, "deadline": None})) is None


def test_hr_decision_of_v1_is_none():
    assert hr_decision_of(at_state(S.in_qa)) is None
