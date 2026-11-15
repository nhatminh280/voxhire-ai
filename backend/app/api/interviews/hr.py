"""HR-facing routes: the interview list, detail, and the live observer
controls (P12 tier 1: skip / mute / unmute / end, plus tier-1.5 speak), and
the observer's live questions (dictate -> polish -> queue at the end of a
part, see app/services/hr_questions.py)."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import STAFF_ONLY, get_current_user, require_hr_or_service
from app.api.interviews._shared import (
    _ch_system_event,
    _end_session,
    _get_or_404,
)
from app.common.enums import InterviewStatus
from app.config import settings
from app.databases.session import get_session
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.models.user import User
from app.schemas.interview import (
    HRControlRequest,
    HrQuestionDraft,
    HrQuestionPolishRequest,
    InterviewDetail,
    InterviewSummary,
)
from app.services import activity_log_service, hr_questions, livekit_service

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
    # Scheduled sessions expire session_window_minutes past their slot.
    await session.execute(
        update(InterviewSession)
        .where(
            InterviewSession.status == InterviewStatus.SCHEDULED,
            InterviewSession.scheduled_at.isnot(None),
            InterviewSession.scheduled_at + expire_window < now,
        )
        .values(status=InterviewStatus.CANCELED)
    )
    # Instant links (no scheduled_at) expire session_window_minutes past creation;
    # a row with no creation timestamp is expired outright rather than immortal.
    await session.execute(
        update(InterviewSession)
        .where(
            InterviewSession.status == InterviewStatus.SCHEDULED,
            InterviewSession.scheduled_at.is_(None),
            or_(
                InterviewSession.created_at.is_(None),
                InterviewSession.created_at + expire_window < now,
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
    dependencies=[STAFF_ONLY],
    response_model=InterviewDetail,
    summary="Get interview details",
)
async def get_interview(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> Interview:
    interview = await _get_or_404(session, interview_id)
    # Runtime flag, not a DB column (P12): inject it so InterviewDetail tells
    # the HR observer UI whether Skip is offered.
    interview.question_engine_enabled = settings.question_engine_enabled
    # Runtime flag, not a DB column (P14 tier 2): tells the observer UI
    # whether the mic toggle is offered (the join token mirrors it).
    interview.hr_voice_enabled = settings.hr_voice_enabled
    return interview


@router.post(
    "/{interview_id}/hr/control",
    summary="HR observer control: skip / mute / unmute / end (P12 tier 1)",
)
async def hr_control(
    interview_id: UUID,
    req: HRControlRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    caller: User = Depends(get_current_user),
) -> dict:
    """Relay an HR observer's control action into the live interview room.

    The HR browser never publishes to the room's data channel (its token is
    subscribe-only) — every control goes through this authenticated route,
    which relays via LiveKit room data to the interview worker and audits
    the action. ``end`` additionally runs the shared end flow: EVALUATING +
    background Inspector, same as the candidate's ``/end``.
    """
    interview = await _get_or_404(session, interview_id)

    # Only the owning HR user may control — the same rule as observing.
    if interview.created_by is not None and interview.created_by != caller.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who created this interview may control it",
        )
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "draft_not_approved",
                    "message": "Draft interview has no live session"},
        )
    if interview.status not in (
        InterviewStatus.SCHEDULED,
        InterviewStatus.IN_PROGRESS,
    ):
        detail = (
            "Interview already completed"
            if interview.status == InterviewStatus.COMPLETED
            else "Interview has no live session to control"
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)

    observer_id = f"hr-{interview_id}"
    await activity_log_service.log(
        session,
        "hr_control",
        interview_id=interview.id,
        actor_type="hr",
        actor_id=observer_id,
        event_data={"action": req.action},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

    if req.action == "end":
        # Shared end flow (candidate /end uses the same helper): flips to
        # EVALUATING, commits the audit above, kicks the Inspector in the
        # background, and broadcasts control:end to the room.
        await _end_session(
            session,
            interview,
            actor_type="hr",
            actor_id=observer_id,
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    else:
        # Relay to the room: the worker applies it (skip → next question,
        # mic → targeted mute/restore). A workerless room simply ignores it.
        # Audit-then-relay (P12 review): commit the audit row BEFORE the
        # relay can fail — a control attempt that 409s (no room) or 502s
        # (LiveKit unreachable) must still leave its trace in the activity
        # log. Only `end` persists its audit inside _end_session's commit.
        await session.commit()
        payload = {
            "skip_question": {"type": "hr:skip_question"},
            "mute_candidate": {"type": "hr:mic", "action": "mute"},
            "unmute_candidate": {"type": "hr:mic", "action": "unmute"},
        }[req.action]
        if not interview.room_name:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Interview has no live session to control",
            )
        try:
            await livekit_service.send_room_data(interview.room_name, payload)
        except Exception:  # noqa: BLE001 - never 500 over a relay failure
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to reach the interview room",
            )

    _ch_system_event(
        event_type="hr_control",
        message="HR observer control action",
        interview_id=str(interview_id),
        event_data={"action": req.action, "actor_id": observer_id},
    )
    return {"ok": True, "action": req.action, "status": interview.status}


# ── HR live questions ────────────────────────────────────────────────────────

MAX_DICTATION_BYTES = 10 * 1024 * 1024


def _check_live_owner(interview: Interview, caller: User) -> None:
    """Same gate as the observer controls: the owning HR user, live session."""
    if interview.created_by is not None and interview.created_by != caller.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who created this interview may add questions",
        )
    if interview.status not in (InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has no live session",
        )


def _raise(exc: hr_questions.HrQuestionError) -> None:
    raise HTTPException(status_code=exc.status, detail=exc.reason) from exc


@router.post(
    "/{interview_id}/hr/questions/transcribe",
    summary="HR live question: speech-to-text of the dictated draft (session language)",
)
async def transcribe_hr_question(
    interview_id: UUID,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    caller: User = Depends(get_current_user),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    _check_live_owner(interview, caller)
    audio = await file.read()
    if not audio:
        raise HTTPException(status_code=422, detail="The recording is empty")
    if len(audio) > MAX_DICTATION_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too long")
    try:
        return await hr_questions.transcribe(
            interview, audio, file.filename or "", file.content_type or ""
        )
    except hr_questions.HrQuestionError as exc:
        _raise(exc)


@router.post(
    "/{interview_id}/hr/questions/polish",
    summary="HR live question: rewrite the draft as one question in the session language",
)
async def polish_hr_question(
    interview_id: UUID,
    req: HrQuestionPolishRequest,
    session: AsyncSession = Depends(get_session),
    caller: User = Depends(get_current_user),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    _check_live_owner(interview, caller)
    try:
        return await hr_questions.polish(interview, req.phase_id, req.text)
    except hr_questions.HrQuestionError as exc:
        _raise(exc)


@router.post(
    "/{interview_id}/hr/questions",
    status_code=status.HTTP_201_CREATED,
    summary="HR live question: queue the reviewed question at the end of a part",
)
async def queue_hr_question(
    interview_id: UUID,
    req: HrQuestionDraft,
    request: Request,
    session: AsyncSession = Depends(get_session),
    caller: User = Depends(get_current_user),
) -> dict:
    """Queue at the END of the chosen part (running or still to come).

    A part that is over, on its last question / last minutes, or not a
    spoken part is refused with 409 and the reason. Orchestrator sessions
    answer at once (``queued``); legacy sessions answer ``pending`` and the
    worker reports the outcome to the observer page (``ui:hr_questions``).
    """
    interview = await _get_or_404(session, interview_id)
    _check_live_owner(interview, caller)
    try:
        result = await hr_questions.queue(interview, req.phase_id, req.text)
    except hr_questions.HrQuestionError as exc:
        await activity_log_service.log(
            session, "hr_question", interview_id=interview.id, actor_type="hr",
            actor_id=f"hr-{interview_id}",
            event_data={"phase_id": req.phase_id, "text": req.text, "rejected": exc.reason},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
        await session.commit()
        _raise(exc)
    await activity_log_service.log(
        session, "hr_question", interview_id=interview.id, actor_type="hr",
        actor_id=f"hr-{interview_id}",
        event_data={"phase_id": req.phase_id, "text": req.text, "id": result["id"],
                    "status": result["status"]},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()
    return result
