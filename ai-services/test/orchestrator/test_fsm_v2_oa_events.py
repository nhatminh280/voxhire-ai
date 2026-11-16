"""v2 oa events name the part / problem they are about; closed parts are recorded; the quiz has a 3 s grace."""

import pytest

from app.contracts import (
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    ClosedPart,
    CodeRun,
    HrChoice,
    HrDecision,
    PartSubmitted,
    PrecheckResult,
    QuizAnswered,
    Tick,
)
from app.orchestrator.fsm import transition
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_spec, oa_in_coding, v2_apply, v2_ctx

JOIN = CandidateJoined(ts=V2_T0)
PRECHECK = PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True)
IN_PARTS = V2_T0 + 60


def _in_quiz():
    return v2_apply(v2_ctx(make_spec("oa")), JOIN, PRECHECK)


def _rejected(ctx, event) -> str:
    step = transition(ctx, event, RULES)
    assert step.rejected is not None, f"{event.type} was accepted"
    return step.rejected


def _closed(ctx) -> list[tuple]:
    return [(p.part, p.problem_index, p.reason, p.closed_at) for p in ctx.closed_parts]


def test_v2_part_submitted_needs_part_and_index():
    quiz = _in_quiz()
    assert "needs part" in _rejected(quiz, PartSubmitted(ts=IN_PARTS + 10))
    assert "does not match" in _rejected(quiz, PartSubmitted(ts=IN_PARTS + 10, part="coding", problem_index=0))
    coding = oa_in_coding()
    assert "does not match" in _rejected(coding, PartSubmitted(ts=V2_T0 + 100, part="quiz"))
    assert "problem None is not open" in _rejected(coding, PartSubmitted(ts=V2_T0 + 100, part="coding"))
    assert "problem 1 is not open" in _rejected(coding, PartSubmitted(ts=V2_T0 + 100, part="coding", problem_index=1))
    after = v2_apply(quiz, PartSubmitted(ts=IN_PARTS + 10, part="quiz"))  # the quiz needs no index
    assert after.state == S.in_coding


def test_stale_part_submitted_does_not_close_next_problem():
    c = oa_in_coding()  # problem 0 open
    c = v2_apply(c, PartSubmitted(ts=V2_T0 + 100, part="coding", problem_index=0))
    assert c.problem_index == 1 and len(c.problem_results) == 1
    step = transition(c, PartSubmitted(ts=V2_T0 + 101, part="coding", problem_index=0), RULES)
    assert step.rejected == "problem 0 is not open"
    assert step.ctx.problem_index == 1 and len(step.ctx.problem_results) == 1


def test_code_run_for_another_problem_is_rejected():
    c = oa_in_coding()
    ok = v2_apply(c, CodeRun(ts=V2_T0 + 70, problem_index=0, passed=1, total=2))
    assert ok.last_run.passed == 1
    assert "problem 1 is not open" in _rejected(c, CodeRun(ts=V2_T0 + 70, problem_index=1, passed=1, total=2))
    assert "problem None is not open" in _rejected(c, CodeRun(ts=V2_T0 + 70, passed=1, total=2))


def test_closed_parts_record_submit_and_time_up():
    c = _in_quiz()
    c = v2_apply(c, PartSubmitted(ts=IN_PARTS + 10, part="quiz"))
    assert _closed(c) == [("quiz", None, "submitted", IN_PARTS + 10)]
    deadline = c.deadline
    c = v2_apply(c, Tick(ts=deadline))  # problem 0 runs out
    assert c.problem_index == 1
    c = v2_apply(c, PartSubmitted(ts=deadline + 30, part="coding", problem_index=1))
    assert _closed(c) == [("quiz", None, "submitted", IN_PARTS + 10), ("coding", 0, "time_up", deadline),
                          ("coding", 1, "submitted", deadline + 30)]
    assert all(isinstance(p, ClosedPart) for p in c.closed_parts)


