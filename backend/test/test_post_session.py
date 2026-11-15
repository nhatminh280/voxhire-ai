"""Reports v2 against Postgres (SOW-13 §5.5): the post-session job, the /end hook, the roll-up.

ai-services is faked at its one seam (``report_client``); everything else —
answers, integrity events, sessions, the stored report — is real rows.
"""

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.common.enums import InterviewStatus
from app.databases.session import SessionLocal
from app.models.answer import Answer
from app.models.integrity import IntegrityEvent
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.services import post_session, report_client, transcript_service

SNAPSHOT = {"version": 1, "legacy": False, "followups": True, "phases": [
    {"id": "tech", "kind": "qa", "resolved": {"question_set": {"questions": [
        {"text": "Q1?"}, {"text": "Q2?"}]}}},
    {"id": "beh", "kind": "behavioral", "resolved": {"question_set": {"questions": [
        {"text": "Q3?"}]}}},
]}
EVALUATION = {"score": 74, "verdict_hint": "pass", "summary": "Concrete answers.",
              "strengths": ["Examples"], "concerns": ["Q2 unclear"],
              "items": [{"label": "Q1", "score": 80, "comment": "Good"}],
              "integrity_note": "2 moments flagged for review.", "source": "ai"}


class FakeAi:
    """``report_client`` stand-in: records the bodies, answers or raises."""

    def __init__(self, answer=EVALUATION, error: Exception | None = None) -> None:
        self.answer, self.error, self.bodies = answer, error, []

    async def __call__(self, payload: dict) -> dict:
        self.bodies.append(payload)
        if self.error is not None:
            raise self.error
        return dict(self.answer)


class Notes:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, key: str, event: str) -> None:
        self.sent.append((key, event))


async def _seed(*sessions: dict) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A case (language vi) with these sessions in order; the first one has the case's id."""
    async with SessionLocal() as db:
        case = Interview(id=uuid.uuid4(), jd_text="Python", position="Backend",
                         candidate_name="An", language="vi")
        db.add(case)
        await db.flush()
        ids = []
        for order, fields in enumerate(sessions, 1):
            sid = case.id if order == 1 else uuid.uuid4()
            db.add(InterviewSession(**{
                "id": sid, "interview_id": case.id, "order": order,
                "status": InterviewStatus.IN_PROGRESS, "assignment_finished": False,
                "assistant_enabled": True, **fields}))
            ids.append(sid)
        await db.commit()
        return case.id, ids


async def _add(*rows) -> None:
    async with SessionLocal() as db:
        db.add_all(rows)
        await db.commit()


def _answer(sid, ref, text, t0, transcript, status="live") -> Answer:
    return Answer(session_id=sid, question_ref=ref, question_text=text, t_question_start=t0,
                  t_question_end=t0 + 3, t_answer_start=t0 + 5, t_answer_end=t0 + 20,
                  transcript=transcript, end_reason="button", transcript_status=status)


def _event(case_id, sid, kind, at) -> IntegrityEvent:
    return IntegrityEvent(id=uuid.uuid4(), session_id=sid, interview_id=case_id, kind=kind,
                          severity="low", started_at=at, ended_at=at + 2)


async def _session(sid) -> InterviewSession:
    async with SessionLocal() as db:
        return await db.get(InterviewSession, sid)


async def _ai_led_case():
    case_id, (oa_id, sid) = await _seed(
        {"type": "oa", "mode": "proctored"},
        {"type": "screening", "mode": "ai_led", "snapshot": SNAPSHOT},
    )
    await _add(
        _answer(sid, "tech:0", "Q1?", 1000, "Em dùng Redis"),
        _answer(sid, "tech:0#f1", "Bạn đo thế nào?", 1030, "Hit rate"),
        _answer(sid, "tech:1", "Q2?", 1060, "", status="pending_offline"),
        _answer(sid, "tech:0", "Q1?", 900, "Lần đầu"),  # an earlier attempt (dropped, re-read)
        _event(case_id, sid, "tab_switch", 1010), _event(case_id, sid, "tab_switch", 1040),
        # the OA's events are another session's: not this report's (the old per-case bug)
        _event(case_id, oa_id, "gaze_away", 500), _event(case_id, oa_id, "gaze_away", 520),
        _event(case_id, oa_id, "phone_detected", 540),
    )
    return case_id, oa_id, sid


