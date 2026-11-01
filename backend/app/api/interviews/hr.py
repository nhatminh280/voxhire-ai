"""HR-facing read routes: the interview list and detail. The upcoming HR
endpoints (draft review/refine/approve, observe & control) land here too."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_hr_or_service
from app.api.interviews._shared import _get_or_404
from app.common.enums import InterviewStatus
from app.config import settings
from app.databases.session import get_session
from app.models.interview import Interview
from app.models.user import User
from app.schemas.interview import InterviewDetail, InterviewSummary

router = APIRouter(prefix="/interviews", tags=["interviews"])


@router.get(
    "",
    response_model=list[InterviewSummary],
    summary="List interviews",
)
async def list_interviews(
    session: AsyncSession = Depends(get_session),
    caller: User | None = Depends(require_hr_or_service),
) -> list[Interview]:
    now = datetime.now(timezone.utc)
    expire_window = timedelta(minutes=settings.session_window_minutes)
    # Scheduled interviews expire session_window_minutes past their slot.
    await session.execute(
        update(Interview)
        .where(
            Interview.status == InterviewStatus.SCHEDULED,
            Interview.scheduled_at.isnot(None),
            Interview.scheduled_at + expire_window < now,
        )
        .values(status=InterviewStatus.CANCELED)
    )
    # Instant links (no scheduled_at) expire session_window_minutes past creation;
    # a row with no creation timestamp is expired outright rather than immortal.
    await session.execute(
        update(Interview)
        .where(
            Interview.status == InterviewStatus.SCHEDULED,
            Interview.scheduled_at.is_(None),
            or_(
                Interview.created_at.is_(None),
                Interview.created_at + expire_window < now,
            ),
        )
        .values(status=InterviewStatus.CANCELED)
    )
    await session.commit()

    stmt = select(Interview).order_by(Interview.created_at.desc())
    # Service-key callers (ai-services) see all interviews; HR users see only their own.
    if caller is not None:
        stmt = stmt.where(Interview.created_by == caller.id)
    result = await session.execute(stmt)
    return list(result.scalars().all())


@router.get(
    "/{interview_id}",
    response_model=InterviewDetail,
    summary="Get interview details",
)
async def get_interview(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> Interview:
    return await _get_or_404(session, interview_id)