def test_quiz_time_up_is_recorded_as_time_up():
    c = _in_quiz()
    c = v2_apply(c, Tick(ts=c.deadline))
    assert _closed(c) == [("quiz", None, "time_up", IN_PARTS + 2 * 60)]


def test_quiz_answer_inside_3s_grace_counts_after_time_up():
    c = _in_quiz()
    deadline = c.deadline
    c = v2_apply(c, QuizAnswered(ts=deadline - 5, index=0, choice="B"), Tick(ts=deadline))
    assert c.state == S.in_coding and (c.quiz_result.correct, c.quiz_result.total) == (0, 2)
    c = v2_apply(c, QuizAnswered(ts=deadline + 3, index=0, choice="A"), QuizAnswered(ts=deadline + 2, index=1, choice="A"))
    assert (c.quiz_result.correct, c.quiz_result.wrong_skills) == (2, [])
    assert c.quiz_result.submitted_at == deadline and c.quiz_result.early is False
    assert c.quiz_draft == {0: "A", 1: "A"}
    assert len(c.closed_parts) == 1  # the grace re-scores, it does not close anything again


def test_quiz_answer_after_the_grace_is_rejected():
    c = _in_quiz()
    deadline = c.deadline
    timed_out = v2_apply(c, Tick(ts=deadline))
    assert "does not accept" in _rejected(timed_out, QuizAnswered(ts=deadline + 3.5, index=0, choice="A"))
    assert "2 questions" in _rejected(timed_out, QuizAnswered(ts=deadline + 1, index=2, choice="A"))


def test_quiz_grace_also_follows_an_early_submit():
    c = _in_quiz()
    at = IN_PARTS + 10
    submitted = v2_apply(c, QuizAnswered(ts=at - 1, index=0, choice="B"), PartSubmitted(ts=at, part="quiz"))
    assert submitted.quiz_result.correct == 0
    fixed = v2_apply(submitted, QuizAnswered(ts=at + 3, index=0, choice="A"))
    assert fixed.quiz_result.correct == 1 and fixed.quiz_result.early is True and fixed.quiz_result.submitted_at == at
    assert len(fixed.closed_parts) == 1
    assert "does not accept" in _rejected(submitted, QuizAnswered(ts=at + 3.5, index=0, choice="A"))


def test_quiz_ran_out_while_disconnected_answer_after_rejoin_is_rejected():
    c = _in_quiz()
    deadline = c.deadline
    c = v2_apply(c, CandidateLeft(ts=deadline - 30))
    assert c.state == S.disconnected
    rejoin = deadline + 200  # inside the 5' rejoin window; the oa clock ran on while away
    c = v2_apply(c, CandidateRejoined(ts=rejoin))
    assert c.state == S.in_coding
    assert _closed(c) == [("quiz", None, "time_up", deadline)]  # anchored at the real deadline, not at the rejoin
    assert c.quiz_result.submitted_at == deadline
    assert "does not accept" in _rejected(c, QuizAnswered(ts=rejoin + 2, index=0, choice="A"))


def test_coding_problem_ran_out_while_disconnected_closes_at_its_deadline():
    c = oa_in_coding()
    deadline = c.deadline
    c = v2_apply(c, CandidateLeft(ts=deadline - 30), CandidateRejoined(ts=deadline + 200))
    assert c.problem_index == 1
    assert _closed(c) == [("coding", 0, "time_up", deadline)]


def test_quiz_grace_answer_while_disconnected_is_accepted_inside_3s():
    c = _in_quiz()
    deadline = c.deadline
    c = v2_apply(c, Tick(ts=deadline), CandidateLeft(ts=deadline + 1))
    assert c.state == S.disconnected
    c = v2_apply(c, QuizAnswered(ts=deadline + 2, index=0, choice="A"))
    assert c.quiz_result.correct == 1
    assert "does not accept" in _rejected(c, QuizAnswered(ts=deadline + 4, index=1, choice="A"))


