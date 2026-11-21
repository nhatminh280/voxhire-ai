"""Mail templates (Jinja2, one file per event + language) and .ics invites (SOW-02 §2.5)."""
import logging
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from . import config

log = logging.getLogger("mail")
_env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates" / "mail"),
                   undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True)


def render(event: str, lang: str, **ctx) -> tuple[str, str]:
    """→ (subject, body). First line of a template is 'Subject: …'."""
    lang = lang if lang in ("en", "vi") else "en"
    ctx.setdefault("company", config.COMPANY_NAME)
    text = _env.get_template(f"{event}.{lang}.txt").render(**ctx)
    first, _, body = text.partition("\n")
    return first.removeprefix("Subject:").strip(), body.strip() + "\n"


def local_time(dt: datetime | None) -> str:
    if not dt:
        return "—"
    return dt.astimezone(ZoneInfo(config.TZ_DISPLAY)).strftime("%a %d %b %Y, %H:%M (%Z)")


def ics(uid: str, seq: int, start: datetime, minutes: int, summary: str, description: str,
        attendees: list[str], method: str = "REQUEST") -> str:
    fmt = "%Y%m%dT%H%M%SZ"
    s = start.astimezone(timezone.utc)
    e = s + timedelta(minutes=minutes)
    org = config.MAIL_FROM.split("<")[-1].rstrip(">")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//VoxHire//POC//EN", f"METHOD:{method}",
             "BEGIN:VEVENT", f"UID:{uid}@voxhire", f"SEQUENCE:{seq}",
             f"DTSTAMP:{datetime.now(timezone.utc).strftime(fmt)}",
             f"DTSTART:{s.strftime(fmt)}", f"DTEND:{e.strftime(fmt)}",
             f"SUMMARY:{summary}", "DESCRIPTION:" + description.replace("\n", "\\n"),
             f"ORGANIZER;CN={config.COMPANY_NAME} HR:mailto:{org}"]
    lines += [f"ATTENDEE;RSVP=TRUE:mailto:{a}" for a in attendees if a]
    lines += [f"STATUS:{'CANCELLED' if method == 'CANCEL' else 'CONFIRMED'}", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


def send(to: str | None, subject: str, body: str, ics_text: str | None = None,
         ics_method: str = "REQUEST") -> str:
    """→ delivery status string: 'sent' | 'failed: …' | 'skipped: …'."""
    if not to:
        return "skipped: no address"
    if not config.SMTP_HOST:
        log.info("SMTP off; would send %r to %s", subject, to)
        return "skipped: SMTP off"
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = config.MAIL_FROM, to, subject
    msg.set_content(body)
    html = "<div style='font-family:sans-serif;white-space:pre-wrap'>" + (
        body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")) + "</div>"
    msg.add_alternative(html, subtype="html")
    if ics_text:
        msg.add_attachment(ics_text.encode(), maintype="text", subtype="calendar",
                           filename="invite.ics", params={"method": ics_method})
    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as s:
            s.send_message(msg)
        return "sent"
    except Exception as e:  # noqa: BLE001 — status is shown to HR
        log.warning("mail to %s failed: %s", to, e)
        return f"failed: {e}"[:250]
