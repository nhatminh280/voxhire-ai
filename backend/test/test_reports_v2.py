"""Reports v2 building blocks (SOW-13 P5 / P10) — pure, no database.

The stored report shape (old readers keep their keys), the backend's own
fallbacks, the roll-up's v1/v2 phase scores, the evaluator input helpers and
the follow-up flag the snapshot carries.
"""

import uuid

import pytest

from app.models.interview import Interview
from app.models.session import InterviewSession
from app.schemas.session import SessionStructure
from app.services import post_session, report_v2, snapshot_service
from app.services.snapshot_service import followups_enabled

INTEGRITY = {"total": 3, "counts": {"tab_switch": 2, "gaze_away": 1}, "unsupported": ["USB"],
             "events": [{"kind": "tab_switch"}]}
OA_RESULT = {"quiz": {"correct": 3, "total": 4},
             "coding": [{"task_id": "p1", "title": "Two sum", "passed": 1, "total": 2}],
             "score": 64}


def _session(**over) -> InterviewSession:
    fields = {"id": uuid.uuid4(), "interview_id": uuid.uuid4(), "order": 2,
              "type": "screening", "mode": "ai_led"}
    return InterviewSession(**{**fields, **over})


# --- P5: the follow-up flag ---------------------------------------------------------------


def test_the_structure_turns_followups_on_by_default():
    assert SessionStructure().followups is True
    assert SessionStructure(followups=False).model_dump()["followups"] is False


async def test_the_snapshot_carries_the_resolved_flag_to_the_orchestrator():
    case = Interview(id=uuid.uuid4(), jd_text="Python")
    session = _session(id=case.id, interview_id=case.id, order=1,
                       structure={"phases": [{"id": "tech", "kind": "qa"}]})
    case.sessions.append(session)
    assert (await snapshot_service.build_snapshot(None, case))["followups"] is True
    session.structure = {**session.structure, "followups": False}
    assert (await snapshot_service.build_snapshot(None, case))["followups"] is False
    session.type, session.mode = "oa", "proctored"
    session.structure = {"phases": [{"id": "quiz", "kind": "quiz"}]}
    assert (await snapshot_service.build_snapshot(None, case))["followups"] is False


@pytest.mark.parametrize("session_type, mode, structure, expected", [
    ("screening", "ai_led", None, True),  # no structure stored: the default
    ("screening", "ai_led", {"phases": []}, True),  # a structure from before P5
    ("screening", "ai_led", {"followups": None}, True),
    ("screening", "ai_led", {"followups": True}, True),
    ("screening", "ai_led", {"followups": False}, False),  # HR switched them off
    ("screening", "human_led", {"followups": True}, False),  # a person asks
    ("oa", "proctored", {"followups": True}, False),
    ("technical", "human_led", None, False),
])
def test_followups_enabled(session_type, mode, structure, expected):
    session = _session(type=session_type, mode=mode, structure=structure)
    assert followups_enabled(session) is expected


# --- the stored report ----------------------------------------------------------------------


def test_a_v2_report_keeps_the_keys_old_readers_use():
    evaluation = {"score": 72, "verdict_hint": "pass", "summary": "Clear answers.",
                  "strengths": ["Concrete"], "concerns": [], "items": [
                      {"label": "Q1", "score": 80, "comment": "ok"}],
                  "integrity_note": "3 moments flagged for review.", "source": "ai"}
    payload = {"session_type": "screening", "mode": "ai_led", "language": "en",
               "candidate_name": "An", "position": "Backend", "integrity": INTEGRITY}
    report = report_v2.build_report(evaluation, payload)
    assert report["version"] == 2 and report["score"] == report["overall_score"] == 72
    assert (report["max_score"], report["interview_summary"]) == (100, "Clear answers.")
    assert report["integrity"] == {"total": 3, "counts": {"tab_switch": 2, "gaze_away": 1},
                                   "unsupported": ["USB"]}  # the summary, never the events
    assert report["generated_at"] and "oa" not in report
    assert (report["candidate_name"], report["source"]) == ("An", "ai")


