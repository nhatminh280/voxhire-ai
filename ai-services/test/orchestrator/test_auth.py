"""Service keys, per-caller event lists, actor.kind and events per session type (spec 2.1, 5.1, 5.2)."""

from __future__ import annotations

import pytest

from app.orchestrator.api.auth import (
    ACTOR_KINDS,
    BACKEND_EVENTS_V2,
    WORKER_EVENTS_V2,
    ServiceKeys,
    allowed_for_session,
    caller_for,
    check_actor,
    check_event_type,
)
from app.orchestrator.api.errors import BadRequest, Forbidden, Unauthorized
from test.orchestrator.factories import make_spec

KEYS = ServiceKeys(backend="be-secret", worker="wk-secret")
HR = {"kind": "hr", "id": "u1", "name": "Lan"}


def test_caller_for_keys():
    assert caller_for("be-secret", KEYS) == "backend"
    assert caller_for("wk-secret", KEYS) == "worker"
    for bad in (None, "", "x", "be-secret ", "Be-Secret", "bé-secret"):
        with pytest.raises(Unauthorized):
            caller_for(bad, KEYS)


def test_service_keys_repr_hides_the_keys():
    text = repr(KEYS)
    assert "be-secret" not in text and "wk-secret" not in text


def test_empty_configured_key_never_matches():
    with pytest.raises(Unauthorized):
        caller_for("", ServiceKeys(backend="", worker=""))


def test_lists_are_disjoint_and_match_the_spec():
    assert BACKEND_EVENTS_V2.isdisjoint(WORKER_EVENTS_V2)
    assert len(BACKEND_EVENTS_V2) == 12 and len(WORKER_EVENTS_V2) == 13
    for internal in ("worker_lost", "evaluation_done", "code_snapshot", "signal_received", "agent_failed"):
        assert internal not in BACKEND_EVENTS_V2 | WORKER_EVENTS_V2


@pytest.mark.parametrize("caller,etype,err", [
    ("worker", "hr_decision", Forbidden), ("backend", "tick", Forbidden),
    ("backend", "evaluation_done", BadRequest), ("backend", "code_snapshot", BadRequest),
    ("worker", "signal_received", BadRequest), ("worker", "agent_failed", BadRequest),
    ("worker", "worker_lost", BadRequest), ("backend", "worker_lost", BadRequest),
    ("worker", "nope", BadRequest), ("worker", 3, BadRequest), ("backend", None, BadRequest),
    ("worker", ["tick"], BadRequest),
    ("backend", "precheck_result", None), ("worker", "worker_degraded", None),
])
def test_check_event_type(caller, etype, err):
    if err is None:
        assert check_event_type(caller, etype) is None
    else:
        with pytest.raises(err):
            check_event_type(caller, etype)


def test_bad_request_carries_no_input_value():
    with pytest.raises(BadRequest) as exc:
        check_event_type("worker", "secret-candidate-text")
    assert "secret-candidate-text" not in str(exc.value) + str(exc.value.errors)
    assert exc.value.errors == [{"loc": ["type"], "type": "value_error"}]


def test_actor_required_and_kind_checked():
    with pytest.raises(BadRequest):
        check_actor({"type": "hr_decision", "choice": "cancel"})
    with pytest.raises(Forbidden):
        check_actor({"type": "hr_decision", "choice": "cancel", "actor": {**HR, "kind": "interviewer"}})
    out = check_actor({"type": "hr_decision", "choice": "cancel", "actor": HR})
    assert out == {"type": "hr_decision", "choice": "cancel", "actor": "hr:u1"}


@pytest.mark.parametrize("etype", ["end_requested", "section_switched"])
def test_hr_and_interviewer_both_allowed_for_end_and_switch(etype):
    for kind in ("hr", "interviewer"):
        out = check_actor({"type": etype, "actor": {**HR, "kind": kind}})
        assert out == {"type": etype}


