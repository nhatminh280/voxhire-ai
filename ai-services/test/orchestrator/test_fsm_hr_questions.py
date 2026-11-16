"""B11 + live HR questions in the FSM.

* B11: the HR-approved Q&A questions (``request.overrides.qa_questions``) are asked first; a
  must-ask (``required``) question is never cut by the clock.
* ``hr_question_added``: the HR observer queues a question at the end of the Q&A part while it
  is running or still to come; refused once it is over or in its last minutes.

Intern defaults: Q&A 10' (starts T0+120, deadline T0+720), warning 2' before, grace 120 s.
"""

from app.contracts import (
    AgentTurn,
    AssignmentReady,
    CandidateJoined,
    CandidateSpoke,
    GuardResult,
    HrOverrides,
    HrQuestionAdded,
    InterviewState as S,
    LinkReady,
    PartSubmitted,
    PlanReady,
    PrecheckResult,
    QaQuestion,
    QuestionDraft,
    QuestionSource,
    SessionPhase,
    Start,
    Tick,
)
from app.orchestrator.fsm import (
    MAX_HR_LIVE_QUESTIONS,
    hr_question_refusal,
    new_context,
    planned_qa,
    required_left,
    transition,
)
from test.orchestrator.factories import (
    RULES, T0, V2_T0, apply, at_state, make_assignment, make_plan, make_request, v2_ctx,
)

MUST_1 = QaQuestion(skill="HR", text="Vì sao bạn muốn đổi việc?", required=True)
MUST_2 = QaQuestion(skill="HR", text="Bạn có thể đi làm từ khi nào?", required=True)
APPROVED = QaQuestion(skill="sql", text="Bạn tối ưu truy vấn chậm thế nào?")


def _in_qa(approved: list[QaQuestion]):
    """Like ``at_state(S.in_qa)`` but with HR-approved questions in the request."""
    request = make_request(overrides=HrOverrides(qa_questions=approved))
    ctx = apply(new_context("t-1", request), Start(ts=0))
    ctx = apply(ctx, PlanReady(ts=1, plan=make_plan()))
    ctx = apply(ctx, AssignmentReady(ts=2, assignment=make_assignment(ctx.directive)),
                LinkReady(ts=3, link="mock://t-1"), CandidateJoined(ts=T0),
                PrecheckResult(ts=T0 + 60, passed=True, consent=True), PartSubmitted(ts=T0 + 120))
    assert ctx.state == S.in_qa
    return ctx


def _main(ts: float, index: int, text: str = "?") -> AgentTurn:
    draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable, main_index=index)
    return AgentTurn(ts=ts, trigger="qa_answer" if index else "qa_start", text=text, log=draft)


def _added(ts: float, qid: str = "hr-1", text: str = "Bạn từng làm việc nhóm từ xa chưa?",
           phase: SessionPhase = SessionPhase.qa) -> HrQuestionAdded:
    return HrQuestionAdded(ts=ts, id=qid, text=text, phase=phase)


# --- B11: approved questions first ------------------------------------------------------

def test_only_the_approved_questions_are_asked_when_hr_approved_a_set():
    # The generated questions were never reviewed by a human: not used (HR decision 2026-11-08).
    ctx = _in_qa([MUST_1, APPROVED])
    assert [q.text for q in planned_qa(ctx)] == [MUST_1.text, APPROVED.text]
    assert not any(q.text in [g.text for g in ctx.assignment.qa_questions] for q in planned_qa(ctx))


def test_qa_ends_when_the_approved_set_runs_out():
    ctx = apply(_in_qa([APPROVED]), _main(T0 + 130, 0, APPROVED.text),
                CandidateSpoke(ts=T0 + 160, text="Em xem execution plan trước"))
    step = transition(ctx, AgentTurn(ts=T0 + 170, trigger="qa_answer", text=None), RULES)
    assert step.ctx.state == S.in_coding  # nothing left to ask: on to coding