async def test_an_ai_led_session_is_scored_from_its_own_answers_and_events(app_client, monkeypatch):
    case_id, _, sid = await _ai_led_case()
    ai, notes = FakeAi(), Notes()
    monkeypatch.setattr(report_client, "session_report", ai)

    await post_session.run(sid, notify=notes)

    [body] = ai.bodies
    assert (body["session_type"], body["mode"], body["language"]) == ("screening", "ai_led", "vi")
    assert (body["position"], body["candidate_name"]) == ("Backend", "An")
    assert body["qa"] == [
        {"question": "Q1?", "answer": "Lần đầu … Em dùng Redis",
         "followups": [{"question": "Bạn đo thế nào?", "answer": "Hit rate"}]},
        {"question": "Q2?", "answer": post_session.NO_TRANSCRIPT, "followups": []},
        {"question": "Q3?", "answer": "", "followups": []},  # never reached: still listed
    ]
    integrity = body["integrity"]
    assert (integrity["total"], integrity["counts"]) == (2, {"tab_switch": 2})
    assert [e["kind"] for e in integrity["events"]] == ["tab_switch", "tab_switch"]

    done = await _session(sid)
    assert done.status == InterviewStatus.COMPLETED
    report = done.report
    assert report["version"] == 2 and report["score"] == report["overall_score"] == 74
    assert (report["summary"], report["interview_summary"]) == ("Concrete answers.",) * 2
    assert report["integrity"] == {"total": 2, "counts": {"tab_switch": 2}, "unsupported": []}
    assert report["max_score"] == 100 and report["source"] == "ai" and report["generated_at"]
    assert notes.sent == [(str(sid), "report_ready"), (str(case_id), "report_ready")]

    await post_session.run(sid, notify=notes)  # idempotent: the report stays, no second call
    assert len(ai.bodies) == 1 and len(notes.sent) == 2


async def test_an_unreachable_ai_services_still_completes_with_a_fallback(app_client, monkeypatch):
    _, _, sid = await _ai_led_case()
    monkeypatch.setattr(report_client, "session_report", FakeAi(error=httpx.ConnectError("down")))
    await post_session.run(sid, notify=Notes())
    done = await _session(sid)
    assert done.status == InterviewStatus.COMPLETED
    assert (done.report["score"], done.report["source"]) == (None, "fallback")
    assert done.report["summary"] == "AI evaluation unavailable."
    assert done.report["integrity_note"].startswith("2 thời điểm được đánh dấu để xem lại")


