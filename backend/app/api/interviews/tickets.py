"""Support tickets of one session (SOW-05, task 5.1): the candidate's "Báo lỗi".

Mounted again under ``/sessions/{id}/tickets`` (see ``__init__``).
"""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import STAFF_ONLY, Principal, interview_access
from app.api.interviews._shared import _get_or_404, _notify_event
from app.databases.session import get_session
from app.models.ticket import SupportTicket
from app.schemas.ticket import TicketCreate, TicketOut
from app.services import ticket_service

router = APIRouter(prefix="/interviews", tags=["interviews"])

_RAISED_BY = {"candidate": "candidate", "hr": "interviewer", "service": "system"}


@router.post(
    "/{interview_id}/tickets",
    response_model=TicketOut,
    status_code=status.HTTP_201_CREATED,
    summary="Report a problem in a session (candidate, interviewer or system)",
)
async def raise_ticket(
    interview_id: UUID,
    req: TicketCreate,
    principal: Principal = Depends(interview_access(candidate=True)),
    session: AsyncSession = Depends(get_session),
) -> TicketOut:
    interview = await _get_or_404(session, interview_id)
    ticket = await ticket_service.create(
        session, interview, raised_by=_RAISED_BY[principal.kind], category=req.category,
        message=req.message, diagnostics=req.diagnostics, phase_id=req.phase_id,
    )
    await session.commit()
    await _notify_event(str(interview.id), "ticket_raised")  # HR's live view
    await ticket_service.tell_orchestrator(interview, ticket)  # a blocking one pauses the session
    return TicketOut.model_validate(ticket)


@router.get(
    "/{interview_id}/tickets",
    response_model=list[TicketOut],
    dependencies=[STAFF_ONLY],
    summary="The session's tickets, newest first",
)
async def list_tickets(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> list[TicketOut]:
    interview = await _get_or_404(session, interview_id)
    rows = (await session.scalars(
        select(SupportTicket)
        .where(SupportTicket.session_id == interview.active_session.id)
        .order_by(SupportTicket.created_at.desc())
    )).all()
    return [TicketOut.model_validate(t) for t in rows]
