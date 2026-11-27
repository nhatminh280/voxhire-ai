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
from app.contracts import (
    HumanBlock,
    HumanProblem,
    InterviewContext,
    OaBlock,
    OaCoding,
    OaProblem,
    OaQuiz,
    OaQuizItem,
    ScreeningBlock,
    SessionCreate,
    SessionQuestion,
    session_body_hash,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import new_context, transition
from app.orchestrator.store.runner import Runner
from app.orchestrator.store.v2_build import context_from_spec

RULES = TimingRules()
T0 = 3600.0  # scheduled time: 1 h after creation at ts=0
# v2 scheduled time (epoch seconds, inside the body's 1e9..1e10 range). A v2 test that runs a store with a
# clock must use FakeClock(V2_T0) or an offset of it, or a join looks early and the session stays scheduled.
V2_T0 = 1_794_600_000.0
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


def v2_apply(ctx: InterviewContext, *events) -> InterviewContext:
    """Like ``apply`` for a v2 context (``v2_ctx``): events in order, a refused one fails the test."""
    return apply(ctx, *events)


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


def _v2_questions(*columns: str) -> list[SessionQuestion]:
    return [
        SessionQuestion(id=f"q{i}", text=f"Cau hoi {i}: ban da xu ly viec nay the nao?", competency=column,
                        probe="hoi them ve ket qua")
        for i, column in enumerate(columns, start=1)
    ]


def make_spec(session_type: str = "screening", mode: str | None = "ai", **over) -> SessionCreate:
    """A valid v2 body of the given kind; ``over`` replaces top-level fields (``duration_minutes=``, ``screening=``...).

    oa (mode None): quiz of 2 items (answer ``A``, 2'), 2 problems of 20'.
    screening: q1 problem_solving, q2 communication, ``duration_minutes=25``, never a ``closing``
    (a test that needs one passes ``screening=ScreeningBlock(..., closing=...)``).
    human (quan_sat): 1 question, 1 problem, ``duration_minutes=60``.
    ``mode`` is ignored for oa (always None) and human (always quan_sat).
    """
    body: dict = {
        "session_id": f"s-{session_type}",
        "application_id": "app-1",
        "session_type": session_type,
        "mode": None if session_type == "oa" else "quan_sat" if session_type == "human" else mode,
        "language": "vi",
        "scheduled_at": V2_T0,
        "candidate": {"name": "Nguyen Van A", "cv_text": "3 nam Python, SQL, Docker"},
        "job": {"position": "Backend Developer", "level": "junior", "jd_text": "Python, SQL, Docker"},
    }
    if session_type == "oa":
        body["oa"] = OaBlock(
            bank_version="bank-1",
            quiz=OaQuiz(minutes=2, items=[
                OaQuizItem(id=f"qz{i}", version=1, skill="sql" if i % 2 else "docker", prompt=f"quiz {i}",
                           options=["a", "b", "c", "d"], answer="A")
                for i in (1, 2)
            ]),
            coding=OaCoding(problems=[
                OaProblem(id=f"p{i}", version=1, title=f"Bai {i}", statement=f"De bai {i}", minutes=20,
                          languages=["python"])
                for i in (1, 2)
            ]),
        )
    elif session_type == "human":
        body["duration_minutes"] = 60
        body["human"] = HumanBlock(
            questions=_v2_questions("problem_solving"),
            problems=[HumanProblem(id="h1", version=1, title="Bai 1", statement="De bai 1")],
        )
    else:
        body["duration_minutes"] = 25
        body["screening"] = ScreeningBlock(questions=_v2_questions("problem_solving", "communication"))
    return SessionCreate.model_validate({**body, **over})


def v2_ctx(spec: SessionCreate | None = None, **over) -> InterviewContext:
    """The ``scheduled`` context of a v2 body (default: ``make_spec()``); ``over`` sets context fields on the result."""
    spec = spec or make_spec()
    ctx = context_from_spec(spec, session_body_hash(spec), RULES)
    return ctx.model_copy(update=over) if over else ctx


def run_turn_jobs_now(runner: Runner, ctx: InterviewContext,
                      trace: list[dict]) -> tuple[InterviewContext, list[dict]]:
    """Test shortcut for pure-runner tests (no store): run each pending v2 ``agent_turn`` job at once and apply its
    result in the same call. The server never does this: ``SessionStore`` runs the job in ``JobRunner`` once the
    lock is free and applies the result as a later event. A turn may ask for the next one (a part opens)."""
    while (job := next((j for j in ctx.pending_jobs if j.kind == "agent_turn"), None)) is not None:
        ctx, more = runner.process(ctx, runner.run_job(ctx, job))
        trace = trace + more
    return ctx, trace


def run_event(ctx: InterviewContext, event) -> tuple[InterviewContext, list[dict]]:
    """One event through the real runner with mock ports (follow-up events included): ``(ctx, trace)``.

    A v2 AI turn is a job; this helper runs it inside the same call (``run_turn_jobs_now``), unlike the store."""
    runner = Runner(mock_ports(), RULES)
    ctx, trace = runner.process(ctx, [event])
    return run_turn_jobs_now(runner, ctx, trace)


def oa_in_coding() -> InterviewContext:
    """An oa session without a quiz, in ``in_coding`` (join at ``V2_T0``, device check at ``V2_T0 + 60``)."""
    spec = make_spec("oa")
    spec = spec.model_copy(update={"oa": spec.oa.model_copy(update={"quiz": None})})
    return v2_apply(v2_ctx(spec), CandidateJoined(ts=V2_T0), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))