def test_without_approved_questions_the_generated_ones_stay():
    ctx = at_state(S.in_qa)
    assert planned_qa(ctx) == list(ctx.assignment.qa_questions)


# --- B11: must-ask questions are never cut by the clock -----------------------------------

def test_warning_does_not_announce_the_last_question_while_two_must_ask_are_left():
    ctx = _in_qa([MUST_1, MUST_2])
    assert required_left(ctx) == 2
    step = transition(ctx, Tick(ts=T0 + 600), RULES)
    assert [e.type for e in step.effects] == ["timer_warning"] and not step.ctx.qa_last_question


def test_warning_announces_the_last_must_ask_when_only_one_is_left():
    ctx = apply(_in_qa([MUST_1, MUST_2]), _main(T0 + 130, 0, MUST_1.text))
    assert required_left(ctx) == 1
    assert transition(ctx, Tick(ts=T0 + 600), RULES).ctx.qa_last_question


def test_time_up_with_must_ask_left_keeps_qa_open_until_they_are_asked():
    ctx = apply(_in_qa([MUST_1, MUST_2]), Tick(ts=T0 + 720))
    assert ctx.state == S.in_qa and ctx.deadline == T0 + 720 + RULES.qa_answer_grace_s
    assert not ctx.qa_last_question and not ctx.qa_time_up  # two left: keep going
    ctx = apply(ctx, _main(T0 + 730, 0, MUST_1.text), CandidateSpoke(ts=T0 + 760, text="Vì em muốn học thêm"))
    assert ctx.state == S.in_qa
    ctx = apply(ctx, Tick(ts=T0 + 840))  # next grace window: one left, announced as the last
    assert ctx.state == S.in_qa and ctx.qa_last_question
    ctx = apply(ctx, _main(T0 + 845, 1, MUST_2.text), CandidateSpoke(ts=T0 + 870, text="Tuần sau ạ"))
    # every must-ask asked: its answer ends Q&A (merge with R5: once it is heard out, on the next tick)
    assert ctx.state == S.in_qa and ctx.qa_end_due == T0 + 870 + RULES.qa_last_answer_quiet_s
    assert apply(ctx, Tick(ts=ctx.qa_end_due)).state == S.in_coding


def test_time_up_without_must_ask_left_behaves_as_before():
    ctx = apply(_in_qa([MUST_1]), _main(T0 + 130, 0, MUST_1.text), Tick(ts=T0 + 720))
    assert ctx.state == S.in_qa and ctx.qa_time_up  # the candidate is answering: one grace window
    ctx = apply(ctx, CandidateSpoke(ts=T0 + 750, text="..."))
    assert ctx.state == S.in_qa and ctx.qa_end_due is not None  # merge with R5: the answer is heard out
    assert apply(ctx, Tick(ts=ctx.qa_end_due)).state == S.in_coding


# --- live HR questions ----------------------------------------------------------------------

def test_hr_question_is_queued_at_the_end_of_the_qa_part():
    ctx = apply(_in_qa([MUST_1]), _added(T0 + 200))
    planned = planned_qa(ctx)
    assert planned[-1].text == "Bạn từng làm việc nhóm từ xa chưa?" and planned[-1].skill == "HR"
    assert planned[0].text == MUST_1.text  # nothing jumps the queue
    assert [h.id for h in ctx.hr_questions] == ["hr-1"] and ctx.hr_questions[0].added_at == T0 + 200


def test_hr_question_for_an_upcoming_qa_part_is_accepted():
    ctx = apply(at_state(S.in_quiz), _added(T0 + 70))
    assert len(ctx.hr_questions) == 1
    ctx = apply(ctx, PartSubmitted(ts=T0 + 120))
    assert planned_qa(ctx)[-1].text == "Bạn từng làm việc nhóm từ xa chưa?"


