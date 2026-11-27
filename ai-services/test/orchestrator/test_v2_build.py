"""Building the scheduled InterviewContext from a v2 body (no LLM, no port calls)."""

import pytest

from app.contracts import (
    AssignmentContract,
    AssignmentReady,
    ClosingBlock,
    CodingProblem,
    FollowUp,
    HumanBlock,
    QuizQuestion,
    ScreeningBlock,
    SessionQuestion,
)
from app.orchestrator.fsm import new_context, planned_qa, transition
from app.orchestrator.store.v2_build import context_from_spec, effective_weights
from test.orchestrator.factories import RULES, S, V2_T0, at_state, make_request, make_spec, v2_ctx


def _q(qid: str, column: str, **kw) -> SessionQuestion:
    return SessionQuestion(id=qid, text=f"question {qid}", competency=column, **kw)


def test_screening_ai_maps_questions_and_minutes():
    ctx = v2_ctx(make_spec("screening", "ai"))
    assert ctx.state == S.scheduled and ctx.deadline == V2_T0 + 300 and ctx.plan is None and ctx.link is None
    q = ctx.request.overrides.qa_questions[0]
    assert q.question_id == "q1" and q.follow_up_max == 2 and q.competency == "problem_solving"
    assert q.skill == "problem_solving"
    assert ctx.directive.qa_minutes == 25 and ctx.request.overrides.qa_minutes == 25
    assert ctx.request.overrides.skip_coding
    assert planned_qa(ctx) == ctx.request.overrides.qa_questions
    assert len(planned_qa(ctx)) == 2


def test_context_identity_and_request_come_from_the_body():
    spec = make_spec("screening", "ai")
    ctx = context_from_spec(spec, "hash-1", RULES)
    assert ctx.interview_id == spec.session_id and ctx.spec == spec and ctx.create_hash == "hash-1"
    assert ctx.request.candidate_name == spec.candidate.name and ctx.request.cv == spec.candidate.cv_text
    assert ctx.request.position == spec.job.position and ctx.request.jd == spec.job.jd_text
    assert ctx.request.level.value == spec.job.level and ctx.request.scheduled_at == spec.scheduled_at
    assert ctx.transcript is not None and ctx.transcript.interview_id == spec.session_id and ctx.transcript.turns == []
    assert ctx.directive.coding_mode.value == "dsa" and ctx.directive.ai_assistant_enabled is False
    assert ctx.variant.value == "V3"


def test_scheduled_at_of_the_body_is_kept():
    ctx = v2_ctx(make_spec("screening", "ai", scheduled_at=V2_T0 + 7200))
    assert ctx.request.scheduled_at == V2_T0 + 7200 and ctx.deadline == V2_T0 + 7200 + 300


def test_follow_up_disabled_maps_to_zero():
    block = ScreeningBlock(questions=[
        _q("a", "problem_solving", follow_up=FollowUp(enabled=False, max=3)),
        _q("b", "communication", follow_up=FollowUp(enabled=True, max=1)),
    ])
    ctx = v2_ctx(make_spec("screening", "ai", screening=block))
    assert [q.follow_up_max for q in ctx.request.overrides.qa_questions] == [0, 1]


def test_question_flags_are_carried():
    block = ScreeningBlock(questions=[_q("a", "problem_solving", probe="ask about indexes", required=True)])
    q = v2_ctx(make_spec("screening", "ai", screening=block)).request.overrides.qa_questions[0]
    assert q.probe == "ask about indexes" and q.required is True and q.text == "question a"


def test_closing_comes_from_the_body_only_in_ai():
    block = ScreeningBlock(
        questions=[_q("a", "problem_solving")], closing=ClosingBlock(minutes=4, facts=["remote", "5 days"]),
    )
    ai = v2_ctx(make_spec("screening", "ai", screening=block))
    assert ai.request.overrides.closing_minutes == 4 and ai.request.overrides.closing_facts == ["remote", "5 days"]
    no_closing = v2_ctx(make_spec("screening", "ai"))
    assert no_closing.request.overrides.closing_minutes is None and no_closing.request.overrides.closing_facts == []


def test_screening_assignment_holds_the_questions_and_nothing_else():
    ctx = v2_ctx(make_spec("screening", "ai"))
    assert ctx.assignment is not None
    assert ctx.assignment.qa_questions == ctx.request.overrides.qa_questions
    assert ctx.assignment.quiz == [] and ctx.assignment.problems == []
    assert ctx.directive.quiz_count == 0 and ctx.directive.quiz_minutes == 0 and ctx.directive.problems == []


def test_quan_sat_has_no_qa_clock():
    ctx = v2_ctx(make_spec("screening", "quan_sat", duration_minutes=90))
    assert ctx.directive.qa_minutes == 0 and ctx.request.overrides.qa_minutes is None  # no Q&A clock, 30' cap n/a (F24)
    assert ctx.spec.duration_minutes == 90 and ctx.request.overrides.closing_minutes is None


