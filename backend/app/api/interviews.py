import asyncio
import json
import logging
import os
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, require_hr_or_service
from app.common.enums import InterviewStatus
from app.config import settings
from app.databases.session import SessionLocal, get_session
from app.models.interview import Interview
from app.models.user import User
from app.schemas.interview import (
    ChatRequest,
    ChatResponse,
    CodeAssistRequest,
    CodeAssistResponse,
    EndInterviewResponse,
    GenerateLinkResponse,
    InterviewDetail,
    InterviewSummary,
    JoinTokenResponse,
    ProctorEventRequest,
    ReportResponse,
    ResendInviteResponse,
    RunCodeRequest,
    RunCodeResponse,
    SetAssistantRequest,
    SlotInfo,
    SlotsResponse,
    SyncAnswersRequest,
    SyncCodeRequest,
    SyncSandboxRequest,
    TranscriptAppendRequest,
)
from app.schemas.assignment import (
    Assignment,
    AssignmentType,
    CodingAssistantRequest,
    GenerateAssignmentRequest,
    SubmitAssignmentRequest,
)
from app.schemas.plan import InterviewPlan, TestCase
from app.services import (
    activity_log_service,
    assignment_agent,
    clickhouse_log_service,
    coding_assistant_service,
    conversation_log_service,
    inspector_agent,
    interview_agent,
    interview_service,
    livekit_service,
    mail_service,
    recording_service,
    slot_service,
    report_storage,
)

# ClickHouse logging is optional: clickhouse-connect may be absent or the server
# unreachable. Import defensively so the API never fails to load over logging.
try:
    from app.services import log_service
except Exception:  # noqa: BLE001
    log_service = None


def _ch_system_event(**kwargs) -> None:
    if log_service is None:
        return
    try:
        log_service.log_system_event(**kwargs)
    except Exception:  # noqa: BLE001 - logging must never break a request
        pass


def _ch_testcase(**kwargs) -> None:
    if log_service is None:
        return
    try:
        log_service.log_testcase_execution(**kwargs)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# SSE — per-interview event queues.
# Multiple tabs can subscribe; each gets its own Queue.
# ---------------------------------------------------------------------------
_sse_queues: dict[str, list[asyncio.Queue]] = {}


async def _notify_report_ready(interview_id: str) -> None:
    for q in _sse_queues.get(interview_id, []):
        await q.put({"event": "report_ready", "interview_id": interview_id})


async def _evaluate_background(
    interview_id: UUID, proctor_events: list[dict]
) -> None:
    """Inspector Agent runs here; called via asyncio.create_task from /end."""
    try:
        async with SessionLocal() as session:
            interview = await session.get(Interview, interview_id)
            if interview is None:
                logger.error(
                    "_evaluate_background: interview %s not found", interview_id
                )
                return

            report, report_path = await inspector_agent.generate_report(
                interview, proctor_events=proctor_events
            )
            interview.report = report
            interview.report_path = report_path
            interview.status = InterviewStatus.COMPLETED
            await session.commit()

        await _notify_report_ready(str(interview_id))

    except Exception:  # noqa: BLE001
        # NO mock report and NO FAILED status — stay in EVALUATING so the UI shows
        # "scoring" (pending) and waits for the real Inspector. Call /end again to
        # retry once the Inspector is available.
        logger.exception(
            "_evaluate_background failed for interview %s — staying EVALUATING "
            "(pending, no mock)", interview_id
        )


router = APIRouter(prefix="/interviews", tags=["interviews"])


