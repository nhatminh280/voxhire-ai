"""Live-session routes: join token, chat, transcript, editor sync, camera
recordings, room control, proctoring signals, end, and the SSE event stream."""

import asyncio
import json
import os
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
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.interviews._shared import (
    _evaluate_background,
    _get_or_404,
    _sse_queues,
)
from app.common.enums import InterviewStatus
from app.config import settings
from app.databases.session import get_session
from app.schemas.interview import (
    ChatRequest,
    ChatResponse,
    EndInterviewResponse,
    JoinTokenResponse,
    ProctorEventRequest,
    SyncAnswersRequest,
    SyncCodeRequest,
    SyncSandboxRequest,
    TranscriptAppendRequest,
)
from app.schemas.plan import InterviewPlan
from app.services import (
    activity_log_service,
    clickhouse_log_service,
    interview_agent,
    livekit_service,
    recording_service,
)

router = APIRouter(prefix="/interviews", tags=["interviews"])

# Guard detail for live-session endpoints hit by a DRAFT (review-before-link:
# no room or session exists until the draft is approved).
_DRAFT_NO_SESSION_DETAIL = "Draft interview has no live session"


@router.get(
    "/{interview_id}/join-token",
    response_model=JoinTokenResponse,
    summary="Get a LiveKit token to join the interview room",
)
async def join_token(
    request: Request,
    interview_id: UUID,
    identity: str | None = None,
    role: str = "candidate",
    session: AsyncSession = Depends(get_session),
) -> JoinTokenResponse:
    role = (role or "candidate").lower()
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview already completed",
        )
    if interview.status == InterviewStatus.DRAFT:
        # Review-before-link: no room/link exists yet — approve the draft first.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "draft_not_approved",
                "scheduled_at": (
                    interview.scheduled_at.isoformat()
                    if interview.scheduled_at
                    else None
                ),
            },
        )

    # Time gate for interviews not yet in progress. A scheduled interview enforces
    # a slot window around scheduled_at. An instant link (no scheduled_at) is
    # joinable immediately but still expires session_window_minutes after it was
    # created — otherwise it would live forever. A link with no creation timestamp
    # at all is treated as already expired rather than immortal.
    if interview.status == InterviewStatus.SCHEDULED:
        now = datetime.now(timezone.utc)
        window = timedelta(minutes=settings.session_window_minutes)
        open_at: datetime | None = None
        if interview.scheduled_at:
            open_at = interview.scheduled_at - timedelta(minutes=settings.slot_open_buffer_minutes)
            expire_at = interview.scheduled_at + window
        elif interview.created_at:
            expire_at = interview.created_at + window
        else:
            expire_at = now - timedelta(seconds=1)
        if open_at and now < open_at:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "session_not_open",
                    "opens_at": open_at.isoformat(),
                    "scheduled_at": interview.scheduled_at.isoformat(),
                },
            )
        if now > expire_at:
            interview.status = InterviewStatus.CANCELED
            await session.commit()
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail={
                    "code": "session_expired",
                    "expired_at": expire_at.isoformat(),
                    "scheduled_at": (
                        interview.scheduled_at.isoformat()
                        if interview.scheduled_at
                        else None
                    ),
                },
            )

    token_identity = identity or f"{role}-{interview_id}"
    token = livekit_service.create_access_token(
        room=interview.room_name,
        identity=token_identity,
        name=interview.candidate_name or role,
    )

    dispatch_result = None
    is_active = interview.status in (InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS)
    if role == "candidate" and is_active:
        agent_present = await livekit_service.agent_in_room(interview.room_name)
        if not agent_present:
            try:
                dispatch_result = await livekit_service.dispatch_interview_agent(
                    interview.room_name,
                    interview.id,
                    interview.language,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Failed to dispatch interview agent: {exc}",
                ) from exc

    if interview.status == InterviewStatus.SCHEDULED:
        interview.status = InterviewStatus.IN_PROGRESS

    await activity_log_service.log(
        session,
        "interview_joined",
        interview_id=interview.id,
        actor_type=role,
        actor_id=token_identity,
        event_data={"agent_dispatch": dispatch_result},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    return JoinTokenResponse(
        interview_id=interview.id,
        room_name=interview.room_name,
        livekit_url=settings.livekit_public_url,
        token=token,
        identity=token_identity,
        expires_in=settings.livekit_token_ttl,
    )


@router.post(
    "/{interview_id}/chat",
    response_model=ChatResponse,
    summary="Send a message to the mock interview agent",
)
async def chat(
    request: Request,
    interview_id: UUID,
    req: ChatRequest,
    session: AsyncSession = Depends(get_session),
) -> ChatResponse:
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview already completed",
        )

    if interview.status == InterviewStatus.SCHEDULED:
        interview.status = InterviewStatus.IN_PROGRESS
        await session.commit()
        await session.refresh(interview)

    response, is_final, q_num, total_q = interview_agent.process_message(
        str(interview_id), interview, req.message
    )

    # Persist conversation turn to DB so the agent MCP server can read it.
    history: list = list(interview.conversation_history or [])
    if req.message:
        history.append({"role": "candidate", "content": req.message})
    history.append({"role": "agent", "content": response})
    interview.conversation_history = history

    event = "interview_started" if not req.message else "chat_message_sent"
    await activity_log_service.log(
        session,
        event,
        interview_id=interview.id,
        actor_type="candidate",
        event_data={
            "question_number": q_num,
            "total_questions": total_q,
            "is_final": is_final,
            "message_length": len(req.message),
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    if is_final and interview.room_name and interview.plan:
        plan = InterviewPlan.model_validate(interview.plan)
        if plan.assignment_brief:
            try:
                await livekit_service.send_room_data(
                    interview.room_name,
                    {
                        "type": "ui:switch_mode",
                        "mode": "code",
                        "problem": {"assignment_brief": plan.assignment_brief},
                    },
                )
            except Exception:
                pass  # LiveKit unavailable — frontend stays in current mode

    return ChatResponse(
        response=response,
        is_final=is_final,
        question_number=q_num,
        total_questions=total_q,
    )


@router.post(
    "/{interview_id}/end",
    response_model=EndInterviewResponse,
    summary="End the interview; kicks off background report generation (status → EVALUATING)",
)
async def end_interview(
    request: Request,
    interview_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> EndInterviewResponse:
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft interview has no live session to end",
        )

    proctor_logs = await activity_log_service.get_by_type(
        session, interview.id, "proctor_violation"
    )
    proctor_events = [log.event_data for log in proctor_logs if log.event_data]

    interview.status = InterviewStatus.EVALUATING

    await activity_log_service.log(
        session,
        "interview_ended",
        interview_id=interview.id,
        actor_type="candidate",
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    # Fire Inspector Agent in background — /end returns immediately.
    # Frontend subscribes to /{interview_id}/events for the report_ready signal.
    asyncio.create_task(_evaluate_background(interview.id, proctor_events))

    # Tell the room the interview is over. Best-effort.
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name, {"type": "control:end"}
            )
        except Exception:  # noqa: BLE001
            pass

    duration_ms = 0
    if interview.created_at:
        duration_ms = int(
            (datetime.now(timezone.utc) - interview.created_at).total_seconds() * 1000
        )
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(
        None,
        lambda: clickhouse_log_service.log_system_event(
            "interview_ended",
            "Interview ended, evaluation started in background",
            interview_id=interview.id,
            duration_ms=duration_ms,
            event_data={"status": str(interview.status)},
        ),
    )

    return EndInterviewResponse(
        interview_id=interview.id,
        status=interview.status,
        report=None,
    )


@router.get(
    "/{interview_id}/transcript",
    summary="Get the full conversation transcript (for agent MCP tools)",
)
async def get_transcript(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> dict:
    interview = await _get_or_404(session, interview_id)
    return {
        "interview_id": str(interview_id),
        "candidate_name": interview.candidate_name,
        "position": interview.position,
        "status": interview.status,
        "conversation_history": interview.conversation_history or [],
    }


@router.post(
    "/{interview_id}/transcript/append",
    summary="Append one finalized LiveKit voice transcript turn",
)
async def append_transcript_turn(
    interview_id: UUID,
    req: TranscriptAppendRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DRAFT_NO_SESSION_DETAIL,
        )
    history: list = list(interview.conversation_history or [])

    if not req.content.strip():
        return {"ok": True, "turn_count": len(history), "skipped": True}

    turn: dict = {"role": req.role, "content": req.content}
    if req.ts is not None:
        turn["ts"] = req.ts
    # Question-engine tags (P10b): stored additively, omitted when unset so
    # legacy turns round-trip byte-identically.
    if req.phase_id is not None:
        turn["phase_id"] = req.phase_id
    if req.question_id is not None:
        turn["question_id"] = req.question_id
    if req.kind is not None:
        turn["kind"] = req.kind
    history.append(turn)
    interview.conversation_history = history
    await session.commit()

    if req.role == "agent" and interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {"type": "ui:agent_message", "message": req.content},
            )
        except Exception:
            pass

    return {"ok": True, "turn_count": len(history)}


@router.put(
    "/{interview_id}/sync-code",
    summary="Candidate editor pushes current code state (called by frontend)",
)
async def sync_code(
    interview_id: UUID,
    req: SyncCodeRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.current_code = req.code
    await session.commit()
    return {"ok": True}


@router.put(
    "/{interview_id}/sync-sandbox",
    summary="Sandpack project syncs all files to backend (called by frontend)",
)
async def sync_sandbox(
    interview_id: UUID,
    req: SyncSandboxRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.sandbox_files = req.files
    await session.commit()
    return {"ok": True}


@router.put(
    "/{interview_id}/sync-answers",
    summary="Cognitive test syncs the candidate's in-progress answers (called by frontend)",
)
async def sync_answers(
    interview_id: UUID,
    req: SyncAnswersRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.cognitive_answers = req.answers
    await session.commit()
    return {"ok": True}


@router.post(
    "/{interview_id}/recording/chunk",
    summary="Append an in-progress recording chunk (incremental upload during interview)",
)
async def upload_recording_chunk(
    interview_id: UUID,
    file: UploadFile = File(..., description="Raw webm chunk"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _get_or_404(session, interview_id)
    data = await file.read()
    if not data:
        return {"ok": True, "bytes": 0}
    loop = asyncio.get_event_loop()
    bytes_written = await loop.run_in_executor(
        None, recording_service.append_chunk, interview_id, data
    )
    return {"ok": True, "bytes": bytes_written}


@router.post(
    "/{interview_id}/recording",
    summary="Upload the candidate's camera recording (streamed into MinIO)",
)
async def upload_recording(
    request: Request,
    interview_id: UUID,
    file: UploadFile = File(..., description="Recorded session (webm/mp4)"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)

    # Measure length without loading the file — UploadFile spools large bodies
    # to a temp file on disk, so this stays cheap.
    spooled = file.file
    spooled.seek(0, os.SEEK_END)
    length = spooled.tell()
    spooled.seek(0)
    # Allow an empty final blob when periodic chunks have already been deposited
    # to the temp file — upload_recording will combine them.
    chunk_path = recording_service.get_chunk_path(interview_id)
    if length == 0 and not os.path.exists(chunk_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Empty recording"
        )

    content_type = file.content_type or "video/webm"
    loop = asyncio.get_event_loop()
    try:
        object_key = await loop.run_in_executor(
            None,
            recording_service.upload_recording,
            interview_id,
            spooled,
            length,
            content_type,
        )
    except RuntimeError as exc:  # MinIO not initialised
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Recording storage unavailable: {exc}",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to store recording: {exc}",
        ) from exc

    interview.recording_url = object_key
    await activity_log_service.log(
        session,
        "recording_uploaded",
        interview_id=interview_id,
        actor_type="candidate",
        event_data={"bytes": length, "content_type": content_type},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    return {"ok": True, "object_key": object_key}


@router.post(
    "/{interview_id}/switch-mode",
    summary="Agent switches the interview room UI mode (interview ↔ code) via LiveKit",
)
async def switch_mode(
    interview_id: UUID,
    mode: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if mode not in ("interview", "code"):
        return {"ok": False, "error": "mode must be 'interview' or 'code'"}
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DRAFT_NO_SESSION_DETAIL,
        )
    if not interview.room_name:
        return {"ok": False, "error": "No LiveKit room for this interview"}

    payload: dict = {"type": "ui:switch_mode", "mode": mode}
    if mode == "code":
        # Carry the candidate's persisted progress + finished flag so re-entering
        # code mode restores their work instead of resetting the editor.
        payload["finished"] = bool(interview.assignment_finished)
        if interview.current_code is not None:
            payload["current_code"] = interview.current_code
        if interview.sandbox_files:
            payload["sandbox_files"] = interview.sandbox_files
        if interview.cognitive_answers:
            payload["cognitive_answers"] = interview.cognitive_answers
        # Prefer the generated assignment (built in the background after the
        # candidate joined); fall back to the plan's assignment_brief if it is
        # somehow not ready yet.
        if interview.assignment:
            payload["assignment"] = interview.assignment
        elif interview.plan:
            plan = InterviewPlan.model_validate(interview.plan)
            if plan.assignment_brief:
                payload["problem"] = {"assignment_brief": plan.assignment_brief}

    try:
        await livekit_service.send_room_data(interview.room_name, payload)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "mode": mode, "finished": bool(interview.assignment_finished)}


@router.post(
    "/{interview_id}/send-agent-message",
    summary="Agent sends a message to the candidate's interview room via LiveKit",
)
async def send_agent_message(
    interview_id: UUID,
    req: ChatRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DRAFT_NO_SESSION_DETAIL,
        )
    if not interview.room_name:
        return {"ok": False, "error": "No LiveKit room for this interview"}

    # Save to conversation history so it shows in transcript.
    history: list = list(interview.conversation_history or [])
    history.append({"role": "agent", "content": req.message})
    interview.conversation_history = history
    await session.commit()

    try:
        await livekit_service.send_room_data(
            interview.room_name,
            {"type": "ui:agent_message", "message": req.message},
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True}


@router.post(
    "/{interview_id}/proctor-event",
    summary="Candidate browser reports a proctoring / anti-cheat signal",
)
async def proctor_event(
    request: Request,
    interview_id: UUID,
    req: ProctorEventRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Record an anti-cheat signal and forward it to the live interview agent.

    The candidate's browser detects a secondary monitor, a tab switch, or the
    candidate looking away, and POSTs it here. We persist it to the activity log
    (so the Inspector can factor integrity into the report) and broadcast it to
    the LiveKit room so the interview agent can react in real time.
    """
    interview = await _get_or_404(session, interview_id)

    event_data = {
        "kind": req.kind,
        "severity": req.severity,
        "detail": req.detail,
        "ts": req.ts,
    }
    await activity_log_service.log(
        session,
        "proctor_violation",
        interview_id=interview.id,
        actor_type="candidate",
        event_data=event_data,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    # Notify the interview agent (also a room participant) so it can react live.
    # Broadcast is fine — the candidate UI ignores this message type.
    if not interview.room_name:
        return {"ok": True, "notified": False}
    try:
        await livekit_service.send_room_data(
            interview.room_name,
            {"type": "proctor:violation", **event_data},
        )
    except Exception as exc:  # noqa: BLE001 - notification is best-effort
        return {"ok": True, "notified": False, "error": str(exc)}

    return {"ok": True, "notified": True}


@router.get(
    "/{interview_id}/events",
    summary="SSE stream — 'plan_ready' when a draft's background planning lands, 'report_ready' when the evaluation report is ready",
)
async def interview_events(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> StreamingResponse:
    await _get_or_404(session, interview_id)
    key = str(interview_id)

    queue: asyncio.Queue = asyncio.Queue()
    _sse_queues.setdefault(key, []).append(queue)

    async def _stream():
        try:
            yield 'data: {"event": "connected"}\n\n'
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=30)
                    yield f"data: {json.dumps(msg)}\n\n"
                    if msg.get("event") == "report_ready":
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            subs = _sse_queues.get(key, [])
            if queue in subs:
                subs.remove(queue)
            if not subs:
                _sse_queues.pop(key, None)

    return StreamingResponse(_stream(), media_type="text/event-stream")