def test_quiz_grace_runs_in_a_quiz_only_oa_that_has_ended():
    spec = make_spec("oa")
    c = v2_ctx(spec.model_copy(update={"oa": spec.oa.model_copy(update={"coding": None})}))
    c = v2_apply(c, JOIN, PRECHECK)
    deadline = c.deadline
    c = v2_apply(c, Tick(ts=deadline))
    assert c.state == S.evaluating
    c = v2_apply(c, QuizAnswered(ts=deadline + 2, index=0, choice="A"))
    assert c.quiz_result.correct == 1


def test_v1_part_submitted_without_fields_still_works():
    c = at_state(S.in_quiz)
    c = v2_apply(c, PartSubmitted(ts=c.deadline - 10))
    assert c.state == S.in_qa and c.closed_parts == []
    coding = at_state(S.in_coding)
    coding = v2_apply(coding, CodeRun(ts=coding.problem_started_at + 5, passed=1, total=2),
                      PartSubmitted(ts=coding.problem_started_at + 10))
    assert len(coding.problem_results) == 1 and coding.closed_parts == []


@pytest.mark.parametrize("kind", ["human"])
def test_human_code_run_needs_the_open_problem(kind):
    spec = make_spec(kind)
    spec = spec.model_copy(update={"human": spec.human.model_copy(update={"start_section": "coding"})})
    c = v2_apply(v2_ctx(spec), JOIN, PRECHECK)
    assert c.state == S.in_coding
    assert "is not open" in _rejected(c, CodeRun(ts=V2_T0 + 70, passed=0, total=1))
    assert v2_apply(c, CodeRun(ts=V2_T0 + 70, problem_index=0, passed=0, total=1)).last_run.total == 1


def _continued_after_waiting(c, deadline):
    """The candidate left at ``deadline - 30``, the rejoin window lapsed, HR continues 2 h later: ``(ctx, continue_ts)``."""
    c = v2_apply(c, CandidateLeft(ts=deadline - 30), Tick(ts=deadline - 30 + RULES.rejoin_window_s))
    assert c.state == S.awaiting_hr and c.deadline is None
    t = deadline + 2 * 3600
    return v2_apply(c, HrDecision(ts=t, choice=HrChoice.continue_, actor="hr:u1")), t


def test_part_expired_before_hr_continue_closes_at_its_real_deadline():
    c = _in_quiz()
    deadline = c.deadline
    c, t = _continued_after_waiting(c, deadline)
    c = v2_apply(c, CandidateRejoined(ts=t + 10))
    assert c.state == S.in_coding
    assert _closed(c) == [("quiz", None, "time_up", deadline)]
    assert c.quiz_result.submitted_at == deadline
    assert "does not accept" in _rejected(c, QuizAnswered(ts=t + 10, index=0, choice="A"))


def test_coding_expired_before_hr_continue_closes_at_its_real_deadline():
    c = oa_in_coding()
    deadline = c.deadline
    c, t = _continued_after_waiting(c, deadline)
    c = v2_apply(c, CandidateRejoined(ts=t + 10))
    assert c.problem_index == 1
    assert _closed(c) == [("coding", 0, "time_up", deadline)]


def test_part_with_time_left_before_hr_continue_keeps_its_remaining_time():
    c = oa_in_coding()
    deadline = c.deadline
    c = v2_apply(c, CandidateLeft(ts=V2_T0 + 100), Tick(ts=V2_T0 + 100 + RULES.rejoin_window_s))
    t = V2_T0 + 5000
    c = v2_apply(c, HrDecision(ts=t, choice=HrChoice.continue_, actor="hr:u1"), CandidateRejoined(ts=t + 10))
    assert c.state == S.in_coding and c.problem_index == 0 and c.closed_parts == []
    assert c.deadline == t + (deadline - (V2_T0 + 100 + RULES.rejoin_window_s))
