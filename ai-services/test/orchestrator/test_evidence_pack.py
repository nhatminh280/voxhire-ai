"""v2 ``SessionEvidence``: what a finished session packs for the grader (plan đợt 3, Task 4).

Contexts are built by hand from the factories (the packing is a pure read of the context; the FSM paths
that fill it have their own tests).
"""

import json

import pytest

from app.contracts import (
    ClosedPart,
    GuardResult,
    JudgeGroup,
    JudgeRecord,
    ProctorCheckpoint,
    ProblemResult,
    QuestionLog,
    QuestionSource,
    QuizResult,
    RunResult,
    SessionPhase,
    TranscriptContract,
    TranscriptTurn,
    Variant,
)
from app.orchestrator.evidence_pack import build_evidence, inspector_content

from .factories import S, V2_T0, at_state, make_spec, v2_ctx

NAME, EMAIL, PHONE = "Nguyen Van A", "an.nguyen@example.com", "+84 912 345 678"
CV = f"{NAME}, {EMAIL}, {PHONE}. 3 nam Python."
INTEGRITY_WORDS = ("integrity", "checkpoint", "gaze", "tab_switch")


def _spec(session_type, mode=None):
    spec = make_spec(session_type, mode)
    return spec.model_copy(update={"candidate": spec.candidate.model_copy(update={"cv_text": CV})})


def _turn(role, text, at, phase, name=None):
    return TranscriptTurn(role=role, content=text, ts=V2_T0 + at, phase=phase, name=name)


def _log(index, turn_index, at, main_index=None, move=""):
    return QuestionLog(
        interview_id="s-screening", variant=Variant.V3, phase=SessionPhase.qa, turn_index=turn_index, ts=V2_T0 + at,
        trigger="qa_answer", text="x", source=QuestionSource.prewritten, move=move, guard=GuardResult.not_applicable,
        main_index=main_index)


def _transcript(*turns):
    return TranscriptContract(interview_id="s", turns=list(turns))


def _screening_ai():
    """q1 asked and answered with one follow-up, q2 never asked."""
    qa = SessionPhase.qa
    turns = [
        _turn("agent", "Cau hoi 1: ban da xu ly viec nay the nao?", 40, qa),
        _turn("candidate", "Toi do log truoc.", 50, qa),
        _turn("agent", "Ban kiem tra ket qua ra sao?", 70, qa),
        _turn("candidate", "Toi chay lai test.", 90, qa),
    ]
    log = [_log(0, 0, 40, main_index=0), _log(0, 2, 70, move="probe")]
    return v2_ctx(_spec("screening", "ai"), t0=V2_T0, transcript=_transcript(*turns), question_log=log)


def _judge(index, status="ok", code="print(1)", score=88):
    problem_id = f"p{index + 1}"
    return JudgeRecord(
        problem_index=index, problem_id=problem_id, version=1, language="python", trigger="submit", status=status,
        code=code, code_sha256="0" * 64, groups={"sample": JudgeGroup(passed=2, total=2), "edge": JudgeGroup(passed=1, total=3)},
        score=score if status == "ok" else None, judge_version="1.0.0", received_at=V2_T0 + 500)


def _oa():
    closed = [
        ClosedPart(part="quiz", problem_index=None, reason="submitted", closed_at=V2_T0 + 100),
        ClosedPart(part="coding", problem_index=0, reason="submitted", closed_at=V2_T0 + 400),
        ClosedPart(part="coding", problem_index=1, reason="time_up", closed_at=V2_T0 + 1600),
    ]
    results = [ProblemResult(index=0, started_at=V2_T0 + 110, submitted_at=V2_T0 + 400, early=True,
                             auto_submitted=False, code="", last_run=RunResult(passed=1, total=3, ts=V2_T0 + 380))]
    return v2_ctx(
        _spec("oa"), t0=V2_T0, quiz_draft={0: "A", 1: "C"},
        quiz_result=QuizResult(correct=1, total=2, wrong_skills=["docker"], submitted_at=V2_T0 + 100, early=True),
        closed_parts=closed, problem_results=results, judge_results={"0": _judge(0)})


