"""Link-generation routes: available slots, the deprecated /generate-link
alias, draft interview (review-before-link), plan refine, hand edit of the
question set, approve, and the invite resend."""

import logging
from datetime import datetime, timezone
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
    _plan_background,
    _plan_config,
)
from app.common.enums import InterviewStatus
from app.common.language import parse_language
from app.config import settings
from app.databases.session import get_session
from app.models.user import User
from app.schemas.assignment import Assignment, AssignmentType
from app.schemas.cv import CVFields
from app.schemas.interview import (
    REVIEW_ITEMS,
    ApproveRequest,
    BriefsEdit,
    DraftResponse,
    GenerateLinkResponse,
    PlanEditRequest,
    PlanEditResponse,
    PlanRefineResponse,
    RefineChatRequest,
    ResendInviteResponse,
    SlotInfo,
    SlotsResponse,
)
from app.schemas.plan import InterviewConfig, InterviewPlan, PlanRefineRequest
from app.services import (
    activity_log_service,
    assignment_agent,
    interview_service,
    mail_service,
    planning_agent,
    slot_service,
)
from app.services.assignment_edit import AssignmentEditError, apply_assignment_edit
from app.services.plan_edit import PlanEditError, apply_question_edits

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/interviews", tags=["interviews"])


async def _read_cv(cv_file: UploadFile | None) -> tuple[bytes, str]:
    """Shared input validation: reject an empty CV (400)."""
    if cv_file is None:
        return b"", "none.txt"
    cv_bytes = await cv_file.read()
    if not cv_bytes.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CV file is empty",
        )
    return cv_bytes, cv_file.filename or "cv.txt"


_LEVELS = ("intern", "junior", "mid", "senior")
_CODING_MODES = ("dsa", "project")


def _parse_choice(value: str | None, allowed: tuple[str, ...], field: str) -> str | None:
    """Shared input validation for an optional enum-like form field.

    Blank or "auto" → None (let the AI-side rule decide); otherwise the
    lower-cased value must be one of ``allowed`` (422 if not)."""
    v = (value or "").strip().lower()
    if not v or v == "auto":
        return None
    if v not in allowed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid {field} {value!r}. Use one of: {', '.join(allowed)} (or auto).",
        )
    return v


