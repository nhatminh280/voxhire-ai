"""Builders shared by the FSM tests: valid plan/assignment and contexts moved
into a given state through the real transitions (no hand-set fields)."""

from app.contracts import (
    AgentTurn,
    AssignmentContract,
    AssignmentReady,
    CandidateJoined,
    CodingProblem,
    Competency,
    InterviewRequest,
    InterviewState,
    JdSkill,
    LinkReady,
    PartSubmitted,
    PlanContract,
    PlanReady,
    PrecheckResult,
    QaPurpose,
    QaQuestion,
    QuizQuestion,
    ScoreColumn,
    SeniorityLevel,
    SkillKind,
    Start,
    Variant,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import new_context, transition

RULES = TimingRules()
T0 = 3600.0  # scheduled time: 1 h after creation at ts=0
S = InterviewState


def make_plan(level: SeniorityLevel = SeniorityLevel.intern) -> PlanContract:
    return PlanContract(
        seniority_level=level,
        domain="backend",
        competencies=[
            Competency(name=ScoreColumn.technical_depth, weight=40),
            Competency(name=ScoreColumn.problem_solving, weight=40),
            Competency(name=ScoreColumn.communication, weight=20),
        ],
        jd_skills=[
            JdSkill(name="sql", column=ScoreColumn.technical_depth, kind=SkillKind.core),
            JdSkill(name="docker", column=ScoreColumn.technical_depth, kind=SkillKind.jd_gap),
        ],
    )


def make_assignment(directive) -> AssignmentContract:
    """Quiz answers are all 'A'; even questions test sql, odd ones docker."""
    quiz = [
        QuizQuestion(prompt=f"q{i}", options=["a", "b", "c", "d"], answer="A",
                     skill="sql" if i % 2 == 0 else "docker")
        for i in range(directive.quiz_count)
    ]
    qa = [
        QaQuestion(skill="sql", text="Truy vấn chậm dần khi dữ liệu tăng, bạn kiểm tra gì trước?"),
        QaQuestion(skill="docker", text="Bạn đã dùng Docker trong dự án nào chưa?", purpose=QaPurpose.check),
    ]
    problems = [
        CodingProblem(title=f"p{i}", difficulty=spec.difficulty, statement="...")
        for i, spec in enumerate(directive.problems)
    ]
    return AssignmentContract(quiz=quiz, qa_questions=qa, problems=problems)


def make_request(level: SeniorityLevel = SeniorityLevel.intern, position: str = "Backend Intern",
                 **kw) -> InterviewRequest:
    return InterviewRequest(position=position, jd="Python, SQL, Docker",
                            level=level, scheduled_at=T0, **kw)


def apply(ctx, *events):
    """Apply events in order; fail loudly if one is refused."""
    for ev in events:
        step = transition(ctx, ev, RULES)
        assert step.rejected is None, f"{ev.type} rejected: {step.rejected}"
        ctx = step.ctx
    return ctx


_ORDER = [S.created, S.planned, S.assigned, S.scheduled, S.precheck, S.in_quiz, S.in_qa, S.in_coding]


def at_state(state, level: SeniorityLevel = SeniorityLevel.intern, variant: Variant = Variant.V3,
             position: str = "Backend Intern"):
    """Context moved into ``state`` by real transitions.

    Times: join at T0, device check passes at T0+60 (quiz starts), quiz
    submitted at T0+120 (Q&A starts), agent has no Q&A question at T0+121
    (coding starts).
    """
    ctx = apply(new_context("t-1", make_request(level, position), variant), Start(ts=0))
    steps = [
        lambda c: PlanReady(ts=1, plan=make_plan(level)),
        lambda c: AssignmentReady(ts=2, assignment=make_assignment(c.directive)),
        lambda c: LinkReady(ts=3, link="mock://t-1"),
        lambda c: CandidateJoined(ts=T0),
        lambda c: PrecheckResult(ts=T0 + 60, passed=True, consent=True),
        lambda c: PartSubmitted(ts=T0 + 120),
        lambda c: AgentTurn(ts=T0 + 121, trigger="qa_start", text=None),
    ]
    for target, make_event in zip(_ORDER, [None] + steps):
        if make_event is not None:
            ctx = apply(ctx, make_event(ctx))
        if target == state:
            return ctx
    raise ValueError(f"at_state does not build {state}")


class FakeClock:
    """Wall clock the test moves by hand (epoch seconds, like ``time.time``)."""

    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> float:
        self.t += s
        return self.t
