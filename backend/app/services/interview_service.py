import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus
from app.config import settings
from app.models.interview import Interview
from app.schemas.cv import CVFields
from app.services import (
    auth_service,
    cv_extractor,
    cv_storage,
    livekit_service,
    people_service,
    slot_service,
)

logger = logging.getLogger(__name__)


def candidate_meeting_url(interview: Interview) -> str:
    """The candidate's link: the room URL + a candidate token bound to this
    interview and its slot (call after ``scheduled_at`` is final)."""
    # The token grants the case (every session of it); the URL opens the
    # session being approved (= interview.id for the first session).
    token = auth_service.create_candidate_token(interview.id, interview.scheduled_at)
    return livekit_service.meeting_url_for(interview.active_session.id, token=token)


def _save_cv(interview_id: UUID, filename: str, data: bytes) -> str | None:
    """Upload the raw CV to the cvs bucket; return its object key.

    The extracted CV text is already persisted to Postgres, so a storage failure
    must not break link generation — log and return None.
    """
    if not data:
        return None
    try:
        return cv_storage.upload_cv(interview_id, filename, data)
    except Exception:  # noqa: BLE001
        logger.warning("could not upload CV to object storage", exc_info=True)
        return None


async def create_draft(
    session: AsyncSession,
    *,
    cv_filename: str,
    cv_bytes: bytes,
    jd_text: str,
    position: str | None,
    special_requirements: str | None,
    candidate_name: str | None,
    candidate_email: str | None,
    language: str = "en",
    scheduled_at: datetime | None = None,
    created_by: UUID | None = None,
    level: str | None = None,
    coding_mode: str | None = None,
    config: dict | None = None,
    candidate_phone: str | None = None,
) -> tuple[Interview, CVFields]:
    """Persist a DRAFT interview row (review-before-link) — no plan, no link.

    Handles the inputs (CV upload + field extraction + slot auto-pick) but
    skips every LLM call and the room mint: the Planning and Assignment
    agents run in a background task right after this returns, and the
    meeting link is only minted at approval (approve_draft below). The row
    stays DRAFT until then, so the SCHEDULED-only expiry sweep never touches
    it and the slot can be re-validated at approve time.

    The email is stored lower-cased and trimmed, the phone (HR's input only,
    never the CV's guess) as normalised digits: an earlier case of the same
    person is found by an exact match (SOW-13 B1, people_service.lookup).
    """
    interview_id = uuid4()

    cv_path = await asyncio.to_thread(_save_cv, interview_id, cv_filename, cv_bytes)
    cv_fields = cv_extractor.extract_cv(cv_filename, cv_bytes)

    if scheduled_at is None:
        # Hold the slot now so two drafts never converge on the same one.
        # DRAFT rows do not count toward slot capacity, so it is re-validated
        # at approve time.
        scheduled_at = await slot_service.find_next_available_slot(
            session,
            min_offset_minutes=settings.schedule_offset_minutes,
        )

    interview = Interview(
        id=interview_id,
        candidate_name=candidate_name or cv_fields.name,
        candidate_email=people_service.normalize_email(candidate_email or cv_fields.email),
        candidate_phone=people_service.normalize_phone(candidate_phone),
        position=position,
        jd_text=jd_text,
        special_requirements=special_requirements,
        language=language,
        level=level,
        coding_mode=coding_mode,
        config=config,
        cv_filename=cv_filename,
        cv_path=cv_path,
        cv_text=cv_fields.raw_text,
        cv_fields=cv_fields.model_dump(exclude={"raw_text"}),
        status=InterviewStatus.DRAFT,
        scheduled_at=scheduled_at,
        created_by=created_by,
    )

    session.add(interview)
    await session.commit()
    await session.refresh(interview)
    return interview, cv_fields


async def approve_draft(
    session: AsyncSession,
    interview: Interview,
    *,
    scheduled_at: datetime | None = None,
) -> Interview:
    """Approve a DRAFT: (re-)validate the slot, mint the LiveKit room + the
    meeting link, and flip the row to SCHEDULED. The invite email is sent by
    the ROUTE (best-effort, never fatal).

    DRAFT rows do not count toward slot capacity (only SCHEDULED/IN_PROGRESS
    do), so the slot held at draft time is re-validated here: an explicit
    ``scheduled_at`` is validated by the route (409 when full); otherwise,
    when the held slot was taken by a scheduled interview in the meantime,
    the next available slot is auto-picked. Status guards (DRAFT-only, plan
    present) live in the route too.
    """
    if scheduled_at is None:
        held = interview.scheduled_at
        if held is None or not await slot_service.is_slot_available(session, held):
            scheduled_at = await slot_service.find_next_available_slot(
                session,
                min_offset_minutes=settings.schedule_offset_minutes,
            )
        else:
            scheduled_at = held

    interview.scheduled_at = scheduled_at
    interview.room_name = livekit_service.room_name_for(interview.active_session.id)
    interview.meeting_url = candidate_meeting_url(interview)
    interview.status = InterviewStatus.SCHEDULED

    session.add(interview)
    await session.commit()
    await session.refresh(interview)
    return interview
