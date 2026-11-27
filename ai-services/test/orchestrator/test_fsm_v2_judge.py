"""v2 ``judge_result``: the BE stores the judge's result of a closed coding problem (spec 5.1, 7.1)."""

import hashlib

import pytest
from pydantic import ValidationError

from app.contracts import EVENT_ADAPTER, EXTERNAL_EVENTS, JudgeGroup, JudgeRecord, JudgeResult, PartSubmitted
from app.orchestrator.fsm import transition
from app.orchestrator.store.sessions import BACKEND_EVENTS
from test.orchestrator.factories import RULES, S, V2_T0, oa_in_coding, v2_apply

CODE = "def solution(a, b):\n    return a + b\n"
SHA = hashlib.sha256(CODE.encode("utf-8")).hexdigest()
GROUPS = {"sample": JudgeGroup(passed=2, total=2), "basic": JudgeGroup(passed=4, total=5)}
SUBMIT_AT = V2_T0 + 100


def _event(**over) -> JudgeResult:
    fields = dict(ts=SUBMIT_AT + 5, problem_index=0, problem_id="p1", version=1, language="python", trigger="submit",
                  status="ok", code=CODE, code_sha256=SHA, groups=GROUPS, score=88, judge_version="1.0.0")
    return JudgeResult(**{**fields, **over})


def _closed_oa():
    """oa in coding, problem 0 submitted (closed), problem 1 open."""
    return v2_apply(oa_in_coding(), PartSubmitted(ts=SUBMIT_AT, part="coding", problem_index=0))


def _rejected(ctx, event) -> str:
    step = transition(ctx, event, RULES)
    assert step.rejected is not None, "judge_result was accepted"
    assert step.ctx.judge_results == ctx.judge_results
    return step.rejected


def test_judge_result_for_a_closed_problem_is_stored():
    step = transition(_closed_oa(), _event(), RULES)
    assert step.rejected is None and step.effects == []
    record = step.ctx.judge_results["0"]
    assert isinstance(record, JudgeRecord)
    assert (record.problem_id, record.version, record.language, record.trigger, record.status) == (
        "p1", 1, "python", "submit", "ok")
    assert (record.code, record.code_sha256, record.score, record.judge_version, record.received_at) == (
        CODE, SHA, 88, "1.0.0", SUBMIT_AT + 5)
    assert record.groups == GROUPS
    assert list(step.ctx.judge_results) == ["0"]


def test_latest_judge_result_wins():
    c = v2_apply(_closed_oa(), _event(score=40, ts=SUBMIT_AT + 5), _event(score=95, ts=SUBMIT_AT + 9))
    assert c.judge_results["0"].score == 95 and c.judge_results["0"].received_at == SUBMIT_AT + 9


def test_judge_result_for_an_open_problem_is_rejected():
    c = _closed_oa()
    assert "not closed" in _rejected(c, _event(problem_index=1, problem_id="p2"))
    assert "not closed" in _rejected(oa_in_coding(), _event())  # nothing closed yet
    assert "not closed" in _rejected(c, _event(problem_index=7, problem_id="p1"))  # past the last problem


@pytest.mark.parametrize("over", [{"problem_id": "p2"}, {"version": 2}])
def test_judge_result_with_other_problem_id_or_version_is_rejected(over):
    assert "does not match" in _rejected(_closed_oa(), _event(**over))


def test_judge_result_with_wrong_sha_is_rejected():
    other = hashlib.sha256(b"other").hexdigest()
    assert "code_sha256" in _rejected(_closed_oa(), _event(code_sha256=other))
    assert "code_sha256" in _rejected(_closed_oa(), _event(code=CODE + "# edited"))
    with pytest.raises(ValidationError):  # a lone surrogate cannot be hashed: refused at the body, never a crash
        _event(code="\ud800")


@pytest.mark.parametrize("state", ["disconnected", "awaiting_hr", "failed", "evaluating", "completed"])
def test_judge_result_accepted_after_the_session(state):
    c = _closed_oa().model_copy(update={"state": S(state), "deadline": None})
    step = transition(c, _event(), RULES)
    assert step.rejected is None and step.effects == []
    assert step.ctx.state == S(state) and step.ctx.judge_results["0"].score == 88


@pytest.mark.parametrize("state", ["precheck", "scheduled", "canceled", "created"])
def test_judge_result_refused_before_the_parts_or_when_canceled(state):
    c = _closed_oa().model_copy(update={"state": S(state), "deadline": None})
    assert "does not accept" in _rejected(c, _event())


def test_judge_error_status_is_stored_without_score():
    c = v2_apply(_closed_oa(), _event(status="judge_error", groups={}, score=None, trigger="time_up"))
    record = c.judge_results["0"]
    assert (record.status, record.score, record.groups, record.trigger) == ("judge_error", None, {}, "time_up")


def test_judge_result_in_a_v1_session_is_rejected():
    from test.orchestrator.factories import at_state
    step = transition(at_state(S.in_coding), _event(), RULES)
    assert step.rejected is not None and "v2" in step.rejected


def test_judge_result_needs_no_live_field_and_survives_a_reschedule_field_list():
    from app.orchestrator.fsm import LIVE_FIELDS
    assert "judge_results" not in LIVE_FIELDS


def test_judge_result_is_a_backend_event():
    assert "judge_result" in BACKEND_EVENTS and "judge_result" in EXTERNAL_EVENTS


def test_judge_result_body_limits():
    body = _event().model_dump(mode="json")
    assert EVENT_ADAPTER.validate_python(body).type == "judge_result"
    bad = [{"language": "ruby"}, {"trigger": "now"}, {"status": "ran"}, {"score": 101}, {"score": -1},
           {"code_sha256": "ABC"}, {"code": "x" * 100_001}, {"problem_id": ""}, {"version": -1}, {"judge_version": ""},
           {"groups": {"sample": {"passed": 3, "total": 2}}},
           {"groups": {f"g{i}": {"passed": 0, "total": 0} for i in range(11)}}]
    for over in bad:
        with pytest.raises(ValidationError):
            EVENT_ADAPTER.validate_python({**body, **over})
