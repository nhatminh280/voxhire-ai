"""Answers of an AI-led session and HR's session controls (task 3.13).

- ``POST /{id}/answers``: the voice worker saves each closed answer with its
  exact boundaries (SOW-03 §3.3). A resend of the same attempt is a no-op.
- ``GET /{id}/answers``: the session's answers in the order they were asked.
- ``POST /{id}/resume`` / ``reschedule`` / ``cancel``: SOW-08 — nothing in
  the system ends a session on its own; HR decides. Each is forwarded to the
  Orchestrator when it runs the session; a refusal there is a 409.

Mounted again under ``/sessions/{id}/...`` (see ``__init__``): ``{id}`` is an
interview id (= its first session) or any session id.
"""

import logging
from datetime import UTC, datetime
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import STAFF_ONLY, Principal, interview_access
from app.api.interviews._shared import _get_or_404
from app.api.interviews.generation import _parse_scheduled_at
from app.common.enums import InterviewStatus
from app.databases.session import get_session
from app.models.answer import Answer
from app.models.interview import Interview
from app.schemas.session_control import (
    AnswerListResponse,
    AnswerOut,
    AudioRequest,
    AudioStatus,
    CancelRequest,
    RescheduleRequest,
    SaveAnswerRequest,
    SaveAnswerResponse,
    SessionControlResponse,
)
from app.services import (
    activity_log_service,
    interview_service,
    livekit_service,
    mail_service,
    orchestrator_client,
    people_service,
    tts_cache,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/interviews", tags=["interviews"])

STAFF = Depends(interview_access(candidate=False))
# A session that is over (or not yet approved) cannot be resumed, moved or canceled.
_CLOSED = (InterviewStatus.DRAFT, InterviewStatus.EVALUATING, InterviewStatus.COMPLETED)


def _answer_out(a: Answer) -> AnswerOut:
    return AnswerOut(
        id=a.id,
        question_id=a.question_ref,
        question_text=a.question_text,
        t_question_start=a.t_question_start,
        t_question_end=a.t_question_end,
        t_answer_start=a.t_answer_start,
        t_answer_end=a.t_answer_end,
        transcript=a.transcript,
        end_reason=a.end_reason,
        transcript_status=a.transcript_status,
        created_at=a.created_at,
    )


async def _attempt(session: AsyncSession, sid: UUID, req: SaveAnswerRequest) -> Answer | None:
    return await session.scalar(
        select(Answer).where(
            Answer.session_id == sid,
            Answer.question_ref == req.question_id,
            Answer.t_question_start == req.t_question_start,
        )
    )


@router.post(
    "/{interview_id}/answers",
    response_model=SaveAnswerResponse,
    dependencies=[STAFF_ONLY],
    summary="Save one closed AI-led answer with its boundaries (voice worker)",
)
async def save_answer(
    interview_id: UUID,
    req: SaveAnswerRequest,
    session: AsyncSession = Depends(get_session),
) -> SaveAnswerResponse:
    interview = await _get_or_404(session, interview_id)
    sid = interview.active_session.id
    existing = await _attempt(session, sid, req)
    if existing is not None:  # a resend of the same attempt (SOW-08): applied once
        return SaveAnswerResponse(answer_id=existing.id, duplicate=True)
    answer = Answer(
        session_id=sid,
        question_ref=req.question_id,
        question_text=req.question_text,
        t_question_start=req.t_question_start,
        t_question_end=req.t_question_end,
        t_answer_start=req.t_answer_start,
        t_answer_end=req.t_answer_end,
        transcript=req.transcript,
        end_reason=req.end_reason,
        transcript_status=req.transcript_status,
    )
    session.add(answer)
    try:
        await session.commit()
    except IntegrityError:  # the same attempt landed concurrently
        await session.rollback()
        existing = await _attempt(session, sid, req)
        if existing is None:
            raise
        return SaveAnswerResponse(answer_id=existing.id, duplicate=True)
    return SaveAnswerResponse(answer_id=answer.id)


@router.get(
    "/{interview_id}/answers",
    response_model=AnswerListResponse,
    dependencies=[STAFF_ONLY],
    summary="The session's AI-led answers, in the order the questions were read",
)
async def list_answers(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> AnswerListResponse:
    interview = await _get_or_404(session, interview_id)
    sid = interview.active_session.id
    rows = (
        await session.scalars(
            select(Answer)
            .where(Answer.session_id == sid)
            .order_by(Answer.t_question_start, Answer.created_at)
        )
    ).all()
    return AnswerListResponse(session_id=sid, answers=[_answer_out(a) for a in rows])


# ----- HR controls (SOW-08) --------------------------------------------------


def _hr_only(principal: Principal) -> None:
    if principal.kind != "hr":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who owns this interview may do this",
        )


def _check_open(interview: Interview, action: str) -> None:
    if interview.status in _CLOSED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A {interview.status.value} session cannot be {action}",
        )


