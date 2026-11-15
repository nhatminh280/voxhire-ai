"""Resolve an id from the URL to the case and the session it targets (SOW-01, task 2.5).

Live routes accept either an interview id (= its first session) or the id
of any of its sessions: the first session reuses the interview id and every
other session id is a fresh UUID, so the two never collide.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.interview import Interview
from app.models.session import InterviewSession


async def resolve_interview(db: AsyncSession, any_id: uuid.UUID) -> Interview | None:
    """The case for ``any_id``, with its live fields bound to the targeted session."""
    interview = await db.get(Interview, any_id)
    if interview is not None:
        return interview
    target = await db.get(InterviewSession, any_id)
    if target is None:
        return None
    interview = await db.get(Interview, target.interview_id)
    if interview is not None:
        interview.bind_session(target)
    return interview


async def case_id_of(db: AsyncSession, any_id: uuid.UUID) -> uuid.UUID:
    """The interview id owning ``any_id`` (itself when it is an interview id).

    Unknown ids pass through unchanged so the route's own lookup 404s them.
    """
    found = await db.scalar(select(Interview.id).where(Interview.id == any_id))
    if found is not None:
        return found
    owner = await db.scalar(
        select(InterviewSession.interview_id).where(InterviewSession.id == any_id)
    )
    return owner or any_id