def _parse_language(raw: str | None) -> str:
    """The session language HR picked: ``en`` or ``vi`` (422 otherwise).

    Fixed for the whole session once the draft exists — see
    app/common/language.py."""
    try:
        return parse_language(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


def _parse_config(raw: str | None) -> dict | None:
    """Shared input validation for the HR checklist form field (issue 4A).

    A JSON ``InterviewConfig``; blank, or every choice on its default → None
    (no checklist). Invalid JSON or an out-of-range value → 422 naming the
    field, never a silent default."""
    if raw is None or not raw.strip():
        return None
    try:
        config = InterviewConfig.model_validate_json(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid config: {str(exc)[:300]}",
        ) from exc
    return None if config == InterviewConfig() else config.model_dump()


async def _parse_scheduled_at(
    session: AsyncSession, scheduled_at: str | None
) -> datetime | None:
    """Shared input validation: ISO-8601 parse (naive → UTC) + slot capacity
    check. Raises 422 on a bad format, 409 when the requested slot is full."""
    if not scheduled_at:
        return None
    try:
        parsed = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid scheduled_at format. Use ISO-8601 (e.g. 2026-06-14T10:00:00Z).",
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if not await slot_service.is_slot_available(session, parsed):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Requested slot is full. Please choose a different time.",
        )
    return parsed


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
    deprecated=True,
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
    level: str | None = Form(None, description="Seniority: intern / junior / mid / senior (blank or 'auto' = infer)"),
    coding_mode: str | None = Form(None, description="Coding task type override: dsa / project (blank or 'auto' = rule by level + position)"),
    config: str | None = Form(None, description="HR interview checklist: a JSON InterviewConfig (blank = none)"),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> GenerateLinkResponse:
    """DEPRECATED alias for the review-before-link flow, kept so existing
    clients keep working: draft → wait for the background planning → approve,
    back to back. New callers should POST /draft, review/refine the plan,
    then POST /{id}/approve (the invite email is sent at approval).

    It approves without HR reading the AI-drafted questions, test and
    script, so it is refused (410) unless ``allow_unreviewed_links`` is on
    (test suites, load scripts)."""
    if not settings.allow_unreviewed_links:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Interviews need HR review: POST /draft, review the plan and "
            "the test, then POST /{id}/approve",
        )
    cv_bytes, cv_filename = await _read_cv(cv_file)
    parsed_level = _parse_choice(level, _LEVELS, "level")
    parsed_coding_mode = _parse_choice(coding_mode, _CODING_MODES, "coding_mode")
    parsed_config = _parse_config(config)
    parsed_language = _parse_language(interview_language)
    parsed_scheduled_at = await _parse_scheduled_at(session, scheduled_at)

    interview, cv_fields = await interview_service.create_draft(
        session,
        cv_filename=cv_filename,
        cv_bytes=cv_bytes,
        jd_text=jd_text,
        position=position,
        special_requirements=special_requirements,
        candidate_name=candidate_name,
        candidate_email=candidate_email,
        language=parsed_language,
        scheduled_at=parsed_scheduled_at,
        created_by=current_user.id,
        level=parsed_level,
        coding_mode=parsed_coding_mode,
        config=parsed_config,
    )

    # The review-before-link pipeline run inline: the same background task
    # /draft kicks (own DB session), awaited here, then the approve mint.
    await _plan_background(interview.id)
    # _plan_background commits through its own session — re-read the row so
    # this session sees the landed plan (expire_on_commit=False would
    # otherwise keep the pre-plan snapshot forever).
    await session.refresh(interview)
    if not interview.plan:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Planning did not produce a plan — create a draft and retry",
        )
    interview = await interview_service.approve_draft(session, interview)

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
    level: str | None = Form(None, description="Seniority: intern / junior / mid / senior (blank or 'auto' = infer)"),
    coding_mode: str | None = Form(None, description="Coding task type override: dsa / project (blank or 'auto' = rule by level + position)"),
    config: str | None = Form(None, description="HR interview checklist: a JSON InterviewConfig (blank = none)"),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    """Review-before-link: same multipart inputs as /generate-link, but the
    201 returns as soon as the DRAFT row is persisted — the Planning and
    Assignment agents run in a background task and the UI is notified via
    SSE ``plan_ready`` (or polls GET /interviews/{id}). No meeting link, no
    invite email: those move to POST /{id}/approve.
    """
    cv_bytes, cv_filename = await _read_cv(cv_file)
    parsed_level = _parse_choice(level, _LEVELS, "level")
    parsed_coding_mode = _parse_choice(coding_mode, _CODING_MODES, "coding_mode")
    parsed_config = _parse_config(config)
    parsed_language = _parse_language(interview_language)
    parsed_scheduled_at = await _parse_scheduled_at(session, scheduled_at)

    interview, cv_fields = await interview_service.create_draft(
        session,
        cv_filename=cv_filename,
        cv_bytes=cv_bytes,
        jd_text=jd_text,
        position=position,
        special_requirements=special_requirements,
        candidate_name=candidate_name,
        candidate_email=candidate_email,
        language=parsed_language,
        scheduled_at=parsed_scheduled_at,
        created_by=current_user.id,
        level=parsed_level,
        coding_mode=parsed_coding_mode,
        config=parsed_config,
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
    "/{interview_id}/plan/refine",
    response_model=PlanRefineResponse,
    summary="Refine a draft's question set from an HR message (one bounded LLM call)",
)
async def refine_plan(
    interview_id: UUID,
    req: RefineChatRequest,
    session: AsyncSession = Depends(get_session),
    _current_user: User = Depends(get_current_user),
) -> PlanRefineResponse:
    """HR feedback loop on a DRAFT's question set: ONE bounded call to the
    planning agent (current plan + message + the original context), re-run
    through the same validate/repair chain. The briefs are not touched, and a
    failure NEVER persists garbage — the response carries the previous plan
    plus a visible error. A draft with no plan yet (lost background task)
    gets its planning kicked again instead."""
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft interviews can be refined",
        )
    if not interview.plan:
        # Nothing to refine yet (background planning failed or was lost to a
        # restart) — kick it again rather than refining nothing.
        _kick_plan_background(interview.id)
        _ch_system_event(
            event_type="plan_refine_restarted",
            message="Refine on a plan-less draft — background planning restarted",
            interview_id=interview.id,
            event_data={"position": interview.position},
        )
        return PlanRefineResponse(interview_id=interview.id, restarted=True)

    plan = InterviewPlan.model_validate(interview.plan)
    try:
        refined = await planning_agent.refine_plan(
            PlanRefineRequest(
                message=req.message,
                plan=plan,
                position=interview.position,
                jd_text=interview.jd_text,
                special_requirements=interview.special_requirements,
                cv_markdown=interview.cv_text,
                config=_plan_config(interview),
                language=interview.language or "en",
            )
        )
    except Exception as exc:  # noqa: BLE001 - refine failure must not 500
        logger.warning(
            "plan refine failed for interview %s (%s) — keeping previous plan",
            interview_id, str(exc)[:160],
        )
        _ch_system_event(
            event_type="plan_refine_failed",
            message="Draft plan refine failed — previous plan kept",
            interview_id=interview.id,
            event_data={"error": str(exc)[:200]},
        )
        return PlanRefineResponse(
            interview_id=interview.id,
            plan=plan,  # the previous plan, unchanged
            error=f"refine_failed: {str(exc)[:200]}",
        )

    interview.plan = refined.model_dump()
    await session.commit()
    _ch_system_event(
        event_type="plan_refined",
        message="Draft plan question set refined",
        interview_id=interview.id,
        event_data={"message_length": len(req.message)},
    )
    return PlanRefineResponse(interview_id=interview.id, plan=refined)