async def _forward(interview: Interview, call) -> dict | None:  # call: a coroutine factory
    """Run one Orchestrator call for this session. None: the session is not
    Orchestrator-run, or the Orchestrator has no session for it yet (no
    worker ever started it) — the backend change alone is enough then.
    A refusal (``rejected``) is a 409; unreachable is a 502."""
    if not orchestrator_client.enabled_for(interview):
        return None
    try:
        view = await call()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == status.HTTP_404_NOT_FOUND:
            return None
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Orchestrator error ({exc.response.status_code})",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Orchestrator unreachable; try again"
        ) from exc
    if view.get("rejected"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=view["rejected"][0])
    return view


def _response(interview: Interview, view: dict | None, **extra) -> SessionControlResponse:
    return SessionControlResponse(
        session_id=interview.active_session.id,
        status=interview.status.value,
        fsm_state=(view or {}).get("state"),
        scheduled_at=interview.scheduled_at,
        **extra,
    )


@router.post(
    "/{interview_id}/resume",
    response_model=SessionControlResponse,
    summary="Resume a paused session (HR, or the candidate's 'Continue'); the question is read again",
)
async def resume_session(
    request: Request,
    interview_id: UUID,
    principal: Principal = Depends(interview_access(candidate=True)),
    session: AsyncSession = Depends(get_session),
) -> SessionControlResponse:
    interview = await _get_or_404(session, interview_id)
    _check_open(interview, "resumed")
    if not orchestrator_client.enabled_for(interview):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This session is not run by the Orchestrator: there is nothing to resume",
        )
    # SOW-05: the candidate's "Tiếp tục" after their own blocking ticket counts too.
    by = {"hr": "hr", "candidate": "candidate"}.get(principal.kind, "system")
    view = await _forward(interview, lambda: orchestrator_client.resume_now(interview, by))
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="The session has not started yet"
        )
    await activity_log_service.log(
        session,
        "session_resumed",
        interview_id=interview.id,
        actor_type=principal.kind,
        actor_id=str(principal.user.id) if principal.user else None,
        event_data={"session_id": str(interview.active_session.id), "by": by},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    return _response(interview, view)


@router.post(
    "/{interview_id}/reschedule",
    response_model=SessionControlResponse,
    summary="Move a session to a new time (HR); it continues where it stopped",
)
async def reschedule_session(
    request: Request,
    interview_id: UUID,
    req: RescheduleRequest,
    principal: Principal = STAFF,
    session: AsyncSession = Depends(get_session),
) -> SessionControlResponse:
    _hr_only(principal)
    interview = await _get_or_404(session, interview_id)
    _check_open(interview, "rescheduled")
    when = await _parse_scheduled_at(session, req.scheduled_at)
    if when is None or when <= datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="scheduled_at must be in the future",
        )
    event = {
        "type": "hr_decision",
        "choice": "reschedule",
        "actor": str(principal.user.id),
        "new_scheduled_at": when.timestamp(),
    }
    view = await _forward(interview, lambda: orchestrator_client.send_event_now(interview, event))
    interview.scheduled_at = when
    interview.status = InterviewStatus.SCHEDULED
    if not interview.room_name:  # a session canceled before approval had none
        interview.room_name = livekit_service.room_name_for(interview.active_session.id)
    interview.meeting_url = interview_service.candidate_meeting_url(interview)
    await activity_log_service.log(
        session,
        "session_rescheduled",
        interview_id=interview.id,
        actor_type="hr",
        actor_id=str(principal.user.id),
        event_data={
            "session_id": str(interview.active_session.id),
            "scheduled_at": when.isoformat(),
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    invite = await mail_service.send_interview_invite(interview)  # best-effort, the new time
    # SOW-13 P2: the session's interviewers get the new time and a fresh link.
    await people_service.mail_interviewers(session, interview, interview.active_session)
    return _response(interview, view, invite_email_sent=invite.sent)


@router.post(
    "/{interview_id}/cancel",
    response_model=SessionControlResponse,
    summary="Cancel a session (HR) — the only way a session is canceled",
)
async def cancel_session(
    request: Request,
    interview_id: UUID,
    req: CancelRequest | None = None,
    principal: Principal = STAFF,
    session: AsyncSession = Depends(get_session),
) -> SessionControlResponse:
    _hr_only(principal)
    interview = await _get_or_404(session, interview_id)
    _check_open(interview, "canceled")
    if interview.status == InterviewStatus.CANCELED:
        return _response(interview, None)  # already canceled: nothing to do twice
    event = {"type": "hr_decision", "choice": "cancel", "actor": str(principal.user.id)}
    view = await _forward(interview, lambda: orchestrator_client.send_event_now(interview, event))
    interview.status = InterviewStatus.CANCELED
    await activity_log_service.log(
        session,
        "session_canceled",
        interview_id=interview.id,
        actor_type="hr",
        actor_id=str(principal.user.id),
        event_data={
            "session_id": str(interview.active_session.id),
            "reason": (req.reason if req else None),
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    if interview.room_name:  # the worker leaves without ending; the candidate page closes
        try:
            await livekit_service.send_room_data(interview.room_name, {"type": "control:end"})
        except Exception:  # noqa: BLE001 - best-effort
            logger.warning("control:end for canceled session %s not delivered", interview.id)
    return _response(interview, view)


# ----- pre-synthesised question audio (task 3.14) -----------------------------


@router.post(
    "/{interview_id}/audio",
    response_model=AudioStatus,
    summary="HR: make the questions' audio again, or start the session without it",
)
async def session_audio(
    interview_id: UUID,
    req: AudioRequest,
    principal: Principal = STAFF,
    session: AsyncSession = Depends(get_session),
) -> AudioStatus:
    _hr_only(principal)
    interview = await _get_or_404(session, interview_id)
    if not tts_cache.needs_audio(interview):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This session reads no questions aloud",
        )
    target = interview.active_session
    if req.force:  # SOW-08: only HR may start a session with audio missing
        target.audio = {**(target.audio or {}), "forced": True}
    else:
        target.audio = {**(target.audio or {}), "status": "pending", "error": None}
    await session.commit()
    if not req.force:
        tts_cache.start(target.id)
    return AudioStatus.of(target.audio)


@router.get(
    "/{interview_id}/audio-file",
    dependencies=[STAFF_ONLY],
    response_class=Response,
    responses={200: {"content": {"audio/wav": {}}}},
    summary="One pre-synthesised question (the voice worker plays it)",
)
async def session_audio_file(
    interview_id: UUID,
    key: str = Query(..., max_length=256),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await _get_or_404(session, interview_id)
    if not tts_cache.is_audio_key(key):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Not an audio key")
    try:
        data = await tts_cache.read(key)
    except Exception as exc:  # the worker falls back to live TTS
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such audio") from exc
    return Response(content=data, media_type="audio/wav")
