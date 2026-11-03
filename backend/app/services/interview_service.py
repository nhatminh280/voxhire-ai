import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus
from app.config import settings
from app.models.interview import Interview
from app.schemas.assignment import AssignmentType
from app.schemas.cv import CVFields
from app.schemas.plan import PlanRequest
from app.services import (
    assignment_agent,
    cv_extractor,
    cv_storage,
    livekit_service,
    planning_agent,
    slot_service,
)

logger = logging.getLogger(__name__)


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


async def create_interview(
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
) -> tuple[Interview, CVFields]:
    """Run the full 'generate link' pipeline and persist the interview.

    CV file -> extract fields -> planning agent (mock fallback) -> LiveKit
    room + meeting link -> persisted Interview row.

    The plan and the assignment are both generated up front, at link creation,
    so the assignment is ready in the DB before the candidate ever joins. The
    Assignment Agent reads the JD/CV directly and does not depend on the plan,
    so both LLM calls run concurrently — total time is ~max(plan, assignment).
    """
    interview_id = uuid4()

    cv_path = await asyncio.to_thread(_save_cv, interview_id, cv_filename, cv_bytes)
    cv_fields = cv_extractor.extract_cv(cv_filename, cv_bytes)

    plan_req = PlanRequest(
        position=position,
        jd_text=jd_text,
        special_requirements=special_requirements,
        cv_markdown=cv_fields.raw_text,
    )

    assignment_input = Interview(
        id=interview_id,
        position=position,
        jd_text=jd_text,
        special_requirements=special_requirements,
        cv_text=cv_fields.raw_text,
    )
    plan, assignment = await asyncio.gather(
        planning_agent.generate_plan(plan_req, cv_fields),
        assignment_agent.generate_assignment(assignment_input),
    )
    coding_assistant_enabled = (
        assignment.coding.ai_assistant_enabled
        if assignment.type == AssignmentType.coding and assignment.coding
        else False
    )

    room_name = livekit_service.room_name_for(interview_id)
    meeting_url = livekit_service.meeting_url_for(interview_id)

    if scheduled_at is None:
        # Auto-find next available slot; fall back to offset if no slot logic needed.
        scheduled_at = await slot_service.find_next_available_slot(
            session,
            min_offset_minutes=settings.schedule_offset_minutes,
        )

    interview = Interview(
        id=interview_id,
        candidate_name=candidate_name or cv_fields.name,
        candidate_email=candidate_email or cv_fields.email,
        position=position,
        jd_text=jd_text,
        special_requirements=special_requirements,
        language=language,
        cv_filename=cv_filename,
        cv_path=cv_path,
        cv_text=cv_fields.raw_text,
        cv_fields=cv_fields.model_dump(exclude={"raw_text"}),
        plan=plan.model_dump(),
        assignment=assignment.model_dump(mode="json"),
        coding_assistant_enabled=coding_assistant_enabled,
        status=InterviewStatus.SCHEDULED,
        room_name=room_name,
        meeting_url=meeting_url,
        scheduled_at=scheduled_at,
        created_by=created_by,
    )

    session.add(interview)
    await session.commit()
    await session.refresh(interview)
    return interview, cv_fields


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
) -> tuple[Interview, CVFields]:
    """Persist a DRAFT interview row (review-before-link) — no plan, no link.

    Mirrors create_interview's input handling (CV upload + field extraction +
    slot auto-pick) but skips every LLM call and the room mint: the Planning
    and Assignment agents run in a background task right after this returns,
    and the meeting link is only minted at approval (later phase). The row
    stays DRAFT until then, so the SCHEDULED-only expiry sweep never touches
    it and the slot can be re-validated at approve time.
    """
    interview_id = uuid4()

    cv_path = await asyncio.to_thread(_save_cv, interview_id, cv_filename, cv_bytes)
    cv_fields = cv_extractor.extract_cv(cv_filename, cv_bytes)

    if scheduled_at is None:
        # Same auto-pick as create_interview: hold the slot now so two drafts
        # never converge on the same one. Re-validated at approve time.
        scheduled_at = await slot_service.find_next_available_slot(
            session,
            min_offset_minutes=settings.schedule_offset_minutes,
        )

    interview = Interview(
        id=interview_id,
        candidate_name=candidate_name or cv_fields.name,
        candidate_email=candidate_email or cv_fields.email,
        position=position,
        jd_text=jd_text,
        special_requirements=special_requirements,
        language=language,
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
