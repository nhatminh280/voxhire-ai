from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus
from app.config import settings
from app.models.session import InterviewSession

_ACTIVE = [InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS]
_GRID_STEP = 20  # minutes between displayed slot options


async def _count_overlapping(
    session: AsyncSession,
    slot_start: datetime,
) -> int:
    """Count active sessions whose window overlaps [slot_start, slot_start+window).

    Two sessions overlap when their intervals intersect:
      existing T_i in [slot_start - window, slot_start + window)
    """
    window = timedelta(minutes=settings.session_window_minutes)
    result = await session.execute(
        select(func.count(InterviewSession.id)).where(
            and_(
                InterviewSession.status.in_(_ACTIVE),
                InterviewSession.scheduled_at > slot_start - window,
                InterviewSession.scheduled_at < slot_start + window,
            )
        )
    )
    return result.scalar() or 0


async def find_next_available_slot(
    session: AsyncSession,
    from_time: datetime | None = None,
    min_offset_minutes: int | None = None,
) -> datetime:
    """Return the earliest available slot at or after from_time + min_offset."""
    if from_time is None:
        from_time = datetime.now(timezone.utc)
    offset = min_offset_minutes if min_offset_minutes is not None else 5
    candidate = from_time + timedelta(minutes=offset)

    for _ in range(144):  # up to 48 hours ahead in 20-min steps
        count = await _count_overlapping(session, candidate)
        if count < settings.max_concurrent_sessions:
            return candidate
        candidate += timedelta(minutes=_GRID_STEP)

    return candidate  # fallback (extremely unlikely)


async def is_slot_available(session: AsyncSession, slot_start: datetime) -> bool:
    count = await _count_overlapping(session, slot_start)
    return count < settings.max_concurrent_sessions


async def is_instant_available(session: AsyncSession) -> bool:
    """Return True if there is capacity to start a session right now."""
    now = datetime.now(timezone.utc)
    count = await _count_overlapping(session, now)
    return count < settings.max_concurrent_sessions


def _next_boundary(dt: datetime) -> datetime:
    """Round dt up to the next clean 20-min boundary."""
    mins = dt.minute
    next_b = (mins // _GRID_STEP + 1) * _GRID_STEP
    if next_b >= 60:
        return dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return dt.replace(minute=next_b, second=0, microsecond=0)


async def get_slot_grid(
    session: AsyncSession,
    hours_ahead: int = 8,
    from_time: datetime | None = None,
) -> list[dict]:
    """Return a list of 20-min slots with availability info.

    If from_time is given, return slots for the 24-hour window starting at
    from_time (skipping past slots).  Otherwise return the next hours_ahead
    hours from now.
    """
    now = datetime.now(timezone.utc)
    window = timedelta(minutes=settings.session_window_minutes)

    if from_time is not None:
        # Custom day: span from_time → from_time+24h, but never before now.
        effective_start = max(from_time, now)
        slot_start = _next_boundary(effective_start)
        end_time = from_time + timedelta(hours=24)
    else:
        slot_start = _next_boundary(now)
        end_time = now + timedelta(hours=hours_ahead)

    slots = []
    while slot_start < end_time:
        count = await _count_overlapping(session, slot_start)
        slots.append(
            {
                "start": slot_start.isoformat(),
                "end": (slot_start + window).isoformat(),
                "active_count": count,
                "available": count < settings.max_concurrent_sessions,
                "max_sessions": settings.max_concurrent_sessions,
            }
        )
        slot_start += timedelta(minutes=_GRID_STEP)

    return slots