@router.put(
    "/{interview_id}/plan/questions",
    response_model=PlanEditResponse,
    summary="Edit a draft's question set by hand (no LLM call)",
)
async def edit_plan_questions(
    interview_id: UUID,
    req: PlanEditRequest,
    session: AsyncSession = Depends(get_session),
    _current_user: User = Depends(get_current_user),
) -> PlanEditResponse:
    """HR rewrites / adds / removes / reorders the questions inside the
    draft's existing phases (issue 4B). Must-ask questions are kept from the
    stored plan; the briefs, duration and assignment are untouched. An edit
    that does not fit the plan is a 422 and nothing is saved."""
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft interviews can be edited",
        )
    if not interview.plan:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft has no plan yet — wait for plan_ready first",
        )

    plan = InterviewPlan.model_validate(interview.plan)
    try:
        edited = apply_question_edits(plan, req)
    except PlanEditError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    interview.plan = edited.model_dump()
    await session.commit()
    _ch_system_event(
        event_type="plan_edited",
        message="Draft question set edited by HR",
        interview_id=interview.id,
        event_data={
            "questions": sum(len(p.questions) for p in edited.phases or [])
        },
    )
    return PlanEditResponse(interview_id=interview.id, plan=edited)


@router.put(
    "/{interview_id}/plan/briefs",
    response_model=PlanEditResponse,
    summary="Edit a draft's interview script (the three briefs) by hand",
)
async def edit_plan_briefs(
    interview_id: UUID,
    req: BriefsEdit,
    session: AsyncSession = Depends(get_session),
    _current_user: User = Depends(get_current_user),
) -> PlanEditResponse:
    """HR rewrites the interview script before approving: the interviewer's
    brief, the evaluation rubric brief and the assignment brief. Draft only;
    the question set, duration and test are untouched."""
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft interviews can be edited",
        )
    if not interview.plan:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft has no plan yet — wait for plan_ready first",
        )
    plan = InterviewPlan.model_validate(interview.plan).model_copy(update=req.model_dump())
    interview.plan = plan.model_dump()
    await session.commit()
    _ch_system_event(
        event_type="plan_briefs_edited",
        message="Draft interview script edited by HR",
        interview_id=interview.id,
        event_data={k: len(v) for k, v in req.model_dump().items()},
    )
    return PlanEditResponse(interview_id=interview.id, plan=plan)


