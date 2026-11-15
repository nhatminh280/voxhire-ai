from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activity_log import UserActivityLog


async def log(
    session: AsyncSession,
    event_type: str,
    *,
    interview_id: UUID | None = None,
    session_id: UUID | None = None,
    actor_type: str = "system",
    actor_id: str | None = None,
    event_data: dict | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Write one activity log entry and flush (no commit — caller owns the transaction).

    ``session_id`` names the session (round) of the case the entry belongs to
    (SOW-13); callers that do not know it leave it null.
    """
    entry = UserActivityLog(
        interview_id=interview_id,
        session_id=session_id,
        actor_type=actor_type,
        actor_id=actor_id,
        event_type=event_type,
        event_data=event_data,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    session.add(entry)
    await session.flush()


async def get_by_type(
    session: AsyncSession,
    interview_id: UUID,
    event_type: str,
) -> list[UserActivityLog]:
    """Return all log entries of one type for an interview, oldest first."""
    result = await session.execute(
        select(UserActivityLog)
        .where(
            UserActivityLog.interview_id == interview_id,
            UserActivityLog.event_type == event_type,
        )
        .order_by(UserActivityLog.created_at)
    )
    return list(result.scalars().all())
