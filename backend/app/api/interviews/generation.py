"""Link-generation routes: available slots, create interview link, draft
interview (review-before-link), resend invite. (Refine + approve land here
in a later phase; /generate-link stays as the deprecated alias until then.)"""

from datetime import datetime
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.api.interviews._shared import (
    _ch_system_event,
    _get_or_404,
    _kick_plan_background,
)
from app.config import settings
from app.databases.session import get_session
from app.models.user import User
from app.schemas.interview import (
    DraftResponse,
    GenerateLinkResponse,
    ResendInviteResponse,
    SlotInfo,
    SlotsResponse,
)
from app.schemas.plan import InterviewPlan
from app.services import (
    activity_log_service,
    interview_service,
    mail_service,
    slot_service,
)

router = APIRouter(prefix="/interviews", tags=["interviews"])


@router.get(
    "/slots",
    response_model=SlotsResponse,
    summary="Get available interview time slots for the next 8 hours",
)
async def get_slots(
    hours_ahead: int = 8,
    from_utc: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> SlotsResponse:
    from_time: datetime | None = None
    if from_utc:
        try:
            from_time = datetime.fromisoformat(from_utc.replace("Z", "+00:00"))
        except ValueError:
            pass
    slots_data = await slot_service.get_slot_grid(
        session, hours_ahead=hours_ahead, from_time=from_time
    )
    instant = await slot_service.is_instant_available(session)
    return SlotsResponse(
        slots=[SlotInfo(**s) for s in slots_data],
        session_window_minutes=settings.session_window_minutes,
        max_concurrent_sessions=settings.max_concurrent_sessions,
        instant_available=instant,
    )


@router.post(
    "/generate-link",
    response_model=GenerateLinkResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate an interview link from a CV file + JD text",
)
async def generate_link(
    request: Request,
    cv_file: UploadFile | None = File(None, description="Candidate CV (PDF, DOCX, or TXT)"),
    jd_text: str = Form(..., description="Job description as plain text"),
    position: str | None = Form(None, description="Role / position title"),
    special_requirements: str | None = Form(None),
    candidate_name: str | None = Form(None),
    candidate_email: str | None = Form(None),
    interview_language: str = Form("en", description="Interview language: 'en' or 'vi'"),
    scheduled_at: str | None = Form(None, description="ISO-8601 UTC datetime for the slot (optional)"),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> GenerateLinkResponse:
    cv_bytes = b""
    cv_filename = "none.txt"
    if cv_file:
        cv_bytes = await cv_file.read()
        if not cv_bytes.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="CV file is empty",
            )
        cv_filename = cv_file.filename or "cv.txt"

    parsed_scheduled_at: datetime | None = None
    if scheduled_at:
        try:
            parsed_scheduled_at = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
            if parsed_scheduled_at.tzinfo is None:
                from datetime import timezone as tz
                parsed_scheduled_at = parsed_scheduled_at.replace(tzinfo=tz.utc)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid scheduled_at format. Use ISO-8601 (e.g. 2026-06-14T10:00:00Z).",
            )
        if not await slot_service.is_slot_available(session, parsed_scheduled_at):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Requested slot is full. Please choose a different time.",
            )

    interview, cv_fields = await interview_service.create_interview(
        session,
        cv_filename=cv_filename,
        cv_bytes=cv_bytes,
        jd_text=jd_text,
        position=position,
        special_requirements=special_requirements,
        candidate_name=candidate_name,
        candidate_email=candidate_email,
        language=(interview_language or "en").lower(),
        scheduled_at=parsed_scheduled_at,
        created_by=current_user.id,
    )

    await activity_log_service.log(
        session,
        "link_generated",
        interview_id=interview.id,
        actor_type="hr",
        event_data={"position": position, "candidate_name": candidate_name},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    # Best-effort invite email (meeting link + slot) to the candidate.
    # mail_service swallows every error, so this can never fail the 201.
    invite = await mail_service.send_interview_invite(interview)

    return GenerateLinkResponse(
        interview_id=interview.id,
        candidate_name=interview.candidate_name,
        position=interview.position,
        language=interview.language,
        status=interview.status,
        meeting_url=interview.meeting_url,
        room_name=interview.room_name,
        scheduled_at=interview.scheduled_at,
        invite_email_sent=invite.sent,
        plan=InterviewPlan.model_validate(interview.plan),
        assignment=interview.assignment,
        cv_fields=cv_fields,
    )


@router.post(
    "/draft",
    response_model=DraftResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a draft interview: persist inputs, plan in the background",
)
async def create_draft(
    request: Request,
    cv_file: UploadFile | None = File(None, description="Candidate CV (PDF, DOCX, or TXT)"),
    jd_text: str = Form(..., description="Job description as plain text"),
    position: str | None = Form(None, description="Role / position title"),
    special_requirements: str | None = Form(None),
    candidate_name: str | None = Form(None),
    candidate_email: str | None = Form(None),
    interview_language: str = Form("en", description="Interview language: 'en' or 'vi'"),
    scheduled_at: str | None = Form(None, description="ISO-8601 UTC datetime for the slot (optional)"),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    """Review-before-link: same multipart inputs as /generate-link, but the
    201 returns as soon as the DRAFT row is persisted — the Planning and
    Assignment agents run in a background task and the UI is notified via
    SSE ``plan_ready`` (or polls GET /interviews/{id}). No meeting link, no
    invite email: those move to approval. The input validation below is
    deliberately a copy of generate_link's so that route stays untouched
    until it becomes the deprecated alias.
    """
    cv_bytes = b""
    cv_filename = "none.txt"
    if cv_file:
        cv_bytes = await cv_file.read()
        if not cv_bytes.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="CV file is empty",
            )
        cv_filename = cv_file.filename or "cv.txt"

    parsed_scheduled_at: datetime | None = None
    if scheduled_at:
        try:
            parsed_scheduled_at = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
            if parsed_scheduled_at.tzinfo is None:
                from datetime import timezone as tz
                parsed_scheduled_at = parsed_scheduled_at.replace(tzinfo=tz.utc)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid scheduled_at format. Use ISO-8601 (e.g. 2026-06-14T10:00:00Z).",
            )
        if not await slot_service.is_slot_available(session, parsed_scheduled_at):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Requested slot is full. Please choose a different time.",
            )

    interview, cv_fields = await interview_service.create_draft(
        session,
        cv_filename=cv_filename,
        cv_bytes=cv_bytes,
        jd_text=jd_text,
        position=position,
        special_requirements=special_requirements,
        candidate_name=candidate_name,
        candidate_email=candidate_email,
        language=(interview_language or "en").lower(),
        scheduled_at=parsed_scheduled_at,
        created_by=current_user.id,
    )

    await activity_log_service.log(
        session,
        "draft_created",
        interview_id=interview.id,
        actor_type="hr",
        event_data={"position": position, "candidate_name": candidate_name},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    _ch_system_event(
        event_type="draft_created",
        message="Draft interview created — background planning started",
        interview_id=interview.id,
        event_data={"position": position, "language": interview.language},
    )

    # Background Planning + Assignment (own DB session); SSE plan_ready when
    # both land. Fire-and-forget exactly like /end's evaluation task.
    _kick_plan_background(interview.id)

    return DraftResponse(
        interview_id=interview.id,
        candidate_name=interview.candidate_name,
        position=interview.position,
        language=interview.language,
        status=interview.status,
        scheduled_at=interview.scheduled_at,
        cv_fields=cv_fields,
    )


@router.post(
    "/{interview_id}/resend-invite",
    response_model=ResendInviteResponse,
    summary="Resend the interview invite email (link + date/time) to the candidate",
)
async def resend_invite(
    interview_id: UUID,
    session: AsyncSession = Depends(get_session),
    _current_user: User = Depends(get_current_user),
) -> ResendInviteResponse:
    """Manual retry for HR — e.g. after the first send failed or SMTP was
    configured later. Same best-effort semantics as the automatic invite."""
    interview = await _get_or_404(session, interview_id)
    result = await mail_service.send_interview_invite(interview)
    return ResendInviteResponse(sent=result.sent, reason=result.reason)