def test_oa_evidence_has_quiz_coding_and_no_transcript_answers():
    e = build_evidence(_oa(), 3)
    assert (e.evidence_version, e.session_type, e.mode, e.language) == (3, "oa", None, "vi")
    assert e.transcript == [] and e.questions == []
    assert e.quiz.correct == 1 and e.quiz.total == 2
    assert [(i.id, i.choice, i.correct) for i in e.quiz.items] == [("qz1", "A", True), ("qz2", "C", False)]
    first, second = e.coding
    assert (first.problem_id, first.version, first.title, first.language) == ("p1", 1, "Bai 1", "python")
    assert first.final_code == "print(1)" and first.closed_reason == "submitted"
    assert first.judge.status == "ok" and first.judge.score == 88 and first.judge.judge_version == "1.0.0"
    assert first.judge.groups["edge"].passed == 1 and first.judge.groups["edge"].total == 3
    assert first.last_run.passed == 1 and first.runs is None
    assert second.problem_id == "p2" and second.closed_reason == "time_up"
    assert e.weights == {} and e.complete is True and e.end_reason == "completed"


def test_screening_ai_questions_carry_answer_times_and_follow_ups():
    e = build_evidence(_screening_ai(), 1)
    q1 = e.questions[0]
    assert (q1.id, q1.source, q1.competency, q1.asked) == ("q1", "hr", "problem_solving", True)
    assert q1.probe == "hoi them ve ket qua"
    assert (q1.asked_at_s, q1.answer_start_s, q1.answer_end_s) == (40.0, 50.0, 90.0)
    assert [(f.text, f.asked_at_s) for f in q1.follow_ups] == [("Ban kiem tra ket qua ra sao?", 70.0)]
    assert [(t.turn, t.speaker, t.start_s, t.end_s, t.section) for t in e.transcript][:2] == [
        (0, "agent", 40.0, 40.0, "qa"), (1, "candidate", 50.0, 50.0, "qa")]
    assert e.weights == {"problem_solving": 0.5, "communication": 0.5}
    assert e.t0 == V2_T0 and e.ended_at == V2_T0 + 90  # no ``ended_at`` kept: the newest recorded time


def test_ended_at_is_when_the_session_entered_evaluating():
    ctx = _screening_ai().model_copy(update={"ended_at": V2_T0 + 95})  # kept by ``_finish`` (Task 5)
    assert build_evidence(ctx, 1).ended_at == V2_T0 + 95


def test_unasked_question_is_marked_not_asked():
    q2 = build_evidence(_screening_ai(), 1).questions[1]
    assert (q2.id, q2.asked) == ("q2", False)
    assert q2.asked_at_s is None and q2.answer_start_s is None and q2.follow_ups == []


def test_quan_sat_transcript_keeps_interviewer_turns_with_names():
    qa = SessionPhase.qa
    turns = [_turn("interviewer", "Chao ban, ban gioi thieu ve minh nhe.", 10, qa, name="Tran Thi B"),
             _turn("candidate", "Chao anh.", 20, qa)]
    ctx = v2_ctx(_spec("screening", "quan_sat"), t0=V2_T0, transcript=_transcript(*turns))
    e = build_evidence(ctx, 1)
    assert [(t.speaker, t.name) for t in e.transcript] == [("interviewer", "Tran Thi B"), ("candidate", None)]
    assert [q.asked for q in e.questions] == [None, None]  # a human asks: the context cannot tell which planned question


def test_human_coding_sections():
    turns = [_turn("interviewer", "Mo bai code nhe.", 100, SessionPhase.coding, name="Tran Thi B"),
             _turn("candidate", "Em bat dau.", 110, SessionPhase.coding),
             _turn("interviewer", "Quay lai cau hoi.", 90, SessionPhase.qa, name="Tran Thi B")]
    problem = JudgeRecord(**{**_judge(0).model_dump(), "problem_id": "h1"})
    ctx = v2_ctx(
        _spec("human"), t0=V2_T0, transcript=_transcript(*turns), judge_results={"0": problem},
        closed_parts=[ClosedPart(part="coding", problem_index=0, reason="section_end", closed_at=V2_T0 + 300)])
    e = build_evidence(ctx, 2)
    assert [t.section for t in e.transcript] == ["coding", "coding", "qa"]
    assert [(c.problem_id, c.closed_reason, c.language) for c in e.coding] == [("h1", "section_end", "python")]
    assert e.quiz is None and e.weights == {"problem_solving": 1.0}


