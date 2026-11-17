"""v2: ``candidate_rejoin_started`` holds the rejoin window for 60 s (spec 3.5, 5.1)."""

import pytest

from app.contracts import (
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateRejoinStarted,
    EVENT_ADAPTER,
    EXTERNAL_EVENTS,
    HrChoice,
    HrDecision,
    PrecheckResult,
    Tick,
)
from app.orchestrator.fsm import transition
from app.orchestrator.store.sessions import BACKEND_EVENTS
from test.orchestrator.factories import RULES, S, T0, V2_T0, at_state, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
L = V2_T0 + 100  # the candidate leaves here
HOLD = RULES.rejoin_hold_s  # 60
WINDOW = RULES.rejoin_window_s  # 300


def _in_qa():
    return v2_apply(v2_ctx(), JOIN, PRECHECK)


def _left():
    return v2_apply(_in_qa(), CandidateLeft(ts=L))


def test_the_rule_is_60_s():
    assert HOLD == 60


def test_rejoin_started_freezes_the_window_for_60s():
    c = v2_apply(_in_qa(), CandidateLeft(ts=L), CandidateRejoinStarted(ts=L + 100))
    assert c.state == S.disconnected
    assert c.deadline == L + 100 + HOLD + (WINDOW - 100) and c.rejoin_hold_until == L + 100 + HOLD
    assert c.deadline == L + 100 + 60 + 200


def test_second_start_during_the_hold_changes_nothing():
    c = v2_apply(_left(), CandidateRejoinStarted(ts=L + 100))
    step = transition(c, CandidateRejoinStarted(ts=L + 130), RULES)
    assert step.rejected is None and step.effects == []
    assert step.ctx.deadline == c.deadline and step.ctx.rejoin_hold_until == c.rejoin_hold_until


def test_second_start_in_the_same_window_does_not_hold_again():
    c = v2_apply(_left(), CandidateRejoinStarted(ts=L + 100))  # hold to L + 160, deadline L + 360
    step = transition(c, CandidateRejoinStarted(ts=L + 200), RULES)  # the hold has ended
    assert step.rejected is None and step.effects == []
    assert step.ctx.deadline == L + 360 and step.ctx.rejoin_hold_until == L + 160
    c = v2_apply(c, CandidateRejoinStarted(ts=L + 261), CandidateRejoinStarted(ts=L + 322))  # a start every ~61 s
    assert c.deadline == L + 360
    c = v2_apply(c, Tick(ts=L + 360))
    assert c.state == S.awaiting_hr and c.hr_reason == "candidate_left"


def test_a_new_window_after_rejoin_holds_again():
    c = v2_apply(_left(), CandidateRejoinStarted(ts=L + 100), CandidateRejoined(ts=L + 120))
    c = v2_apply(c, CandidateLeft(ts=L + 500), CandidateRejoinStarted(ts=L + 550))
    assert c.rejoin_hold_until == L + 550 + HOLD and c.deadline == L + 550 + HOLD + (WINDOW - 50)


def test_hold_pushes_the_expiry_out():
    c = v2_apply(_left(), CandidateRejoinStarted(ts=L + 100))  # deadline L + 360
    step = transition(c, Tick(ts=L + WINDOW + 10), RULES)  # past the plain window of 300 s
    assert step.ctx.state == S.disconnected
    step = transition(c, Tick(ts=L + 360), RULES)
    assert step.ctx.state == S.awaiting_hr and step.ctx.hr_reason == "candidate_left"


def test_rejoined_clears_the_hold():
    c = v2_apply(_left(), CandidateRejoinStarted(ts=L + 100), CandidateRejoined(ts=L + 120))
    assert c.state == S.in_qa and c.rejoin_hold_until is None


def test_continue_clears_the_hold():
    c = v2_apply(_left(), CandidateRejoinStarted(ts=L + 100))
    assert c.rejoin_hold_until is not None
    c = v2_apply(c, Tick(ts=L + 400))
    assert c.state == S.awaiting_hr
    c = v2_apply(c, HrDecision(ts=L + 5000, choice=HrChoice.continue_, actor="hr:u1"))
    assert c.state == S.disconnected and c.rejoin_hold_until is None
    assert c.deadline == L + 5000 + WINDOW


def test_rejoin_started_in_awaiting_hr_only_tells_hr():
    c = v2_apply(_left(), Tick(ts=L + WINDOW))
    assert c.state == S.awaiting_hr
    step = transition(c, CandidateRejoinStarted(ts=L + 1000), RULES)
    assert step.rejected is None and step.ctx.state == S.awaiting_hr
    assert [(e.type, e.kind) for e in step.effects] == [("notify_hr", "candidate_back")]
    assert step.ctx.joined_at == c.joined_at and step.ctx.rejoin_hold_until is None
    assert step.ctx.deadline == c.deadline and step.ctx.awaiting_hr_since == c.awaiting_hr_since


@pytest.mark.parametrize("state", ["scheduled", "precheck", "in_qa", "evaluating"])
def test_rejoin_started_elsewhere_is_ignored(state):
    c = v2_ctx().model_copy(update={"state": S(state)})
    step = transition(c, CandidateRejoinStarted(ts=V2_T0 + 5), RULES)
    assert step.rejected is None and step.effects == []
    assert step.ctx.state == S(state) and step.ctx.rejoin_hold_until is None


def test_rejoin_started_in_v1_is_rejected():
    c = at_state(S.in_qa).model_copy(update={"state": S.disconnected})
    step = transition(c, CandidateRejoinStarted(ts=T0 + 130), RULES)
    assert step.rejected is not None and step.effects == []


def test_event_is_known_to_the_wire():
    ev = EVENT_ADAPTER.validate_python({"type": "candidate_rejoin_started", "ts": 1.0})
    assert isinstance(ev, CandidateRejoinStarted)
    assert "candidate_rejoin_started" in EXTERNAL_EVENTS
    assert "candidate_rejoin_started" in BACKEND_EVENTS  # F21: the BE sends it, so its actions go to the outbox