@pytest.mark.parametrize("etype", ["review_submitted", "hr_question_added", "hr_decision"])
def test_hr_only_events_reject_interviewer(etype):
    with pytest.raises(Forbidden):
        check_actor({"type": etype, "actor": {**HR, "kind": "interviewer"}})


@pytest.mark.parametrize("actor", [
    None, "hr", [], {}, {"kind": "hr", "id": "u1"}, {"kind": "hr", "name": "x"}, {"id": "u1", "name": "x"},
    {**HR, "id": ""}, {**HR, "id": "a" * 129}, {**HR, "id": 5}, {**HR, "name": "n" * 201}, {**HR, "name": None},
    {**HR, "kind": "admin"}, {**HR, "kind": 3}, {**HR, "extra": 1},
])
def test_malformed_actor_is_bad_request(actor):
    with pytest.raises(BadRequest) as exc:
        check_actor({"type": "end_requested", "actor": actor})
    assert all(set(e) == {"loc", "type"} for e in exc.value.errors)


def test_actor_limits_boundaries_pass():
    actor = {"kind": "hr", "id": "a" * 128, "name": "n" * 200}
    assert check_actor({"type": "hr_decision", "choice": "cancel", "actor": actor})["actor"] == "hr:" + "a" * 128


def test_review_submitted_keeps_the_actor_as_kind_colon_id():
    out = check_actor({"type": "review_submitted", "decisions": [], "actor": HR})
    assert out == {"type": "review_submitted", "decisions": [], "actor": "hr:u1"}  # who decided the marks is reported


def test_actor_dropped_for_other_events():
    event = {"type": "hr_question_added", "id": "q1", "text": "t", "phase": "qa", "actor": HR}
    out = check_actor(event)
    assert "actor" not in out and out["text"] == "t"
    assert event["actor"] == HR  # input is not mutated


def test_events_without_actor_rules_pass_unchanged():
    event = {"type": "tick", "actor": {"anything": 1}}
    assert check_actor(event) == event
    assert set(ACTOR_KINDS) == {"hr_decision", "review_submitted", "hr_question_added", "end_requested",
                                "section_switched"}


def test_allowed_for_session_table():
    oa, ai = make_spec("oa"), make_spec("screening", "ai")
    obs, human = make_spec("screening", "quan_sat"), make_spec("human")
    assert allowed_for_session("quiz_answered", oa) and not allowed_for_session("quiz_answered", ai)
    assert not allowed_for_session("part_submitted", human)
    assert [allowed_for_session("code_run", s) for s in (oa, ai, obs, human)] == [True, False, False, True]
    for etype in ("hr_question_added", "agent_spoke", "candidate_mic"):
        assert [allowed_for_session(etype, s) for s in (oa, ai, obs, human)] == [False, True, False, False]
    assert [allowed_for_session("candidate_spoke", s) for s in (oa, ai, obs, human)] == [False, True, True, True]
    assert [allowed_for_session("judge_result", s) for s in (oa, ai, obs, human)] == [True, False, False, True]
    assert [allowed_for_session("section_switched", s) for s in (oa, ai, obs, human)] == [False, False, False, True]
    for etype in ("end_requested", "interviewer_spoke"):
        assert [allowed_for_session(etype, s) for s in (oa, ai, obs, human)] == [False, False, True, True]
    for etype in ("tick", "precheck_result", "interviewer_joined", "interviewer_left", "candidate_joined", "hr_decision", "proctor_checkpoints"):
        assert all(allowed_for_session(etype, s) for s in (oa, ai, obs, human))


def test_actor_extra_key_is_not_echoed():
    with pytest.raises(BadRequest) as exc:
        check_actor({"type": "end_requested", "actor": {**HR, "KHOA-LA": 1}})
    assert exc.value.errors == [{"loc": ["actor", "[key]"], "type": "extra_forbidden"}]
    assert "KHOA-LA" not in repr(exc.value.errors)
