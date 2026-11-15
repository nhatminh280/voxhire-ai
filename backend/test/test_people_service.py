"""People slice helpers (SOW-13 §5.1, §5.6) — no database needed.

Normalising the candidate's contact (B1), names at join, the report brief of
the overview, links, the interviewer's LiveKit grant (D19), the interviewer
invite mail (P2) and the option-A split guard (P1).
"""

import uuid
from datetime import UTC, datetime

import pytest
from app.common.enums import InterviewStatus, SessionMode, SessionType
from app.config import settings
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.services import case_pipeline, mail_service, people_service
from app.services.auth_service import decode_interviewer_token
from jose import jwt

_SLOT = datetime(2026, 10, 24, 7, 30, tzinfo=UTC)  # 14:30 in Vietnam


@pytest.mark.parametrize(("raw", "expected"), [
    ("0912 345 678", "0912345678"),
    ("+84 912-345-678", "0912345678"),
    ("84912345678", "0912345678"),
    ("+84 (0) 912 345 678", "0912345678"),
    ("+1 650 555 1234", "16505551234"),
    ("8491234", "8491234"),  # too short to be international: left alone
    ("call me", None),
    ("", None),
    (None, None),
])
def test_phones_are_kept_as_national_digits(raw, expected):
    assert people_service.normalize_phone(raw) == expected


def test_a_whole_phone_has_9_to_15_digits():
    assert people_service.parse_phone("+84 912 345 678") == "0912345678"
    for bad in ("0912 34", "1" * 16, "no digits"):
        with pytest.raises(ValueError):
            people_service.parse_phone(bad)


def test_emails_are_lower_cased_and_trimmed():
    assert people_service.normalize_email("  Ana.Tran@Example.COM ") == "ana.tran@example.com"
    assert people_service.normalize_email("   ") is None
    assert people_service.parse_email(" Ana.Tran@Example.COM") == "ana.tran@example.com"
    for bad in ("not-an-email", "a@b", "x@foo.test", ""):
        with pytest.raises(ValueError):
            people_service.parse_email(bad)


def test_the_join_name_is_trimmed_and_bounded():
    assert people_service.join_name("  Dana   Le ", None) == "Dana Le"
    assert people_service.join_name("", "HR Lan") == "HR Lan"  # the owner's login
    assert people_service.join_name(None, "x" * 80) == "x" * 60
    for raw in (None, "   ", "x" * 61):
        with pytest.raises(ValueError):
            people_service.join_name(raw, None)


def test_the_report_brief_reads_v2_or_falls_back_to_v1():
    v2 = {"version": 2, "score": 81, "overall_score": 81, "verdict_hint": "pass",
          "summary": "Good.", "items": []}
    assert people_service.report_brief(v2) == {
        "version": 2, "score": 81, "verdict_hint": "pass", "summary": "Good."}
    assert people_service.report_brief({"overall_score": 4.2, "summary": "Old"}) == {
        "version": 1, "score": 4.2, "verdict_hint": None, "summary": "Old"}
    assert people_service.report_brief({"overall_score": None, "summary": {"x": 1}}) is None
    assert people_service.report_brief(None) is None and people_service.report_brief({}) is None


def _session(kind=SessionType.SCREENING, mode=SessionMode.AI_LED, **values) -> InterviewSession:
    base = {"id": uuid.uuid4(), "interview_id": uuid.uuid4(), "order": 2, "type": kind,
            "mode": mode, "status": InterviewStatus.SCHEDULED, "scheduled_at": _SLOT,
            "meeting_url": "http://localhost:5173/interview/x?t=c"}
    return InterviewSession(**{**base, **values})


def test_the_interviewer_link_exists_for_approved_interviewed_sessions():
    screening = _session()
    url = people_service.interviewer_url(screening)
    assert url.startswith(f"{settings.frontend_url.rstrip('/')}/join/{screening.id}?t=")
    assert decode_interviewer_token(url.split("?t=")[1]) == str(screening.id)
    assert people_service.links(screening)["candidate_url"] == screening.meeting_url
    assert people_service.interviewer_url(_session(meeting_url=None)) is None  # not approved
    oa = _session(SessionType.OA, SessionMode.PROCTORED)
    assert people_service.interviewer_url(oa) is None
    assert people_service.links(_session(meeting_url=None)) == {
        "candidate_url": None, "interviewer_url": None}


def test_the_phases_are_the_first_session_of_each_type():
    oa = _session(SessionType.OA, SessionMode.PROCTORED, order=1)
    tech_late = _session(SessionType.TECHNICAL, SessionMode.HUMAN_LED, order=4)
    tech = _session(SessionType.TECHNICAL, SessionMode.HUMAN_LED, order=3)
    assert people_service.phase_sessions([tech_late, tech, oa]) == [oa, None, tech]


def test_the_livekit_grant_follows_the_mode():
    def video(mode):
        token = people_service.interviewer_livekit_token("room-1", "iv-0011aabb", "Dana", mode)
        claims = jwt.get_unverified_claims(token)
        assert (claims["sub"], claims["name"]) == ("iv-0011aabb", "Dana")
        return claims["video"]

    human = video("human_led")
    assert human["canPublish"] and human["canPublishData"] and not human.get("hidden")
    assert human["canPublishSources"] == ["CAMERA", "MICROPHONE"]
    for mode in ("ai_led", "proctored"):
        hidden = video(mode)
        assert hidden["hidden"] and not hidden["canPublish"] and not hidden["canPublishData"]
        assert hidden["canSubscribe"]


# ----- the interviewer invite (P2) ---------------------------------------------


