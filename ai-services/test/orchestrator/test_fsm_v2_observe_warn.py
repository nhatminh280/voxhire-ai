"""v2 quan_sat: the ``duration_reached`` (cap - 15') and ``cap_in_5m`` (cap - 5') warnings to HR (spec 3.4, 3.6, 5.3)."""

import pytest

from app.contracts import (
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    EndReason,
    HrChoice,
    HrDecision,
    PrecheckResult,
    SectionSwitched,
    Tick,
)
from app.orchestrator.fsm import observe_marks, transition
from test.orchestrator.factories import RULES, S, V2_T0, make_spec, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
IN_PARTS = V2_T0 + 60  # the first part opens
DURATION = IN_PARTS + 40 * 60  # duration_minutes = 40
CAP = DURATION + 15 * 60
FIVE_LEFT = CAP - 5 * 60


def _ctx(minutes: int = 40, *, human: bool = False):
    spec = make_spec("human") if human else make_spec("screening", "quan_sat", duration_minutes=minutes)
    return v2_apply(v2_ctx(spec), JOIN, PRECHECK)


def _tick(c, ts):
    """Apply a tick; returns (new context, the kinds of its timer warnings, the step)."""
    step = transition(c, Tick(ts=ts), RULES)
    return step.ctx, [e.kind for e in step.effects if e.type == "timer_warning"], step


def test_duration_reached_at_duration_minutes():
    c = _ctx()
    assert c.deadline == CAP
    step = transition(c, Tick(ts=DURATION), RULES)
    warnings = [e for e in step.effects if e.type == "timer_warning"]
    assert [e.kind for e in warnings] == ["duration_reached"]
    assert warnings[0].remaining_s == CAP - DURATION == 900
    assert warnings[0].phase.value == "qa"
    assert step.ctx.state == S.in_qa  # a warning, never an end


def test_nothing_before_duration_reached():
    c = _ctx()
    _, kinds, _ = _tick(c, DURATION - 1)
    assert kinds == []


def test_cap_in_5m_at_cap_minus_300():
    c, kinds, _ = _tick(_ctx(), DURATION)
    assert kinds == ["duration_reached"]
    _, kinds, _ = _tick(c, FIVE_LEFT - 1)
    assert kinds == []
    step = transition(c, Tick(ts=FIVE_LEFT), RULES)
    warnings = [e for e in step.effects if e.type == "timer_warning"]
    assert [(e.kind, e.remaining_s) for e in warnings] == [("cap_in_5m", 300)]
    assert step.ctx.state == S.in_qa


def test_each_warning_once():
    c, kinds, _ = _tick(_ctx(), DURATION)
    assert kinds == ["duration_reached"]
    c, kinds, _ = _tick(c, DURATION + 30)
    assert kinds == []
    c, kinds, _ = _tick(c, FIVE_LEFT)
    assert kinds == ["cap_in_5m"]
    c, kinds, _ = _tick(c, FIVE_LEFT + 30)
    assert kinds == []
    assert observe_marks(c, RULES) == []


def test_a_late_tick_sends_both_in_order():
    _, kinds, step = _tick(_ctx(), FIVE_LEFT + 10)
    assert kinds == ["duration_reached", "cap_in_5m"]
    assert step.ctx.state == S.in_qa


def test_tick_after_the_cap_emits_no_warning_only_time_cap():
    """F22: at or past the deadline the end comes alone, no stale warnings in the same step."""
    for ts in (CAP, CAP + 100):
        c, kinds, step = _tick(_ctx(), ts)
        assert kinds == []
        assert c.state == S.evaluating and c.end_reason == EndReason.time_cap


def test_marks_follow_the_cap():
    c = _ctx()
    assert observe_marks(c, RULES) == [("duration_reached", DURATION), ("cap_in_5m", FIVE_LEFT)]
    c, _, _ = _tick(c, DURATION)
    assert observe_marks(c, RULES) == [("cap_in_5m", FIVE_LEFT)]


def test_marks_move_with_a_disconnection():
    """The cap stops while the candidate is away (3.4), so both marks move back by the time away."""
    c = _ctx()
    c = transition(c, CandidateLeft(ts=IN_PARTS + 600), RULES).ctx
    assert c.state == S.disconnected and observe_marks(c, RULES) == []  # nothing is due while away
    c = transition(c, CandidateRejoined(ts=IN_PARTS + 720), RULES).ctx  # away 120 s
    assert c.deadline == CAP + 120
    assert observe_marks(c, RULES) == [("duration_reached", DURATION + 120), ("cap_in_5m", FIVE_LEFT + 120)]
    _, kinds, _ = _tick(c, DURATION + 119)
    assert kinds == []
    _, kinds, _ = _tick(c, DURATION + 120)
    assert kinds == ["duration_reached"]