async def test_a_bug_while_building_the_input_still_completes_the_session(app_client, monkeypatch):
    _, _, sid = await _ai_led_case()

    async def broken(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(post_session, "evaluator_input", broken)
    await post_session.run(sid, notify=Notes())
    done = await _session(sid)
    assert done.status == InterviewStatus.COMPLETED and done.report["source"] == "fallback"
    assert done.report["integrity"]["total"] == 2


async def test_a_canceled_session_is_left_alone(app_client, monkeypatch):
    _, (sid,) = await _seed({"type": "screening", "mode": "ai_led",
                             "status": InterviewStatus.CANCELED})
    ai = FakeAi()
    monkeypatch.setattr(report_client, "session_report", ai)
    await post_session.run(sid, notify=Notes())
    assert ai.bodies == [] and (await _session(sid)).report is None


async def test_an_oa_keeps_its_automatic_score_when_the_ai_is_unavailable(app_client, monkeypatch):
    result = {"quiz": {"correct": 3, "total": 4}, "coding": [], "score": 75}
    _, (sid,) = await _seed({"type": "oa", "mode": "proctored", "status": InterviewStatus.EVALUATING,
                             "oa_state": {"result": result, "answers": {}}})
    ai = FakeAi(error=httpx.ReadTimeout("slow"))
    monkeypatch.setattr(report_client, "session_report", ai)
    await post_session.run(sid, notify=Notes())
    assert ai.bodies[0]["oa"]["result"] == result
    report = (await _session(sid)).report
    assert (report["score"], report["verdict_hint"], report["oa"]) == (75, "pass", result)


async def test_human_led_sessions_build_their_transcript_first(app_client, monkeypatch):
    _, (tech, screen) = await _seed(
        {"type": "technical", "mode": "human_led", "interviewer_notes": " Strong on graphs ",
         "notepad": {"text": "def f(): pass", "problem": {"title": "Two sum", "statement": "..."}}},
        {"type": "screening", "mode": "human_led", "snapshot": SNAPSHOT,
         "transcript": [{"speaker": "candidate", "name": "An", "t": 50.0, "text": "Xin chào"}]},
    )
    built = []

    async def build(session_id):
        built.append(session_id)
        return [{"speaker": "interviewer", "name": "Minh", "t": 10.0, "text": "Hello"}]

    monkeypatch.setattr(transcript_service, "build", build)
    ai = FakeAi()
    monkeypatch.setattr(report_client, "session_report", ai)
    await post_session.run(tech, notify=Notes())
    await post_session.run(screen, notify=Notes())

    assert built == [tech, screen]
    technical, screening = ai.bodies
    assert technical["transcript"] == [
        {"speaker": "interviewer", "name": "Minh", "text": "Hello", "start_s": 0.0}]
    assert technical["notes"] == "Strong on graphs" and technical["notepad"]["text"] == "def f(): pass"
    assert "questions" not in technical and "qa" not in technical
    assert screening["questions"] == ["Q1?", "Q2?", "Q3?"]
    assert screening["transcript"][0]["text"] == "Xin chào"  # the stored transcript wins
    assert (await _session(tech)).status == InterviewStatus.COMPLETED


async def _wait_completed(sid, tries: int = 100) -> InterviewSession:
    for _ in range(tries):
        session = await _session(sid)
        if session.status == InterviewStatus.COMPLETED:
            return session
        await asyncio.sleep(0.05)
    pytest.fail(f"session {sid} never completed")


async def test_the_end_route_runs_the_post_session_job_for_that_session(app_client, monkeypatch):
    _, oa_id, sid = await _ai_led_case()
    ai = FakeAi()
    monkeypatch.setattr(report_client, "session_report", ai)
    # The end route (live slice) is PARTICIPANT_OR_STAFF, a guard the test
    # client does not override: end it as the owning HR user.
    resp = await app_client.post(f"/api/v1/sessions/{sid}/end",
                                 headers={"Authorization": f"Bearer {app_client.hr_token}"})
    assert resp.status_code == 200 and resp.json()["status"] == "evaluating"
    done = await _wait_completed(sid)
    assert done.report["version"] == 2 and done.report["integrity"]["total"] == 2
    [body] = ai.bodies
    assert body["integrity"]["counts"] == {"tab_switch": 2}  # not the OA's three
    assert (await _session(oa_id)).status == InterviewStatus.IN_PROGRESS  # untouched


async def test_the_rollup_route_summarises_every_phase(app_client, monkeypatch):
    case_id, (oa, _screen, _tech) = await _seed(
        {"type": "oa", "mode": "proctored", "status": InterviewStatus.COMPLETED,
         "report": {"version": 2, "score": 70, "summary": "OA ok"},
         "hr_evaluation": "Good test", "hr_decision": "pass"},
        {"type": "screening", "mode": "ai_led", "status": InterviewStatus.COMPLETED,
         "report": {"overall_score": 4.0, "max_score": 5.0, "summary": "v1 report"}},
        {"type": "technical", "mode": "human_led", "status": InterviewStatus.SCHEDULED},
    )
    await _add(_event(case_id, oa, "tab_switch", 10), _event(case_id, oa, "tab_switch", 20))
    rollup = FakeAi({"summary": "Solid overall.", "recommendation": "hire",
                     "risks": ["Interview not done"], "integrity_overview": "2 moments flagged.",
                     "source": "ai"})
    monkeypatch.setattr(report_client, "rollup_report", rollup)

    resp = await app_client.post(f"/api/v1/interviews/{case_id}/rollup")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["summary"], body["recommendation"], body["source"]) == ("Solid overall.", "hire", "ai")
    assert body["generated_at"]
    [sent] = rollup.bodies
    assert (sent["candidate"], sent["position"], sent["language"]) == ("An", "Backend", "vi")
    assert [(p["type"], p["score"], p["status"]) for p in sent["phases"]] == [
        ("oa", 70, "completed"), ("screening", 80, "completed"), ("technical", None, "scheduled")]
    assert (sent["phases"][0]["hr_decision"], sent["phases"][0]["hr_evaluation"]) == ("pass", "Good test")
    assert sent["phases"][0]["integrity"] == {"total": 2, "counts": {"tab_switch": 2}}
    async with SessionLocal() as db:
        stored = (await db.scalars(select(Interview.rollup_report).where(Interview.id == case_id))).one()
    assert stored == body

    monkeypatch.setattr(report_client, "rollup_report", FakeAi(error=httpx.ConnectError("down")))
    fallback = (await app_client.post(f"/api/v1/interviews/{case_id}/rollup")).json()
    assert (fallback["recommendation"], fallback["source"]) == ("hold", "fallback")
    assert fallback["summary"] == "AI evaluation unavailable."
    assert fallback["integrity_overview"].startswith("2 moments flagged for review across the phases")