def _case(language="en", **overrides) -> Interview:
    base = {"id": uuid.uuid4(), "candidate_name": "Nguyen Van A",
            "position": "Backend Engineer", "jd_text": "JD", "language": language}
    return Interview(**{**base, **overrides})


def test_the_interviewer_invite_names_the_candidate_round_time_and_link():
    session = _session(SessionType.TECHNICAL, SessionMode.HUMAN_LED)
    msg = mail_service._build_interviewer_invite(
        _case(), session, to="dana@example.com", url="http://x/join/1?t=abc")
    body = msg.get_content()
    assert msg["To"] == "dana@example.com"
    assert "Nguyen Van A" in msg["Subject"] and "Backend Engineer" in msg["Subject"]
    assert "Technical interview: you lead the interview" in body
    assert "14:30, 24/10/2026 (GMT+7)" in body and "http://x/join/1?t=abc" in body


def test_the_interviewer_invite_is_in_vietnamese_for_a_vietnamese_case():
    session = _session(scheduled_at=None)
    msg = mail_service._build_interviewer_invite(
        _case("vi"), session, to="lan@example.com", url="http://x/join/2?t=z")
    body = msg.get_content()
    assert msg["Subject"].startswith("Mời phỏng vấn ứng viên Nguyen Van A")
    assert "Vòng sàng lọc: AI đặt câu hỏi, bạn theo dõi" in body
    assert "(sẽ được thông báo sau)" in body and "http://x/join/2?t=z" in body


async def test_the_interviewer_invite_is_best_effort(monkeypatch):
    session = _session()
    monkeypatch.setattr(settings, "smtp_host", "")
    skipped = await mail_service.send_interviewer_invite(_case(), session, to="a@x.com", url="u")
    assert (skipped.sent, skipped.reason) == (False, "smtp_not_configured")

    monkeypatch.setattr(settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings, "mail_from", "VoxHire <noreply@voxhire.test>")
    no_address = await mail_service.send_interviewer_invite(_case(), session, to="", url="u")
    assert no_address.reason == "no_email"

    sent = []

    async def fake_send(message, **kwargs):
        sent.append((message["To"], kwargs["hostname"]))

    monkeypatch.setattr(mail_service.aiosmtplib, "send", fake_send)
    ok = await mail_service.send_interviewer_invite(_case(), session, to="a@x.com", url="u")
    assert ok.sent is True and sent == [("a@x.com", "smtp.test")]

    async def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(mail_service.aiosmtplib, "send", boom)
    failed = await mail_service.send_interviewer_invite(_case(), session, to="a@x.com", url="u")
    assert (failed.sent, failed.reason) == (False, "send_failed")


# ----- what an approval waits for; the mode switch -------------------------------


def _phases(*refs: dict) -> dict:
    return {"phases": [{"id": f"p{i}", "kind": "qa", "refs": r} for i, r in enumerate(refs)]}


def test_only_the_old_flow_reads_the_case_plan():
    assert not people_service.reads_case_plan(_session(SessionType.OA, SessionMode.PROCTORED))
    assert not people_service.reads_case_plan(_session(SessionType.TECHNICAL, SessionMode.HUMAN_LED))
    assert not people_service.reads_case_plan(_session(structure=_phases({"question_set": "q@1"})))
    assert people_service.reads_case_plan(_session(structure=None))  # split from the plan
    assert people_service.reads_case_plan(_session(structure=_phases(
        {"question_set": "q@1"}, {"from_case": "plan_questions", "plan_phase": "x"})))
    assert people_service.reads_case_plan(_session(structure=_phases({})))


def test_a_screening_switches_mode_until_it_is_scheduled():
    draft = _session(status=InterviewStatus.DRAFT, meeting_url=None)
    people_service.change_mode(draft, "human_led")
    assert draft.mode == "human_led"
    with pytest.raises(people_service.ModeError):
        people_service.change_mode(_session(), "human_led")  # scheduled, has its link
    with pytest.raises(people_service.ModeError):
        people_service.change_mode(
            _session(SessionType.TECHNICAL, SessionMode.HUMAN_LED, status=InterviewStatus.DRAFT,
                     meeting_url=None), "ai_led")
    timed = _session(mode=SessionMode.HUMAN_LED, status=InterviewStatus.DRAFT, meeting_url=None,
                     structure={"phases": [{"id": "talk", "kind": "qa", "minutes": 10}]})
    with pytest.raises(ValueError, match="talk"):
        people_service.change_mode(timed, "ai_led")
    with pytest.raises(ValueError):
        people_service.change_mode(
            _session(status=InterviewStatus.DRAFT, meeting_url=None), "proctored")


# ----- the option-A split guard (P1) ---------------------------------------------


def test_a_case_with_an_oa_is_never_split():
    plan = {"phases": [{"id": "p1", "kind": "qa", "questions": [{"text": "Why?"}]}]}
    case = Interview(id=uuid.uuid4(), jd_text="JD", plan=plan, status=InterviewStatus.SCHEDULED)
    assert case_pipeline.needs_split(case)  # the old flow: first session, no structure
    case.primary_session.type = SessionType.OA
    case.primary_session.mode = SessionMode.PROCTORED
    assert not case_pipeline.needs_split(case)
    other = Interview(id=uuid.uuid4(), jd_text="JD", plan=plan, status=InterviewStatus.SCHEDULED)
    other.sessions.append(_session(SessionType.OA, SessionMode.PROCTORED, order=2,
                                   interview_id=other.id))
    assert not case_pipeline.needs_split(other)
