"""Mail service tests — invite rendering and best-effort sending.

No real SMTP is contacted: aiosmtplib.send is monkeypatched, and the
settings singleton is patched per test (monkeypatch restores it).
"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.config import settings
from app.models.interview import Interview
from app.services import mail_service

# 07:30 UTC == 14:30 Vietnam time (GMT+7) on the same day.
_SLOT_UTC = datetime(2026, 10, 24, 7, 30, tzinfo=timezone.utc)


def _interview(**overrides) -> Interview:
    """A minimal interview-shaped object for invite rendering."""
    base = dict(
        id=uuid4(),
        candidate_name="Nguyen Van A",
        candidate_email="candidate@example.com",
        position="Backend Engineer",
        jd_text="JD",
        language="vi",
        meeting_url="http://localhost:5173/interview/abc",
        room_name="interview-abc",
        scheduled_at=_SLOT_UTC,
    )
    base.update(overrides)
    return Interview(**base)


def _configure_smtp(monkeypatch, *, port=587):
    monkeypatch.setattr(settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings, "smtp_port", port)
    monkeypatch.setattr(settings, "smtp_user", "user")
    monkeypatch.setattr(settings, "smtp_password", "secret")
    monkeypatch.setattr(settings, "smtp_starttls", True)
    monkeypatch.setattr(settings, "mail_from", "VoxHire <noreply@voxhire.test>")


def test_format_slot_converts_utc_to_vietnam_time():
    assert mail_service._format_slot(_SLOT_UTC) == "14:30, 24/10/2026 (GMT+7)"


def test_format_slot_assumes_naive_datetimes_are_utc():
    naive = datetime(2026, 10, 24, 7, 30)
    assert mail_service._format_slot(naive) == "14:30, 24/10/2026 (GMT+7)"


def test_build_invite_vietnamese(monkeypatch):
    monkeypatch.setattr(settings, "mail_from", "VoxHire <noreply@voxhire.test>")
    msg = mail_service._build_invite(_interview(language="vi"))

    assert msg["From"] == "VoxHire <noreply@voxhire.test>"
    assert msg["To"] == "candidate@example.com"
    assert msg["Subject"] == "Thư mời phỏng vấn cho vị trí Backend Engineer — VoxHire"
    body = msg.get_content()
    assert "Chào Nguyen Van A" in body
    assert "Thời gian: 14:30, 24/10/2026 (GMT+7)" in body
    assert "Link tham gia: http://localhost:5173/interview/abc" in body


def test_build_invite_english(monkeypatch):
    monkeypatch.setattr(settings, "mail_from", "VoxHire <noreply@voxhire.test>")
    msg = mail_service._build_invite(_interview(language="en"))

    assert msg["Subject"] == "Interview invitation for the Backend Engineer role — VoxHire"
    body = msg.get_content()
    assert "Hello Nguyen Van A" in body
    assert "When: 14:30, 24/10/2026 (GMT+7)" in body
    assert "Join link: http://localhost:5173/interview/abc" in body


def test_build_invite_without_position_or_name(monkeypatch):
    monkeypatch.setattr(settings, "mail_from", "VoxHire <noreply@voxhire.test>")
    msg = mail_service._build_invite(
        _interview(language="en", position=None, candidate_name=None)
    )

    assert msg["Subject"] == "Interview invitation — VoxHire"
    assert "Hello candidate" in msg.get_content()


async def test_send_skips_without_candidate_email():
    result = await mail_service.send_interview_invite(_interview(candidate_email=None))
    assert result.sent is False
    assert result.reason == "no_candidate_email"


async def test_send_skips_when_smtp_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "mail_from", "")
    result = await mail_service.send_interview_invite(_interview())
    assert result.sent is False
    assert result.reason == "smtp_not_configured"


@pytest.mark.asyncio
async def test_send_invites_over_smtp(monkeypatch):
    _configure_smtp(monkeypatch)
    sent = {}

    async def fake_send(message, **kwargs):
        sent["message"] = message
        sent["kwargs"] = kwargs
        return {}

    monkeypatch.setattr(mail_service.aiosmtplib, "send", fake_send)

    result = await mail_service.send_interview_invite(_interview())

    assert result.sent is True
    assert result.reason is None
    assert sent["kwargs"]["hostname"] == "smtp.test"
    assert sent["kwargs"]["port"] == 587
    assert sent["kwargs"]["username"] == "user"
    assert sent["kwargs"]["use_tls"] is False
    assert sent["kwargs"]["start_tls"] is True
    assert sent["message"]["To"] == "candidate@example.com"


@pytest.mark.asyncio
async def test_send_uses_implicit_tls_on_port_465(monkeypatch):
    _configure_smtp(monkeypatch, port=465)
    sent = {}

    async def fake_send(message, **kwargs):
        sent["kwargs"] = kwargs
        return {}

    monkeypatch.setattr(mail_service.aiosmtplib, "send", fake_send)

    result = await mail_service.send_interview_invite(_interview())

    assert result.sent is True
    assert sent["kwargs"]["use_tls"] is True
    assert sent["kwargs"]["start_tls"] is False


@pytest.mark.asyncio
async def test_send_failure_is_swallowed(monkeypatch):
    _configure_smtp(monkeypatch)

    async def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(mail_service.aiosmtplib, "send", boom)

    result = await mail_service.send_interview_invite(_interview())

    assert result.sent is False
    assert result.reason == "send_failed"
