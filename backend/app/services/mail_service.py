"""Best-effort interview-invite emails over SMTP.

When an interview is created (or the invite is resent) and the candidate's
address is known, send the meeting link and the scheduled date/time by
email; the interviewers HR invited to a session get its interviewer link
(SOW-13 P2). Mail is a convenience, never a requirement: SMTP may be entirely
unconfigured (every invite is then skipped and logged), and no sending
error is ever allowed to fail the API call that triggered it.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import make_msgid

import aiosmtplib

from app.common.language import normalize_language
from app.config import settings
from app.models.interview import Interview
from app.models.session import InterviewSession

logger = logging.getLogger(__name__)

# The team and the candidates are in Vietnam; scheduled_at is stored in UTC.
_INVITE_TZ = timezone(timedelta(hours=7), name="ICT")

# SMTP is a side concern — never let a slow server stall the API.
_SMTP_TIMEOUT_SECONDS = 10


@dataclass(slots=True)
class InviteMailResult:
    """Outcome of one invite attempt; ``reason`` is machine-readable."""

    sent: bool
    reason: str | None = None


def is_configured() -> bool:
    """True when an SMTP host and a From address are both set."""
    return bool(settings.smtp_host.strip() and settings.mail_from.strip())


def _format_slot(scheduled_at: datetime) -> str:
    """Render the slot in Vietnam time, e.g. '14:30, 24/10/2026 (GMT+7)'."""
    if scheduled_at.tzinfo is None:
        scheduled_at = scheduled_at.replace(tzinfo=timezone.utc)
    return scheduled_at.astimezone(_INVITE_TZ).strftime("%H:%M, %d/%m/%Y (GMT+7)")


def _build_invite(interview: Interview) -> EmailMessage:
    """Compose the plain-text invitation in the interview's language."""
    url = interview.meeting_url or ""
    slot = _format_slot(interview.scheduled_at) if interview.scheduled_at else None
    position = (interview.position or "").strip()

    if normalize_language(interview.language) == "vi":
        fallback_name = "Ứng viên"
        position_clause = f" cho vị trí {position}" if position else ""
        subject = f"Thư mời phỏng vấn{position_clause} — VoxHire"
        when_label, when_line = "Thời gian", slot or "(sẽ được thông báo sau)"
        body = (
            f"Chào {interview.candidate_name or fallback_name},\n"
            "\n"
            f"Bạn có một buổi phỏng vấn trực tuyến trên VoxHire{position_clause}.\n"
            "\n"
            f"  {when_label}: {when_line}\n"
            f"  Link tham gia: {url}\n"
            "\n"
            "Vui lòng bấm vào link đúng giờ hẹn. Không cần cài đặt thêm — link mở\n"
            "trình duyệt và kết nối micro của bạn.\n"
            "\n"
            "Trân trọng,\n"
            "VoxHire\n"
        )
    else:
        fallback_name = "candidate"
        position_clause = f" for the {position} role" if position else ""
        subject = f"Interview invitation{position_clause} — VoxHire"
        when_label, when_line = "When", slot or "(to be announced)"
        body = (
            f"Hello {interview.candidate_name or fallback_name},\n"
            "\n"
            f"You have an online interview on VoxHire{position_clause}.\n"
            "\n"
            f"  {when_label}: {when_line}\n"
            f"  Join link: {url}\n"
            "\n"
            "Please open the link at the scheduled time. Nothing to install — the\n"
            "link opens in your browser and connects your microphone.\n"
            "\n"
            "Best regards,\n"
            "VoxHire\n"
        )

    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = interview.candidate_email
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain="voxhire.local")
    message.set_content(body)
    return message


async def send_interview_invite(interview: Interview) -> InviteMailResult:
    """Email the meeting link + slot to the candidate. Never raises.

    Skips with a machine-readable reason when the candidate has no address
    or SMTP is not configured; a sending failure is logged and swallowed.
    """
    if not interview.candidate_email:
        logger.info(
            "invite email skipped: interview %s has no candidate email",
            interview.id,
        )
        return InviteMailResult(False, "no_candidate_email")
    if not is_configured():
        logger.info("invite email skipped: SMTP not configured")
        return InviteMailResult(False, "smtp_not_configured")

    message = _build_invite(interview)
    # Port 465 speaks implicit TLS; everything else (587/25) uses STARTTLS.
    use_tls = settings.smtp_port == 465
    try:
        await aiosmtplib.send(
            message,
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_user or None,
            password=settings.smtp_password or None,
            use_tls=use_tls,
            start_tls=settings.smtp_starttls and not use_tls,
            timeout=_SMTP_TIMEOUT_SECONDS,
        )
    except Exception:  # noqa: BLE001 — mail is best-effort, never fatal
        logger.warning("invite email failed for interview %s", interview.id, exc_info=True)
        return InviteMailResult(False, "send_failed")

    logger.info(
        "invite email sent to %s for interview %s",
        interview.candidate_email,
        interview.id,
    )
    return InviteMailResult(True)