def test_missing_judge_is_none_not_a_guess():
    ctx = _oa().model_copy(update={"judge_results": {"1": _judge(1, status="judge_error")}})
    first, second = build_evidence(ctx, 1).coding
    assert first.judge is None and first.closed_reason == "submitted"
    assert first.final_code is None  # the session's own copy is empty: no code is made up
    assert first.language == "python"  # the problem allows only one
    assert second.judge.status == "judge_error" and second.judge.score is None


def test_superseded_checkpoints_are_left_out():
    def mark(i, kind, superseded_by=None):
        return ProctorCheckpoint(
            checkpoint_id=f"s-screening:{i}", kind=kind, start_ts=V2_T0 + i, end_ts=V2_T0 + i + 3,
            start_s=float(i), end_s=float(i + 3), superseded_by=superseded_by, note="n")
    ctx = _screening_ai().model_copy(update={"proctor_checkpoints": [
        mark(1, "gaze_away", superseded_by="s-screening:2"), mark(2, "gaze_away"), mark(3, "tab_switch")]})
    integrity = build_evidence(ctx, 1).integrity
    assert [c.checkpoint_id for c in integrity.checkpoints] == ["s-screening:2", "s-screening:3"]
    assert integrity.counts == {"gaze_away": 1, "tab_switch": 1}
    assert "superseded_by" not in integrity.checkpoints[0].model_dump()


def test_evidence_never_contains_candidate_identity():
    marks = [ProctorCheckpoint(checkpoint_id="s-screening:1", kind="gaze_away", start_ts=V2_T0, end_ts=V2_T0 + 3,
                               start_s=0.0, end_s=3.0)]
    contexts = [_oa(), _screening_ai().model_copy(update={"proctor_checkpoints": marks}),
                v2_ctx(_spec("screening", "quan_sat")), v2_ctx(_spec("human"))]
    for ctx in contexts:
        assert CV in ctx.request.cv or NAME in ctx.request.candidate_name  # the context does hold them
        dumped = build_evidence(ctx, 1).model_dump_json()
        for secret in (NAME, EMAIL, PHONE, "an.nguyen", "912 345"):
            assert secret not in dumped


def test_inspector_content_has_no_integrity_words():
    marks = [ProctorCheckpoint(checkpoint_id="s-screening:1", kind="gaze_away", start_ts=V2_T0, end_ts=V2_T0 + 3,
                               start_s=0.0, end_s=3.0, note="tab_switch gaze")]
    ctx = _screening_ai().model_copy(update={"proctor_checkpoints": marks})
    e = build_evidence(ctx, 1)
    assert e.integrity.counts == {"gaze_away": 1}  # the marks are there ...
    content = inspector_content(e)
    assert "integrity" not in content
    text = json.dumps(content).lower()
    assert not [w for w in INTEGRITY_WORDS if w in text]  # ... but none of them reaches the grader's half
    assert content["questions"][0]["id"] == "q1"


def test_build_is_pure_and_refuses_a_v1_context():
    ctx = _screening_ai()
    assert build_evidence(ctx, 1) == build_evidence(ctx, 1)
    assert build_evidence(ctx, 2).evidence_version == 2
    with pytest.raises(ValueError):
        build_evidence(at_state(S.in_qa), 1)


def test_content_does_not_depend_on_proctoring_marks():
    """Rule #12: the same session with and without marks (even one that ends last) gives the same content."""
    late = ProctorCheckpoint(checkpoint_id="s-screening:9", kind="gaze_away", start_ts=V2_T0 + 5000,
                             end_ts=V2_T0 + 5003, start_s=5000.0, end_s=5003.0)
    plain = _screening_ai()
    marked = plain.model_copy(update={"proctor_checkpoints": [late]})
    assert inspector_content(build_evidence(marked, 1)) == inspector_content(build_evidence(plain, 1))
    assert build_evidence(marked, 1).integrity != build_evidence(plain, 1).integrity
