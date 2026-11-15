"""Interview (case) → first session proxies (SOW-01, task 2.4)."""

from app.common.enums import InterviewStatus
from app.models.interview import LIVE_FIELDS, Interview
from app.models.session import InterviewSession


def test_new_interview_gets_a_first_session_with_its_own_id():
    iv = Interview(jd_text="JD", status=InterviewStatus.DRAFT)
    [first] = iv.sessions
    assert first.id == iv.id and first.order == 1
    assert (first.type, first.mode) == ("screening", "ai_led")
    assert first.status == InterviewStatus.DRAFT


def test_live_fields_read_and_write_the_first_session():
    iv = Interview(jd_text="JD")
    iv.room_name = "room-1"
    iv.current_code = "print(1)"
    iv.report = {"score": 3}
    s = iv.primary_session
    assert (s.room_name, s.current_code, s.report) == ("room-1", "print(1)", {"score": 3})
    s.status = InterviewStatus.IN_PROGRESS
    assert iv.status == InterviewStatus.IN_PROGRESS


def test_only_one_first_session_is_created():
    iv = Interview(jd_text="JD")
    iv.room_name = "a"
    iv.meeting_url = "b"
    assert len(iv.sessions) == 1


def test_every_live_field_is_a_session_column():
    columns = set(InterviewSession.__table__.columns.keys())
    assert set(LIVE_FIELDS) <= columns
    assert not set(LIVE_FIELDS) & set(Interview.__table__.columns.keys())