# ----- interviewer invites (SOW-13 P2) --------------------------------------

# The round as the interviewer reads it: what it is and what they do in it.
_ROUND_LABELS = {
    "en": {
        ("oa", "proctored"): "Online assessment",
        ("screening", "ai_led"): "Screening: the AI asks the questions, you observe",
        ("screening", "human_led"): "Screening: you lead the interview",
        ("technical", "human_led"): "Technical interview: you lead the interview",
    },
    "vi": {
        ("oa", "proctored"): "Bài kiểm tra trực tuyến",
        ("screening", "ai_led"): "Vòng sàng lọc: AI đặt câu hỏi, bạn theo dõi",
        ("screening", "human_led"): "Vòng sàng lọc: bạn trực tiếp phỏng vấn",
        ("technical", "human_led"): "Phỏng vấn kỹ thuật: bạn trực tiếp phỏng vấn",
    },
}


def _build_interviewer_invite(
    interview: Interview, session: InterviewSession, *, to: str, url: str
) -> EmailMessage:
    """Compose the plain-text interviewer invitation in the case's language."""
    language = normalize_language(interview.language)
    slot = _format_slot(session.scheduled_at) if session.scheduled_at else None
    position = (interview.position or "").strip()
    round_label = _ROUND_LABELS[language].get(
        (str(session.type), str(session.mode)), str(session.type)
    )

    if language == "vi":
        candidate = interview.candidate_name or "ứng viên"
        position_clause = f" cho vị trí {position}" if position else ""
        subject = f"Mời phỏng vấn ứng viên {candidate}{position_clause} — VoxHire"
        body = (
            "Chào bạn,\n"
            "\n"
            f"Bạn được mời phỏng vấn ứng viên {candidate}{position_clause} trên VoxHire.\n"
            "\n"
            f"  Vòng: {round_label}\n"
            f"  Thời gian: {slot or '(sẽ được thông báo sau)'}\n"
            f"  Link cho người phỏng vấn: {url}\n"
            "\n"
            "Vui lòng mở link đúng giờ hẹn và nhập tên của bạn để tham gia.\n"
            "Link này chỉ dành cho người phỏng vấn — không gửi cho ứng viên.\n"
            "\n"
            "Trân trọng,\n"
            "VoxHire\n"
        )
    else:
        candidate = interview.candidate_name or "the candidate"
        position_clause = f" for the {position} role" if position else ""
        subject = f"Interviewer invitation: {candidate}{position_clause} — VoxHire"
        body = (
            "Hello,\n"
            "\n"
            f"You are invited to interview {candidate}{position_clause} on VoxHire.\n"
            "\n"
            f"  Round: {round_label}\n"
            f"  When: {slot or '(to be announced)'}\n"
            f"  Interviewer link: {url}\n"
            "\n"
            "Please open the link at the scheduled time and enter your name to join.\n"
            "The link is for interviewers only — do not share it with the candidate.\n"
            "\n"
            "Best regards,\n"
            "VoxHire\n"
        )

    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = to
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain="voxhire.local")
    message.set_content(body)
    return message


async def _deliver(message: EmailMessage) -> bool:
    """Send one message over SMTP; False (logged) on any failure. Never raises."""
    use_tls = settings.smtp_port == 465
    try:
        await aiosmtplib.send(
            message,
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_user or None,
            password=settings.smtp_password or None,
            use_tls=use_tls,
            start_tls=settings.smtp_starttls and not use_tls,
            timeout=_SMTP_TIMEOUT_SECONDS,
        )
    except Exception:  # mail is best-effort, never fatal
        logger.warning("email to %s failed", message["To"], exc_info=True)
        return False
    return True


async def send_interviewer_invite(
    interview: Interview, session: InterviewSession, *, to: str, url: str
) -> InviteMailResult:
    """Email one interviewer the session's interviewer link + slot. Never raises.

    ``url`` is the interviewer link (people_service.interviewer_url). Skips
    with a machine-readable reason when there is no address or SMTP is not
    configured; a sending failure is logged and swallowed.
    """
    if not to:
        return InviteMailResult(False, "no_email")
    if not is_configured():
        logger.info("interviewer invite skipped: SMTP not configured")
        return InviteMailResult(False, "smtp_not_configured")
    message = _build_interviewer_invite(interview, session, to=to, url=url)
    if not await _deliver(message):
        return InviteMailResult(False, "send_failed")
    logger.info("interviewer invite sent to %s for session %s", to, session.id)
    return InviteMailResult(True)