def test_no_warning_while_disconnected_and_no_repeat_after_rejoin():
    c, kinds, _ = _tick(_ctx(), DURATION)
    assert kinds == ["duration_reached"]
    c = transition(c, CandidateLeft(ts=DURATION + 60), RULES).ctx
    _, kinds, _ = _tick(c, FIVE_LEFT + 10)  # the cap is paused: the 5' mark is not due while away
    assert kinds == []
    step = transition(c, CandidateRejoined(ts=DURATION + 260), RULES)  # away 200 s
    assert [e.kind for e in step.effects if e.type == "timer_warning"] == []
    c = step.ctx
    assert observe_marks(c, RULES) == [("cap_in_5m", FIVE_LEFT + 200)]
    _, kinds, _ = _tick(c, FIVE_LEFT + 200)
    assert kinds == ["cap_in_5m"]


def test_rejoin_after_the_marks_passed_while_away_warns_at_rejoin():
    """Left just before the 15' mark and back after it would have passed: the mark moved with the cap."""
    c = transition(_ctx(), CandidateLeft(ts=DURATION - 10), RULES).ctx
    step = transition(c, CandidateRejoined(ts=DURATION + 240), RULES)  # away 250 s
    assert [e.kind for e in step.effects if e.type == "timer_warning"] == []
    c = step.ctx
    assert c.deadline == CAP + 250
    assert observe_marks(c, RULES)[0] == ("duration_reached", DURATION + 250)


def test_hr_continue_shifts_the_marks_and_does_not_repeat_them():
    c, kinds, _ = _tick(_ctx(), DURATION)
    c = transition(c, CandidateLeft(ts=DURATION + 10), RULES).ctx
    c = transition(c, Tick(ts=DURATION + 10 + RULES.rejoin_window_s), RULES).ctx
    assert c.state == S.awaiting_hr
    c = transition(c, HrDecision(ts=DURATION + 1000, actor="hr:u1", choice=HrChoice.continue_), RULES).ctx
    c = transition(c, CandidateRejoined(ts=DURATION + 1100), RULES).ctx
    assert c.state == S.in_qa
    assert observe_marks(c, RULES) == [("cap_in_5m", c.deadline - RULES.cap_warn_before_s)]
    assert c.deadline > CAP  # the cap moved later than the undisturbed one


def test_screening_ai_has_no_observe_warnings():
    c = v2_apply(v2_ctx(make_spec("screening", "ai")), JOIN, PRECHECK)
    assert observe_marks(c, RULES) == []
    _, kinds, _ = _tick(c, c.deadline - RULES.warn_before_s - 1000)
    assert kinds == []


def test_oa_has_no_observe_warnings():
    c = v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)
    assert observe_marks(c, RULES) == []
    assert observe_marks(v2_ctx(make_spec("screening", "quan_sat")), RULES) == []  # not yet in a part


def test_a_human_session_warns_and_keeps_the_flags_across_a_section_switch():
    c = _ctx(human=True)  # 60 minutes
    cap = c.deadline
    c, kinds, _ = _tick(c, cap - 900)
    assert kinds == ["duration_reached"]
    c = transition(c, SectionSwitched(ts=cap - 800, section="coding", problem_index=0), RULES).ctx
    assert c.state == S.in_coding and c.deadline == cap
    assert observe_marks(c, RULES) == [("cap_in_5m", cap - 300)]
    step = transition(c, Tick(ts=cap - 300), RULES)
    warning = [e for e in step.effects if e.type == "timer_warning"]
    assert [e.kind for e in warning] == ["cap_in_5m"] and warning[0].phase.value in ("coding", "project")


def test_reschedule_clears_the_flags():
    from app.orchestrator.fsm import LIVE_FIELDS

    assert "duration_warned" in LIVE_FIELDS and "cap_warned" in LIVE_FIELDS


def test_a_candidate_left_state_is_not_in_a_part():
    c = transition(_ctx(), CandidateLeft(ts=IN_PARTS + 10), RULES).ctx
    assert observe_marks(c, RULES) == []