def test_oa_maps_quiz_and_problems():
    ctx = v2_ctx(make_spec("oa", None))
    assert [q.answer for q in ctx.assignment.quiz] == ["A", "A"]
    assert ctx.assignment.quiz[0].options == ["a", "b", "c", "d"] and ctx.assignment.quiz[0].skill
    assert ctx.directive.quiz_count == 2 and ctx.directive.quiz_minutes == 2
    assert ctx.directive.qa_minutes == 0 and ctx.assignment.qa_questions == []
    assert ctx.request.overrides.qa_questions is None
    assert len(ctx.assignment.problems) == 2 and ctx.assignment.problems[0].starter_code == ""
    assert ctx.assignment.problems[0].difficulty.value == "medium"
    assert ctx.assignment.problems[0].title and ctx.assignment.problems[0].statement


def test_oa_without_quiz_has_empty_quiz():
    base = make_spec("oa", None)
    spec = make_spec("oa", None, oa=base.oa.model_copy(update={"quiz": None}))
    ctx = v2_ctx(spec)
    assert ctx.directive.quiz_count == 0 and ctx.directive.quiz_minutes == 0 and ctx.assignment.quiz == []
    assert len(ctx.assignment.problems) == 2


def test_oa_problem_clocks_from_body():
    ctx = v2_ctx(make_spec("oa", None))
    assert [p.minutes for p in ctx.directive.problems] == [20, 20]
    assert [p.difficulty.value for p in ctx.directive.problems] == ["medium", "medium"]


def test_oa_without_coding_has_no_problems():
    base = make_spec("oa", None)
    ctx = v2_ctx(make_spec("oa", None, oa=base.oa.model_copy(update={"coding": None})))
    assert ctx.assignment.problems == [] and ctx.directive.problems == []
    assert len(ctx.assignment.quiz) == 2


def test_human_has_problems_but_no_problem_clocks():
    ctx = v2_ctx(make_spec("human", "quan_sat"))
    assert len(ctx.assignment.problems) == 1 and ctx.directive.problems == []
    assert len(ctx.request.overrides.qa_questions) == 1 and ctx.assignment.qa_questions == ctx.request.overrides.qa_questions
    assert ctx.directive.qa_minutes == 0 and ctx.spec.duration_minutes == 60
    assert not ctx.request.overrides.skip_coding


def test_human_without_questions_has_an_empty_set():
    base = make_spec("human", "quan_sat")
    ctx = v2_ctx(make_spec("human", "quan_sat", human=base.human.model_copy(update={"questions": []})))
    assert ctx.request.overrides.qa_questions == [] and ctx.assignment.qa_questions == []
    assert planned_qa(ctx) == []


def test_effective_weights_default_equal_on_used_columns():
    assert effective_weights(make_spec("screening", "ai")) == {"problem_solving": 0.5, "communication": 0.5}


def test_effective_weights_from_body_normalised_and_unused_column_dropped():
    block = ScreeningBlock(
        questions=[_q("a", "problem_solving"), _q("b", "communication")],
        weights={"problem_solving": 2, "communication": 1, "collaboration": 5},
    )
    w = effective_weights(make_spec("screening", "ai", screening=block))
    assert set(w) == {"problem_solving", "communication"}
    assert w["problem_solving"] == pytest.approx(2 / 3) and w["communication"] == pytest.approx(1 / 3)
    assert sum(w.values()) == pytest.approx(1.0)


def test_effective_weights_used_column_missing_from_body_counts_as_one():
    block = ScreeningBlock(
        questions=[_q("a", "problem_solving"), _q("b", "collaboration")], weights={"problem_solving": 3},
    )
    w = effective_weights(make_spec("screening", "ai", screening=block))
    assert w == {"problem_solving": pytest.approx(0.75), "collaboration": pytest.approx(0.25)}


def test_effective_weights_two_questions_one_column_count_once():
    block = ScreeningBlock(questions=[_q("a", "problem_solving"), _q("b", "problem_solving"), _q("c", "communication")])
    assert effective_weights(make_spec("screening", "ai", screening=block)) == {
        "problem_solving": 0.5, "communication": 0.5,
    }


def test_effective_weights_human_and_oa():
    assert effective_weights(make_spec("human", "quan_sat")) == {"problem_solving": 1.0}
    human = HumanBlock(questions=[_q("a", "technical_depth"), _q("b", "communication")], weights={"technical_depth": 1, "communication": 3})
    w = effective_weights(make_spec("human", "quan_sat", human=human))
    assert w == {"technical_depth": pytest.approx(0.25), "communication": pytest.approx(0.75)}
    assert effective_weights(make_spec("oa", None)) == {}


def test_v1_assignment_without_qa_is_still_rejected():
    ctx = at_state(S.planned)
    # An assignment with no Q&A question that otherwise matches the directive.
    d = ctx.directive
    quiz = [QuizQuestion(prompt=f"q{i}", options=["a", "b", "c", "d"], answer="A", skill="sql") for i in range(d.quiz_count)]
    problems = [CodingProblem(title=f"p{i}", difficulty=s.difficulty, statement="x") for i, s in enumerate(d.problems)]
    empty = AssignmentContract(quiz=quiz, qa_questions=[], problems=problems)
    step = transition(ctx, AssignmentReady(ts=2, assignment=empty), RULES)
    assert step.rejected is not None and "Q&A" in step.rejected
    assert step.ctx.state == S.planned and step.ctx.assignment is None


def test_v1_context_is_still_built_by_new_context():
    ctx = new_context("t-1", make_request())
    assert ctx.directive.quiz_count >= 1 and ctx.spec is None
