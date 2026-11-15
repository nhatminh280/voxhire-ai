"""HR's ticket inbox (SOW-05, tasks 5.1 / 5.3): open tickets of the HR's cases, resolve them.

Resolving a blocking ticket resumes its paused session (the current question
is read again); the AI never decides a ticket.
"""

import logging
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.api.interviews._shared import _notify_event
from app.databases.session import get_session
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.models.ticket import SupportTicket
from app.models.user import User
from app.schemas.ticket import TicketOut, TicketUpdate
from app.services import orchestrator_client
from app.services.session_service import resolve_interview

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tickets", tags=["tickets"])


def _out(t: SupportTicket, candidate_name: str | None, session_type: str | None) -> TicketOut:
    out = TicketOut.model_validate(t)
    out.candidate_name, out.session_type = candidate_name, session_type
    return out


@router.get("", response_model=list[TicketOut], summary="Tickets of my cases (default: not resolved)")
async def inbox(
    ticket_status: Literal["open", "acknowledged", "resolved", "unresolved", "all"] = Query(
        "unresolved", alias="status"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[TicketOut]:
    query = (
        select(SupportTicket, Interview.candidate_name, InterviewSession.type)
        .join(Interview, Interview.id == SupportTicket.interview_id)
        .join(InterviewSession, InterviewSession.id == SupportTicket.session_id)
        .where(Interview.created_by == user.id)
        .order_by(SupportTicket.created_at.desc())
        .limit(200)
    )
    if ticket_status == "unresolved":
        query = query.where(SupportTicket.status != "resolved")
    elif ticket_status != "all":
        query = query.where(SupportTicket.status == ticket_status)
    rows = (await session.execute(query)).all()
    return [_out(t, name, kind) for t, name, kind in rows]


@router.patch("/{ticket_id}", response_model=TicketOut, summary="Acknowledge or resolve a ticket")
async def update(
    ticket_id: UUID,
    req: TicketUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> TicketOut:
    ticket = await session.get(SupportTicket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    interview = await resolve_interview(session, ticket.session_id)
    if interview is None or interview.created_by != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Only the HR user who owns this interview may do this")
    if ticket.status == "resolved":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already resolved")
    ticket.status = req.status
    if req.status == "resolved":
        ticket.resolution = {"note": req.note, "action": req.action}
        ticket.resolved_by, ticket.resolved_at = user.id, datetime.now(UTC)
    await session.commit()
    await _notify_event(str(interview.id), "ticket_updated")
    if req.status == "resolved" and ticket.blocking:
        await _resume(interview)
    return _out(ticket, interview.candidate_name, interview.active_session.type)


async def _resume(interview: Interview) -> None:
    """HR resolved a blocking ticket: the paused session continues (best-effort)."""
    if not orchestrator_client.enabled_for(interview):
        return
    try:
        view = await orchestrator_client.resume_now(interview, "hr")
    except httpx.HTTPError as exc:
        logger.warning("resume after ticket for %s failed: %r", interview.active_session.id, exc)
        return
    if view.get("rejected"):  # not paused (the candidate already continued): fine
        logger.info("resume after ticket not needed: %s", view["rejected"][0])
