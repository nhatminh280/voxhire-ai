"""The room's view of a live session: parts, question number, the HR observer's questions."""

from app.contracts import (
    AgentTurn,
    CandidateJoined,
    CandidateSpoke,
    ClosingBlock,
    GuardResult,
    HrQuestionAdded,
    InterviewState as S,
    PartSubmitted,
    PrecheckResult,
    QuestionDraft,
    QuestionSource,
    ScreeningBlock,
    SessionPhase,
    Tick,
)
from app.orchestrator.progress import hr_questions_of, progress_of, progress_v2
from test.orchestrator.factories import T0, V2_T0, apply, at_state, make_spec, v2_apply, v2_ctx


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


# ---- v2 -------------------------------------------------------------------------------------------------


def _oa_in_quiz():
    ctx = v2_ctx(make_spec("oa"))
    return v2_apply(ctx, CandidateJoined(ts=V2_T0), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))


def test_progress_v2_oa_parts_and_deadline():
    ctx = _oa_in_quiz()
    quiz = progress_v2(ctx)
    assert quiz["phase"] == "quiz" and quiz["deadline"] == ctx.deadline is not None
    assert quiz["parts"] == [{"phase": "quiz", "status": "current", "index": None, "total": 2},
                             {"phase": "coding", "status": "upcoming", "index": None, "total": 2}]
    assert quiz["accepts_hr_questions"] is False
    ctx = v2_apply(ctx, PartSubmitted(ts=V2_T0 + 90, part="quiz"))
    coding = progress_v2(ctx)
    assert coding["parts"][0]["status"] == "done"
    assert coding["parts"][1] == {"phase": "coding", "status": "current", "index": 1, "total": 2}
    assert coding["deadline"] == ctx.deadline
    scheduled = progress_v2(v2_ctx(make_spec("oa")))
    assert scheduled["phase"] is None and scheduled["deadline"] is None
    assert [p["status"] for p in scheduled["parts"]] == ["upcoming", "upcoming"]


def test_progress_v2_oa_without_quiz_has_only_coding():
    spec = make_spec("oa")
    spec = spec.model_copy(update={"oa": spec.oa.model_copy(update={"quiz": None})})
    assert [p["phase"] for p in progress_v2(v2_ctx(spec))["parts"]] == ["coding"]


def test_progress_v2_screening_ai_has_no_quiz_or_coding():
    spec = make_spec(screening=ScreeningBlock(
        questions=make_spec().screening.questions, closing=ClosingBlock(minutes=3, facts=["fact"])))
    ctx = v2_ctx(spec)
    progress = progress_v2(ctx)
    assert [p["phase"] for p in progress["parts"]] == ["qa", "closing"]
    assert progress["parts"][0]["total"] == 2
    assert progress["accepts_hr_questions"] is True
    ctx = v2_apply(ctx, CandidateJoined(ts=V2_T0), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))
    assert progress_v2(ctx)["phase"] == "qa"
    assert [p["phase"] for p in progress_v2(v2_ctx(make_spec()))["parts"]] == ["qa"]


def test_progress_v2_quan_sat_is_qa_only_and_never_takes_hr_questions():
    ctx = v2_ctx(make_spec(mode="quan_sat"))
    progress = progress_v2(ctx)
    assert [p["phase"] for p in progress["parts"]] == ["qa"]
    assert progress["accepts_hr_questions"] is False


def test_progress_v2_human_has_qa_and_coding_one_open():
    ctx = v2_ctx(make_spec("human"))
    assert [(p["phase"], p["status"]) for p in progress_v2(ctx)["parts"]] == [
        ("qa", "upcoming"), ("coding", "upcoming")]
    ctx = v2_apply(ctx, CandidateJoined(ts=V2_T0), PrecheckResult(ts=V2_T0 + 60, passed=True, consent=True))
    assert [(p["phase"], p["status"]) for p in progress_v2(ctx)["parts"]] == [
        ("qa", "current"), ("coding", "upcoming")]


def test_progress_v2_deadline_is_saved_one_while_disconnected_and_none_when_waiting():
    ctx = v2_ctx(make_spec("oa"), state=S.disconnected, deadline=None, saved_deadline=123.0, resume_to=S.in_quiz)
    assert progress_v2(ctx)["deadline"] == 123.0
    assert progress_v2(ctx)["phase"] == "quiz"
    waiting = v2_ctx(make_spec("oa"), state=S.awaiting_hr, deadline=None, saved_deadline=123.0)
    assert progress_v2(waiting)["deadline"] is None


def test_progress_v2_never_carries_question_text():
    spec = make_spec()
    ctx = v2_ctx(spec)
    text = repr(progress_v2(ctx))
    assert all(q.text not in text for q in spec.screening.questions)
    assert "Cau hoi" not in text