def test_an_oa_report_carries_its_result():
    payload = {"session_type": "oa", "mode": "proctored", "oa": {"result": OA_RESULT},
               "integrity": {}}
    report = report_v2.build_report(report_v2.fallback_evaluation(payload), payload)
    assert report["oa"] == OA_RESULT and report["score"] == 64


def test_the_backend_fallback_keeps_an_oa_score_and_scores_nothing_else():
    oa = report_v2.fallback_evaluation(
        {"session_type": "oa", "oa": {"result": OA_RESULT}, "integrity": INTEGRITY, "language": "en"})
    assert (oa["score"], oa["verdict_hint"], oa["source"]) == (64, "borderline", "fallback")
    assert oa["summary"].startswith("AI evaluation unavailable.")
    assert [(i["label"], i["score"]) for i in oa["items"]] == [("Quiz", 75), ("Two sum", 50)]
    other = report_v2.fallback_evaluation(
        {"session_type": "screening", "integrity": INTEGRITY, "language": "vi"})
    assert (other["score"], other["summary"], other["items"]) == (None, "AI evaluation unavailable.", [])
    assert other["integrity_note"].startswith("3 thời điểm được đánh dấu để xem lại")


def test_integrity_wording_is_evidence_not_a_verdict():
    assert report_v2.integrity_note(INTEGRITY, "en") == (
        "3 moments flagged for review (gaze away ×1, tab switch ×2).")
    assert report_v2.integrity_note({"total": 1, "counts": {}}, "en") == (
        "1 moment flagged for review.")
    assert report_v2.integrity_note({}, "en") == "No moments were flagged for review."


# --- roll-up ----------------------------------------------------------------------------------


@pytest.mark.parametrize("report, expected", [
    (None, (None, "")),
    ({"version": 2, "score": 81, "summary": "v2"}, (81, "v2")),
    ({"overall_score": 4.0, "max_score": 5.0, "summary": "v1"}, (80, "v1")),  # Inspector v1
    ({"overall_score": 3, "interview_summary": "old"}, (60, "old")),  # no max: out of 5
    ({"overall_score": "n/a", "summary": "x"}, (None, "x")),
])
def test_phase_score_reads_v2_and_rescales_v1(report, expected):
    assert report_v2.phase_score(report) == expected


def test_the_rollup_fallback_recommends_nothing():
    payload = {"phases": [{"type": "oa", "integrity": {"total": 2}},
                          {"type": "screening", "integrity": {"total": 0}},
                          {"type": "technical", "integrity": {"total": 1}}]}
    fallback = report_v2.fallback_rollup(payload)
    assert (fallback["recommendation"], fallback["source"]) == ("hold", "fallback")
    assert fallback["integrity_overview"] == (
        "3 moments flagged for review across the phases (OA 2, Screening 0, Interview 1).")


# --- evaluator input helpers ------------------------------------------------------------------

SNAPSHOT = {"legacy": False, "phases": [
    {"id": "tech", "kind": "qa", "resolved": {"question_set": {"questions": [
        {"text": "Q1?"}, {"text": ""}, {"text": "Q2?"}]}}},
    {"id": "code", "kind": "coding", "resolved": {"problems": []}},
    {"id": "beh", "kind": "behavioral", "resolved": {"question_set": {"questions": [{"text": "Q3?"}]}}},
]}


def test_the_script_uses_the_orchestrator_question_ids():
    assert post_session.script(SNAPSHOT) == [("tech:0", "Q1?"), ("tech:1", "Q2?"), ("beh:0", "Q3?")]
    assert post_session.script({"legacy": True, "plan": {}}) == []
    assert post_session.script(None) == []