def test_hr_question_is_refused_once_qa_is_over():
    step = transition(at_state(S.in_coding), _added(T0 + 200), RULES)
    assert step.rejected and "over" in step.rejected and step.ctx.hr_questions == []


def test_hr_question_is_refused_in_the_last_minutes_of_qa():
    ctx = apply(at_state(S.in_qa), Tick(ts=T0 + 600))  # the 2' warning fired
    step = transition(ctx, _added(T0 + 610), RULES)
    assert step.rejected and "last minutes" in step.rejected


def test_only_the_qa_part_takes_hr_questions():
    for phase in (SessionPhase.quiz, SessionPhase.coding, SessionPhase.project):
        step = transition(at_state(S.in_quiz), _added(T0 + 70, phase=phase), RULES)
        assert step.rejected and "only the Q&A part" in step.rejected


def test_hr_question_duplicates_and_cap_are_refused():
    ctx = apply(at_state(S.in_qa), _added(T0 + 130))
    assert "already queued" in transition(ctx, _added(T0 + 131, text="Khác"), RULES).rejected
    twin = _added(T0 + 132, qid="hr-2", text="bạn đã dùng DOCKER trong dự án nào chưa?")
    assert "already in the question set" in transition(ctx, twin, RULES).rejected
    for i in range(2, MAX_HR_LIVE_QUESTIONS + 1):
        ctx = apply(ctx, _added(T0 + 140 + i, qid=f"hr-{i}", text=f"Câu HR số {i}?"))
    step = transition(ctx, _added(T0 + 200, qid="hr-x", text="Một câu nữa?"), RULES)
    assert step.rejected and f"at most {MAX_HR_LIVE_QUESTIONS}" in step.rejected


def test_refusal_reads_the_remembered_part_while_disconnected():
    ctx = at_state(S.in_qa)
    ctx.resume_to, ctx.state = S.in_qa, S.disconnected
    assert hr_question_refusal(ctx, SessionPhase.qa) is None
    ctx.resume_to = S.in_coding
    assert hr_question_refusal(ctx, SessionPhase.qa) == "the Q&A part is already over"


# --- merge: live HR questions vs the R5 last-answer hold -------------------------------------

def test_hr_question_is_refused_while_the_last_answer_is_heard_out():
    # The plan ran out mid-answer (R5): coding opens on a coming tick, so a new question would be lost.
    ctx = apply(_in_qa([APPROVED]), _main(T0 + 130, 0, APPROVED.text),
                CandidateSpoke(ts=T0 + 160, text="Em xem execution plan trước"))
    step = transition(ctx, AgentTurn(ts=T0 + 170, trigger="qa_answer", text=None, end_qa=True), RULES)
    assert step.ctx.state == S.in_qa and step.ctx.qa_end_due is not None
    assert hr_question_refusal(step.ctx, SessionPhase.qa) is not None
    refused = transition(step.ctx, _added(T0 + 171), RULES)
    assert refused.rejected and refused.ctx.hr_questions == []


def test_v2_hr_question_cannot_reuse_a_session_question_id():
    ctx = v2_ctx()
    ids = [q.question_id for q in planned_qa(ctx)]
    assert ids and ids[0] is not None
    step = transition(ctx, _added(V2_T0 + 5, qid=ids[0]), RULES)
    assert step.rejected == "question id is already used by the session"
    assert step.ctx.hr_questions == []


def test_v1_hr_question_may_reuse_a_planned_question_id():
    """M2: the id check is v2 only; a v1 live question whose id equals a planned ``question_id`` is queued as before."""
    ctx = at_state(S.in_qa)
    planned = planned_qa(ctx)
    assert planned
    planned[0].question_id = "q-1"  # v1 plans normally leave it None; set one to hit the old collision
    step = transition(ctx, _added(T0 + 170, qid="q-1"), RULES)
    assert step.rejected is None and [h.id for h in step.ctx.hr_questions] == ["q-1"]
