"""v2: build the ``scheduled`` InterviewContext from a validated session body (spec 4.1).

No port is called here: v2 has no Assignment agent and no link, and the plan is not built here
(it arrives later through the ``cv_plan_ready`` event), so the body is mapped straight onto the
contracts the FSM already reads (``request.overrides``, ``directive``, ``assignment``).
"""

from __future__ import annotations

from app.contracts import (
    AssignmentContract,
    AssignmentDirective,
    CodingMode,
    CodingProblem,
    Difficulty,
    HrOverrides,
    InterviewContext,
    InterviewRequest,
    InterviewState,
    ProblemSpec,
    QaQuestion,
    QuizQuestion,
    SeniorityLevel,
    SessionCreate,
    SessionMode,
    SessionQuestion,
    SessionType,
    TranscriptContract,
    Variant,
)
from app.orchestrator.config import TimingRules

# Difficulty is not used in v2 (the BE picks the problems); the contract still needs one.
_DIFFICULTY = Difficulty.medium


def context_from_spec(spec: SessionCreate, create_hash: str, rules: TimingRules) -> InterviewContext:
    """The context of a freshly created v2 session: state ``scheduled``, no plan, no link."""
    questions = _qa_questions(spec)
    quiz, problems = _quiz(spec), _problems(spec)
    request = InterviewRequest(
        candidate_name=spec.candidate.name,
        position=spec.job.position,
        jd=spec.job.jd_text,
        cv=spec.candidate.cv_text,
        level=SeniorityLevel(spec.job.level),
        scheduled_at=spec.scheduled_at,
        overrides=_overrides(spec, questions),
    )
    return InterviewContext(
        interview_id=spec.session_id,
        state=InterviewState.scheduled,
        variant=Variant.V3,
        request=request,
        directive=_directive(spec),
        spec=spec,
        create_hash=create_hash,
        assignment=AssignmentContract(quiz=quiz, qa_questions=questions, problems=problems),
        deadline=spec.scheduled_at + rules.late_window_s,  # no-show, as in v1
        transcript=TranscriptContract(interview_id=spec.session_id),
    )


def effective_weights(spec: SessionCreate) -> dict[str, float]:
    """Column weights that sum to 1, over the columns that have at least one question (4.1).

    Without ``weights`` the used columns weigh the same. A used column the body leaves out of
    ``weights`` counts as 1; a column with no question is dropped even when the body weighs it.
    """
    block = spec.screening or spec.human
    if block is None:
        return {}
    used = list(dict.fromkeys(q.competency for q in block.questions))
    raw = {c: float((block.weights or {}).get(c, 1.0)) for c in used}
    total = sum(raw.values())
    return {c.value: w / total for c, w in raw.items()} if total else {}


def _qa_questions(spec: SessionCreate) -> list[QaQuestion]:
    block = spec.screening or spec.human
    return [_qa(q) for q in block.questions] if block is not None else []


def _qa(q: SessionQuestion) -> QaQuestion:
    return QaQuestion(
        skill=q.competency.value,
        text=q.text,
        competency=q.competency.value,
        probe=q.probe,
        required=q.required,
        question_id=q.id,
        follow_up_max=q.follow_up.max if q.follow_up.enabled else 0,
    )


def _quiz(spec: SessionCreate) -> list[QuizQuestion]:
    quiz = spec.oa.quiz if spec.oa is not None else None
    if quiz is None:
        return []
    return [QuizQuestion(prompt=i.prompt, options=list(i.options), answer=i.answer, skill=i.skill) for i in quiz.items]


def _problems(spec: SessionCreate) -> list[CodingProblem]:
    if spec.oa is not None:
        items = spec.oa.coding.problems if spec.oa.coding is not None else []
    elif spec.human is not None:
        items = spec.human.problems
    else:
        items = []
    return [CodingProblem(title=p.title, difficulty=_DIFFICULTY, statement=p.statement, starter_code="") for p in items]


def _is_ai_screening(spec: SessionCreate) -> bool:
    return spec.session_type == SessionType.screening and spec.mode == SessionMode.ai


def _directive(spec: SessionCreate) -> AssignmentDirective:
    quiz = spec.oa.quiz if spec.oa is not None else None
    # Only an oa session has a clock per problem; in a human session the observer paces the problems.
    clocked = spec.oa.coding.problems if spec.oa is not None and spec.oa.coding is not None else []
    return AssignmentDirective(
        coding_mode=CodingMode.dsa,
        ai_assistant_enabled=False,
        quiz_count=len(quiz.items) if quiz is not None else 0,
        quiz_minutes=quiz.minutes if quiz is not None else 0,
        qa_minutes=spec.duration_minutes if _is_ai_screening(spec) else 0,  # the 30' cap is the ai limit; quan_sat has no Q&A clock
        problems=[ProblemSpec(difficulty=_DIFFICULTY, minutes=p.minutes) for p in clocked],
    )


def _overrides(spec: SessionCreate, questions: list[QaQuestion]) -> HrOverrides:
    closing = spec.screening.closing if spec.screening is not None else None
    ai_screening = _is_ai_screening(spec)
    return HrOverrides(
        qa_questions=questions if spec.session_type != SessionType.oa else None,
        qa_minutes=spec.duration_minutes if ai_screening else None,
        skip_coding=ai_screening,
        closing_minutes=closing.minutes if closing is not None else None,
        closing_facts=list(closing.facts) if closing is not None else [],
    )
