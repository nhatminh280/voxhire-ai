"""The room's view of a live session: parts, question number, the HR observer's questions."""

from app.contracts import (
    AgentTurn,
    CandidateSpoke,
    GuardResult,
    HrQuestionAdded,
    InterviewState as S,
    QuestionDraft,
    QuestionSource,
    SessionPhase,
    Tick,
)
from app.orchestrator.progress import hr_questions_of, progress_of
from test.orchestrator.factories import T0, apply, at_state


def _main(ts: float, index: int) -> AgentTurn:
    draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable, main_index=index)
    return AgentTurn(ts=ts, trigger="qa_answer" if index else "qa_start", text=f"Câu {index + 1}?", log=draft)


def _statuses(progress):
    return [(p["phase"], p["status"]) for p in progress["parts"]]


def test_no_progress_before_the_material_exists():
    assert progress_of(at_state(S.planned)) is None


def test_parts_follow_the_session():
    quiz = progress_of(at_state(S.in_quiz))
    assert quiz["phase"] == "quiz" and _statuses(quiz) == [
        ("quiz", "current"), ("qa", "upcoming"), ("coding", "upcoming")]
    assert quiz["accepts_hr_questions"] is True
    assert progress_of(at_state(S.scheduled))["phase"] is None

    ctx = apply(at_state(S.in_qa), _main(T0 + 130, 0))
    qa = progress_of(ctx)
    assert _statuses(qa)[:2] == [("quiz", "done"), ("qa", "current")]
    assert qa["parts"][1] == {"phase": "qa", "status": "current", "index": 1, "total": 2}

    coding = progress_of(at_state(S.in_coding))
    assert coding["parts"][2] == {"phase": "coding", "status": "current", "index": 1, "total": 2}
    assert coding["accepts_hr_questions"] is False


def test_progress_never_carries_question_text():
    ctx = apply(at_state(S.in_qa), HrQuestionAdded(ts=T0 + 125, id="hr-1", text="Bí mật?", phase=SessionPhase.qa))
    assert "Bí mật" not in repr(progress_of(ctx))


def test_hr_question_status_queued_then_asked():
    ctx = apply(at_state(S.in_qa), HrQuestionAdded(ts=T0 + 125, id="hr-1", text="Câu HR?", phase=SessionPhase.qa))
    assert hr_questions_of(ctx) == [{"id": "hr-1", "text": "Câu HR?", "phase": "qa", "status": "queued",
                                     "position": 3, "total": 3}]
    ctx = apply(ctx, _main(T0 + 130, 0), CandidateSpoke(ts=T0 + 140, text="Dạ em trả lời"),
                _main(T0 + 150, 1), CandidateSpoke(ts=T0 + 160, text="Dạ em trả lời tiếp"),
                _main(T0 + 170, 2))
    assert hr_questions_of(ctx)[0]["status"] == "asked"


def test_hr_question_not_reached_when_qa_ends_first():
    ctx = apply(at_state(S.in_qa), HrQuestionAdded(ts=T0 + 125, id="hr-1", text="Câu HR?", phase=SessionPhase.qa),
                Tick(ts=T0 + 720))  # time up on the agent's turn: straight to coding
    assert ctx.state == S.in_coding
    assert hr_questions_of(ctx)[0]["status"] == "not_reached"