@router.put(
    "/{interview_id}/assignment",
    summary="Edit a draft's test (coding problems / cognitive quiz) by hand",
)
async def edit_assignment(
    request: Request,
    interview_id: UUID,
    req: Assignment,
    session: AsyncSession = Depends(get_session),
    _current_user: User = Depends(get_current_user),
) -> dict:
    """HR rewrites the drafted test before approving it: every field of every
    problem (statement, test cases, starter code...) or quiz question. Draft
    only — the approved test is locked. A test that breaks the rules
    (app/services/assignment_edit.py) is a 422 and nothing is saved."""
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The assignment is locked once the interview is approved",
        )
    if not interview.assignment:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft has no assignment yet — wait for plan_ready or regenerate it",
        )
    try:
        edited = apply_assignment_edit(interview.assignment, req)
    except AssignmentEditError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    interview.assignment = edited.model_dump(mode="json")
    if edited.type == AssignmentType.coding and edited.coding:
        interview.coding_assistant_enabled = edited.coding.ai_assistant_enabled
    await activity_log_service.log(
        session,
        "assignment_edited",
        interview_id=interview.id,
        actor_type="hr",
        actor_id=str(_current_user.id),
        event_data={
            "type": edited.type.value,
            "problems": len(edited.problems),
            "questions": len(edited.cognitive.questions) if edited.cognitive else 0,
        },
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()
    _ch_system_event(
        event_type="assignment_edited",
        message="Draft test edited by HR",
        interview_id=interview.id,
        event_data={"type": edited.type.value},
    )
    return {"interview_id": str(interview.id), "assignment": interview.assignment}


@router.post(
    "/{interview_id}/approve",
    response_model=GenerateLinkResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Approve a draft: re-validate the slot, mint the meeting link, send the invite",
)
async def approve_draft(
    request: Request,
    interview_id: UUID,
    req: ApproveRequest | None = None,
    session: AsyncSession = Depends(get_session),
    _current_user: User = Depends(get_current_user),
) -> GenerateLinkResponse:
    """The review gate: mint the LiveKit room + meeting link, flip the row to
    SCHEDULED and send the invite email (best-effort, never fatal). Only a
    DRAFT with a landed plan can be approved. An explicit ``scheduled_at``
    body is validated here (409 when full); without one, the slot held at
    draft time is re-validated (DRAFT rows hold no capacity) and auto
    re-picked when taken meanwhile."""
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft interviews can be approved",
        )
    if not interview.plan:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft has no plan yet — wait for plan_ready or refine first",
        )
    has_test = assignment_agent.test_enabled(interview)
    if has_test and not interview.assignment:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft has no assignment yet — wait for plan_ready or regenerate it",
        )
    # The human decision: HR confirms having read every AI-drafted part the
    # candidate meets — the question set, the test (when there is one) and
    # the interview script.
    required = [i for i in REVIEW_ITEMS if has_test or i != "assignment"]
    missing = [item for item in required if item not in (req.reviewed if req else [])]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Confirm you reviewed: {', '.join(missing)}",
        )

    parsed_scheduled_at = await _parse_scheduled_at(
        session, req.scheduled_at if req else None
    )

    interview = await interview_service.approve_draft(
        session, interview, scheduled_at=parsed_scheduled_at
    )

    await activity_log_service.log(
        session,
        "interview_approved",
        interview_id=interview.id,
        actor_type="hr",
        event_data={
            "position": interview.position,
            "scheduled_at": interview.scheduled_at.isoformat(),
            "reviewed": required,
            "approved_by": str(_current_user.id),
            "assignment_source": (interview.assignment or {}).get("source"),
        },
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    _ch_system_event(
        event_type="interview_approved",
        message="Draft approved — meeting link minted, invite email sent",
        interview_id=interview.id,
        event_data={"position": interview.position},
    )

    # Best-effort invite email — the ONLY place a draft's invite is sent.
    invite = await mail_service.send_interview_invite(interview)

    cv_fields = CVFields(
        **{**(interview.cv_fields or {}), "raw_text": interview.cv_text}
    )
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
    configured later. Re-mints the meeting link first, so a stale URL (e.g.
    a rotated tunnel) never gets re-sent. Only SCHEDULED interviews have a
    live link worth resending."""
    interview = await _get_or_404(session, interview_id)
    if interview.status != InterviewStatus.SCHEDULED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only scheduled interviews can resend the invite",
        )
    interview.meeting_url = interview_service.candidate_meeting_url(interview)
    await session.commit()
    result = await mail_service.send_interview_invite(interview)
    return ResendInviteResponse(sent=result.sent, reason=result.reason)
