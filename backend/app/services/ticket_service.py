"""Support tickets (SOW-05): candidate / interviewer tickets and system tickets.

- A candidate may raise at most ``MAX_CANDIDATE_TICKETS`` per session.
- audio / video / editor tickets are blocking: an Orchestrator-run session
  pauses (``ticket_raised``) until the candidate continues or HR resolves it.
- System tickets (task 5.2): when a session pauses for a failure (the backend
  relays ``ui:paused``), one open system ticket says why; it is resolved
  when the session resumes.
HR is told over the case's SSE stream (``ticket_raised`` / ``ticket_updated``).
"""

import logging
from datetime import UTC, datetime

import httpx
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.interview import Interview
from app.models.ticket import BLOCKING_CATEGORIES, SupportTicket
from app.services import orchestrator_client

logger = logging.getLogger(__name__)

MAX_CANDIDATE_TICKETS = 5
# FSM pause reasons that come from a candidate's own blocking ticket (no system ticket then).
_TICKET_PAUSE_MARK = "ticket "


async def create(
    db: AsyncSession,
    interview: Interview,
    *,
    raised_by: str,
    category: str,
    message: str = "",
    diagnostics: dict | None = None,
    phase_id: str | None = None,
) -> SupportTicket:
    """Store a ticket for the bound session (caller commits); 429 past the candidate limit."""
    sid = interview.active_session.id
    if raised_by == "candidate":
        count = await db.scalar(select(func.count()).select_from(SupportTicket).where(
            SupportTicket.session_id == sid, SupportTicket.raised_by == "candidate"))
        if (count or 0) >= MAX_CANDIDATE_TICKETS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"At most {MAX_CANDIDATE_TICKETS} reports per session",
            )
    ticket = SupportTicket(
        session_id=sid, interview_id=interview.id, raised_by=raised_by, category=category,
        message=message.strip(), diagnostics=diagnostics, phase_id=phase_id,
        blocking=raised_by != "system" and category in BLOCKING_CATEGORIES, status="open",
    )
    db.add(ticket)
    await db.flush()
    return ticket


async def tell_orchestrator(interview: Interview, ticket: SupportTicket) -> str | None:
    """Forward a candidate / interviewer ticket (a blocking one pauses the session).
    Best-effort: returns the Orchestrator's state, None when not run by it or unreachable."""
    if ticket.raised_by == "system" or not orchestrator_client.enabled_for(interview):
        return None
    event = {"type": "ticket_raised", "ticket_id": str(ticket.id), "category": ticket.category,
             "blocking": ticket.blocking}
    try:
        view = await orchestrator_client.send_event_now(interview, event)
    except httpx.HTTPError as exc:
        logger.warning("ticket %s not forwarded to the Orchestrator: %r", ticket.id, exc)
        return None
    return view.get("state")


def system_category(reason: str | None) -> str | None:
    """The system ticket a pause opens; None when a candidate's ticket caused it."""
    text = str(reason or "")
    if _TICKET_PAUSE_MARK in text:
        return None
    return "connection" if text == "connection" else "ai_not_responding"


async def open_system_ticket(db: AsyncSession, interview: Interview, reason: str | None
                             ) -> SupportTicket | None:
    """One open system ticket per session for a failure pause (caller commits)."""
    category = system_category(reason)
    if category is None:
        return None
    sid = interview.active_session.id
    existing = await db.scalar(select(SupportTicket).where(
        SupportTicket.session_id == sid, SupportTicket.raised_by == "system",
        SupportTicket.status != "resolved"))
    if existing is not None:
        return None
    return await create(db, interview, raised_by="system", category=category,
                        message=str(reason or "")[:1000], diagnostics={"pause_reason": reason})


async def resolve_system_tickets(db: AsyncSession, interview: Interview) -> int:
    """The session resumed: its open system tickets are resolved (caller commits)."""
    rows = (await db.scalars(select(SupportTicket).where(
        SupportTicket.session_id == interview.active_session.id,
        SupportTicket.raised_by == "system", SupportTicket.status != "resolved"))).all()
    for t in rows:
        t.status = "resolved"
        t.resolution = {"note": "the session resumed", "action": "none"}
        t.resolved_at = datetime.now(UTC)
    return len(rows)