def test_transcript_lines_count_seconds_from_the_first_segment():
    rows = [{"speaker": "interviewer", "name": "Minh", "t": 1000.0, "start_s": 5, "text": " Hi "},
            {"speaker": "candidate", "name": "An", "t": 1012.5, "start_s": 2, "text": "Hello"},
            {"speaker": "candidate", "t": 1013.0, "text": "   "}]
    assert post_session.transcript_lines(rows) == [
        {"speaker": "interviewer", "name": "Minh", "text": "Hi", "start_s": 0.0},
        {"speaker": "candidate", "name": "An", "text": "Hello", "start_s": 12.5}]
    no_clock = post_session.transcript_lines([{"speaker": "candidate", "start_s": 3, "text": "x"}])
    assert no_clock[0]["start_s"] == 3


def test_history_lines_map_the_old_conversation():
    history = [{"role": "agent", "content": "Tell me about Redis"},
               {"role": "candidate", "content": "A cache"}, {"role": "candidate", "content": ""}]
    assert post_session.history_lines(history) == [
        {"speaker": "interviewer", "text": "Tell me about Redis"},
        {"speaker": "candidate", "text": "A cache"}]


def test_notepad_input_needs_text():
    assert post_session.notepad_input(None) is None
    assert post_session.notepad_input({"text": "  "}) is None
    pad = post_session.notepad_input({"text": "def f(): pass", "mode": "coding",
                                      "problem": {"title": "Two sum", "statement": "x" * 5000}})
    assert pad["text"] == "def f(): pass" and pad["problem"]["title"] == "Two sum"
    assert len(pad["problem"]["statement"]) == post_session.MAX_STATEMENT


def test_oa_input_marks_quiz_answers_and_keeps_the_final_code():
    quiz = {"id": "q1", "kind": "quiz", "title": "Hash maps", "statement": "",
            "content": {"question": "What is O(1)?", "options": ["a", "b"], "answer": 1, "topic": "ds"}}
    quiz2 = {"id": "q2", "kind": "quiz", "title": "Lists", "content": {"question": "Q?", "answer": 0}}
    quiz3 = {"id": "q3", "kind": "quiz", "title": "Sets", "content": {"question": "S?", "answer": 2}}
    task = {"id": "p1", "kind": "dsa", "title": "Two sum", "statement": "Return indices."}
    session = _session(type="oa", mode="proctored", snapshot={"phases": [
        {"id": "quiz", "kind": "quiz", "resolved": {"problems": [quiz, quiz2, quiz3]}},
        {"id": "code", "kind": "coding", "resolved": {"problems": [task]}}]},
        oa_state={"answers": {"q1": 1, "q2": "2"}, "code": {"p1": "def two_sum(): ..."},
                  "result": OA_RESULT})
    oa = post_session.oa_input(session)
    assert oa["result"] == OA_RESULT
    assert [(q["question"], q["correct"]) for q in oa["quiz"]] == [
        ("What is O(1)?", True), ("Q?", False), ("S?", None)]
    assert oa["tasks"] == [{"task_id": "p1", "title": "Two sum", "statement": "Return indices.",
                            "code": "def two_sum(): ..."}]


def test_an_old_flow_oa_result_comes_from_its_assignment_result():
    coding = _session(type="oa", mode="proctored", assignment_result={"type": "coding", "problems": [
        {"code": "a", "last_run_result": {"tests_passed": 2, "tests_total": 4}},
        {"code": "b", "last_run_result": {"tests_passed": 4, "tests_total": 4}}]})
    assert post_session.oa_input(coding)["result"]["score"] == 75
    cognitive = _session(type="oa", mode="proctored",
                         assignment_result={"type": "cognitive", "correct": 4, "total": 5})
    assert post_session.oa_input(cognitive)["result"]["quiz"] == {"correct": 4, "total": 5}
    assert post_session.oa_input(_session(type="oa", mode="proctored"))["result"] == {}