async def _get_or_404(session: AsyncSession, interview_id: UUID) -> Interview:
    interview = await session.get(Interview, interview_id)
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Interview not found"
        )
    return interview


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
    # Scheduled interviews expire session_window_minutes past their slot.
    await session.execute(
        update(Interview)
        .where(
            Interview.status == InterviewStatus.SCHEDULED,
            Interview.scheduled_at.isnot(None),
            Interview.scheduled_at + expire_window < now,
        )
        .values(status=InterviewStatus.CANCELED)
    )
    # Instant links (no scheduled_at) expire session_window_minutes past creation;
    # a row with no creation timestamp is expired outright rather than immortal.
    await session.execute(
        update(Interview)
        .where(
            Interview.status == InterviewStatus.SCHEDULED,
            Interview.scheduled_at.is_(None),
            or_(
                Interview.created_at.is_(None),
                Interview.created_at + expire_window < now,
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
    response_model=InterviewDetail,
    summary="Get interview details",
)
async def get_interview(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> Interview:
    return await _get_or_404(session, interview_id)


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


@router.post(
    "/{interview_id}/run-code",
    response_model=RunCodeResponse,
    summary="Execute candidate Python code (MVP: subprocess with 10s timeout)",
)
async def run_code(
    request: Request,
    interview_id: UUID,
    req: RunCodeRequest,
    session: AsyncSession = Depends(get_session),
) -> RunCodeResponse:
    interview = await _get_or_404(session, interview_id)

    if req.language != "python":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only Python is supported in MVP",
        )

    loop = asyncio.get_event_loop()
    started = time.perf_counter()
    result = await loop.run_in_executor(None, _execute_python, req.code)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    # ClickHouse: total code-run runtime + per-test-case results (non-fatal).
    submission_id = uuid4()

    def _log_run_to_clickhouse() -> None:
        clickhouse_log_service.log_system_event(
            "code_run",
            f"Code executed in {elapsed_ms}ms",
            interview_id=interview_id,
            duration_ms=elapsed_ms,
            event_data={
                "language": req.language,
                "tests_passed": result.tests_passed,
                "tests_total": result.tests_total,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
            },
        )
        for tr in result.test_results:
            clickhouse_log_service.log_testcase_execution(
                interview_id,
                submission_id,
                testcase_id=tr.label,
                language=req.language,
                input="",
                expected_output=tr.expected,
                actual_output=tr.got,
                status="passed" if tr.passed else "failed",
                execution_time_ms=0,
                error_message="" if tr.passed else tr.got,
            )

    await loop.run_in_executor(None, _log_run_to_clickhouse)

    # Persist run result so agent MCP tools can read it.
    interview.last_run_result = {
        "stdout": result.stdout,
        "stderr": result.stderr,
        "exit_code": result.exit_code,
        "timed_out": result.timed_out,
        "tests_passed": result.tests_passed,
        "tests_total": result.tests_total,
        "test_results": [r.model_dump() for r in result.test_results],
    }

    await activity_log_service.log(
        session,
        "code_executed",
        interview_id=interview_id,
        actor_type="candidate",
        event_data={
            "language": req.language,
            "code_length": len(req.code),
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "tests_passed": result.tests_passed,
            "tests_total": result.tests_total,
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    # Per-test-case results into ClickHouse (interview_id stands in as the
    # submission id until a CodingSubmission record is persisted).
    for r in result.test_results:
        _ch_testcase(
            interview_id=interview_id,
            submission_id=interview_id,
            testcase_id=r.label,
            language=req.language,
            input="",
            expected_output=r.expected,
            actual_output=r.got,
            status="passed" if r.passed else "failed",
        )

    return result


def _execute_python(code: str) -> RunCodeResponse:
    """Run candidate Python code as-is (MVP: subprocess, 10s timeout).

    Auto-grading against test cases was dropped when the plan moved to narrative
    briefs (the coding task lives in ``assignment_brief`` markdown, with no
    machine-readable test_cases). This just runs the code and returns
    stdout/stderr so the candidate can iterate.
    """
    with tempfile.NamedTemporaryFile(
        suffix=".py", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write(code)
        tmp_path = f.name

    try:
        proc = subprocess.run(
            ["python3", tmp_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return RunCodeResponse(
            stdout=proc.stdout[:10_000],
            stderr=proc.stderr[:10_000],
            exit_code=proc.returncode,
        )
    except subprocess.TimeoutExpired:
        return RunCodeResponse(
            stdout="",
            stderr="Execution timed out (10s limit).",
            exit_code=1,
            timed_out=True,
        )
    finally:
        os.unlink(tmp_path)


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
    history: list = list(interview.conversation_history or [])

    if not req.content.strip():
        return {"ok": True, "turn_count": len(history), "skipped": True}

    turn: dict = {"role": req.role, "content": req.content}
    if req.ts is not None:
        turn["ts"] = req.ts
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
    "/{interview_id}/code-assist",
    response_model=CodeAssistResponse,
    summary="Ask the in-editor coding assistant (candidate-facing AI chat)",
)
async def code_assist(
    request: Request,
    interview_id: UUID,
    req: CodeAssistRequest,
    session: AsyncSession = Depends(get_session),
) -> CodeAssistResponse:
    interview = await _get_or_404(session, interview_id)
    if not interview.assistant_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The coding assistant is disabled for this interview.",
        )

    started = time.perf_counter()
    try:
        data = await coding_assistant_service.get_assistant_reply(
            interview, req.messages, req.code, req.language
        )
    except Exception as exc:  # noqa: BLE001 - any failure surfaces as 502
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Coding assistant unavailable: {exc}",
        ) from exc
    latency_ms = int((time.perf_counter() - started) * 1000)

    reply = data.get("reply", "")
    # Log the exchange (question + reply + prompt + tokens) to Postgres so HR
    # can review how the candidate used the chatbot.
    last_question = next(
        (m.content for m in reversed(req.messages) if m.role == "user"), ""
    )
    await conversation_log_service.log_assistant_exchange(
        session,
        interview_id,
        question=last_question,
        reply=reply,
        ai_prompt=data.get("prompt"),
        model=data.get("model"),
        tokens_input=int(data.get("tokens_input", 0) or 0),
        tokens_output=int(data.get("tokens_output", 0) or 0),
        latency_ms=latency_ms,
    )

    await activity_log_service.log(
        session,
        "code_assist_requested",
        interview_id=interview_id,
        actor_type="candidate",
        event_data={
            "message_count": len(req.messages),
            "tokens_input": int(data.get("tokens_input", 0) or 0),
            "tokens_output": int(data.get("tokens_output", 0) or 0),
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    return CodeAssistResponse(reply=reply)


@router.post(
    "/{interview_id}/set-assistant",
    summary="Enable/disable the candidate's coding assistant (called by the agent)",
)
async def set_assistant(
    interview_id: UUID,
    req: SetAssistantRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.assistant_enabled = req.enabled
    await session.commit()

    # Push the new state to the candidate's browser in real time.
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {"type": "ui:assistant_toggle", "enabled": req.enabled},
            )
        except Exception:
            pass  # LiveKit unavailable — frontend reconciles on next load

    return {"ok": True, "assistant_enabled": req.enabled}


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


@router.post(
    "/{interview_id}/generate-assignment",
    response_model=Assignment,
    summary="Generate a coding/cognitive assignment (Code Assignment Agent)",
)
async def generate_assignment(
    request: Request,
    interview_id: UUID,
    req: GenerateAssignmentRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> Assignment:
    interview = await _get_or_404(session, interview_id)
    overrides = req or GenerateAssignmentRequest()

    assignment = await assignment_agent.generate_assignment(
        interview,
        track=overrides.track,
        coding_mode=overrides.coding_mode,
        level=overrides.level,
    )

    interview.assignment = assignment.model_dump(mode="json")
    # A freshly generated assignment starts clean: drop any prior in-progress
    # work / result and unlock the editor.
    interview.current_code = None
    interview.sandbox_files = None
    interview.cognitive_answers = None
    interview.assignment_result = None
    interview.assignment_finished = False
    if assignment.type == AssignmentType.coding and assignment.coding:
        interview.coding_assistant_enabled = assignment.coding.ai_assistant_enabled

    coding_mode = assignment.coding.mode.value if assignment.coding else None
    await activity_log_service.log(
        session,
        "assignment_generated",
        interview_id=interview.id,
        actor_type="system",
        event_data={
            "type": assignment.type.value,
            "source": assignment.source,
            "coding_mode": coding_mode,
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="assignment_generated",
        message=f"Assignment generated ({assignment.type.value})",
        interview_id=interview.id,
        event_data={"type": assignment.type.value, "coding_mode": coding_mode},
    )

    # Push to the candidate's room so the UI switches to the assignment view.
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {
                    "type": "ui:switch_mode",
                    "mode": "code",
                    "finished": False,
                    "assignment": assignment.model_dump(mode="json"),
                },
            )
        except Exception:
            pass  # LiveKit unavailable — frontend stays in current mode

    return assignment


@router.get(
    "/{interview_id}/coding-assistant",
    summary="Get whether the AI coding assistant is enabled for this interview",
)
async def get_coding_assistant(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> dict:
    interview = await _get_or_404(session, interview_id)
    return {
        "interview_id": str(interview_id),
        "enabled": bool(interview.coding_assistant_enabled),
    }


@router.post(
    "/{interview_id}/coding-assistant",
    summary="Enable/disable the in-machine AI coding assistant (MCP tool target)",
)
async def set_coding_assistant(
    request: Request,
    interview_id: UUID,
    req: CodingAssistantRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    interview.coding_assistant_enabled = req.enabled

    await activity_log_service.log(
        session,
        "coding_assistant_toggled",
        interview_id=interview.id,
        actor_type="agent",
        event_data={"enabled": req.enabled},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="coding_assistant_toggled",
        message=f"Coding assistant {'enabled' if req.enabled else 'disabled'}",
        interview_id=interview.id,
        event_data={"enabled": req.enabled},
    )

    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name,
                {"type": "ui:coding_assistant", "enabled": req.enabled},
            )
        except Exception:
            pass

    return {"interview_id": str(interview_id), "enabled": req.enabled, "applied": True}


@router.post(
    "/{interview_id}/submit-assignment",
    summary="Submit the candidate's assignment answers (coding code or cognitive answers)",
)
async def submit_assignment(
    request: Request,
    interview_id: UUID,
    req: SubmitAssignmentRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)

    if req.type == "cognitive":
        questions = (
            ((interview.assignment or {}).get("cognitive") or {}).get("questions") or []
        )
        answers = req.answers or []
        correct = sum(
            1
            for i, q in enumerate(questions)
            if i < len(answers) and answers[i] == q.get("answer")
        )
        total = len(questions)
        result = {
            "type": "cognitive",
            "answers": answers,
            "correct": correct,
            "total": total,
            "score": round(correct / total, 4) if total else 0.0,
        }
    elif req.type == "sandbox":
        result = {
            "type": "sandbox",
            "files": req.files or interview.sandbox_files or {},
        }
    else:
        result = {
            "type": "coding",
            "code": req.code,
            "language": req.language,
            "last_run_result": interview.last_run_result,
        }

    interview.assignment_result = result
    # Lock the assignment: the editor becomes read-only and the agent must not
    # reopen it for editing once the candidate has submitted.
    interview.assignment_finished = True

    await activity_log_service.log(
        session,
        "assignment_submitted",
        interview_id=interview.id,
        actor_type="candidate",
        event_data={"type": req.type, "score": result.get("score")},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()

    _ch_system_event(
        event_type="assignment_submitted",
        message=f"Assignment submitted ({req.type})",
        interview_id=interview.id,
        event_data={"type": req.type, "score": result.get("score")},
    )

    return {"ok": True, **result}


@router.get(
    "/{interview_id}/report",
    response_model=ReportResponse,
    summary="Fetch the evaluation report",
)
async def get_report(
    request: Request,
    interview_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> ReportResponse:
    interview = await _get_or_404(session, interview_id)
    if interview.created_by is not None and interview.created_by != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    if not interview.report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not generated yet. Call /end first.",
        )

    await activity_log_service.log(
        session,
        "report_viewed",
        interview_id=interview.id,
        actor_type="hr",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    return ReportResponse(
        interview_id=interview.id,
        status=interview.status,
        report=interview.report,
        report_path=interview.report_path,
    )


@router.get(
    "/{interview_id}/report.pdf",
    summary="Download the evaluation report as a polished PDF",
)
async def get_report_pdf(
    interview_id: UUID,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> Response:
    interview = await _get_or_404(session, interview_id)
    if interview.created_by is not None and interview.created_by != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    key = interview.report_path
    if not key or not key.endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PDF report not available (interview not ended yet, or the report is a mock).",
        )
    try:
        pdf_bytes = report_storage.download_report(key)
    except Exception:  # noqa: BLE001 - missing object / storage error → treat as no PDF yet
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PDF report not available (interview not ended yet, or the report is a mock).",
        )
    safe_name = (interview.candidate_name or str(interview_id)).replace(" ", "_")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="evaluation-{safe_name}.pdf"'
        },
    )


@router.get(
    "/{interview_id}/events",
    summary="SSE stream — fires 'report_ready' when the evaluation report is ready",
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
