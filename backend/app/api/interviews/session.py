"""Live-session routes: join token, chat, transcript, editor sync, camera
recordings, room control, proctoring signals, end, and the SSE event stream."""

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CANDIDATE_OR_STAFF,
    PARTICIPANT_OR_STAFF,
    STAFF_ONLY,
    Principal,
    get_current_user_optional,
    interview_access,
    require_hr_or_service,
)
from app.api.interviews._shared import (
    _ch_system_event,
    _end_session,
    _get_or_404,
    _notify_event,
    _sse_queues,
)
from app.common.enums import InterviewStatus, ParticipantRole, SessionMode, SessionType
from app.config import settings
from app.databases.session import get_session
from app.models.session import SessionParticipant
from app.models.user import User
from app.schemas.interview import (
    CandidateInterviewView,
    ChatRequest,
    EndInterviewResponse,
    JoinTokenResponse,
    ProctorEventRequest,
    SyncAnswersRequest,
    SyncCodeRequest,
    SyncSandboxRequest,
    TranscriptAppendRequest,
    UiCommandRequest,
)
from app.schemas.plan import InterviewPlan
from app.services import (
    activity_log_service,
    batch_stt,
    candidate_session,
    candidate_view,
    integrity_service,
    livekit_service,
    media_remux,
    orchestrator_client,
    problem_service,
    recording_parts,
    recording_service,
    snapshot_service,
    ticket_service,
    tts_cache,
)

router = APIRouter(prefix="/interviews", tags=["interviews"])

# Guard detail for live-session endpoints hit by a DRAFT (review-before-link:
# no room or session exists until the draft is approved).
_DRAFT_NO_SESSION_DETAIL = "Draft interview has no live session"
# Shared detail for room-relay endpoints called before a room was minted.
_NO_ROOM_DETAIL = "No LiveKit room for this interview"


# Join roles a token can be minted for (P12). Anything else is rejected: a
# caller-supplied role used to flow straight into the token identity, so
# role="agent" would mint an "agent-…" identity the worker's sender checks
# trust. The role list and the server-chosen identities below are the two
# halves of the P12 spoofing fix — the worker keys trust off identity
# prefixes, so no caller-supplied string may reach a token identity.
_JOIN_ROLES = ("candidate", "hr")
_OBSERVER_NAME = "HR observer"


def _require_hr_observer(
    interview,
    caller: User | None,
) -> None:
    """P12 tier-1 gate for the HR observer join: JWT + owning HR + live status.

    Raises 401 (no/invalid JWT), 403 (not the owning HR), or 409 (no live
    session to observe — completed, evaluating, or canceled).
    """
    if caller is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="HR observer join requires authentication",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if interview.created_by is not None and interview.created_by != caller.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who created this interview may observe it",
        )
    if interview.status not in (
        InterviewStatus.SCHEDULED,
        InterviewStatus.IN_PROGRESS,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has no live session to observe",
        )


async def _enforce_session_window(
    interview,
    session: AsyncSession,
    role: str,
) -> None:
    """Time gate for SCHEDULED interviews (candidate join window, P12).

    A scheduled interview enforces a slot window around scheduled_at. An
    instant link (no scheduled_at) is joinable immediately but still expires
    session_window_minutes after it was created — otherwise it would live
    forever. A link with no creation timestamp at all is treated as already
    expired rather than immortal. The candidate may only join inside the
    window; the HR observer may join early (an empty room is harmless —
    subscribe-only token) but shares the expiry flip.
    """
    now = datetime.now(timezone.utc)
    window = timedelta(minutes=settings.session_window_minutes)
    open_at: datetime | None = None
    if interview.scheduled_at:
        open_at = interview.scheduled_at - timedelta(
            minutes=settings.slot_open_buffer_minutes
        )
        expire_at = interview.scheduled_at + window
    elif interview.created_at:
        expire_at = interview.created_at + window
    else:
        expire_at = now - timedelta(seconds=1)
    if role == "candidate" and open_at and now < open_at:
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


async def _dispatch_candidate_agent(interview) -> dict | None:
    """Ensure the interview worker is in the room (candidate join only, P12).

    502s when dispatch is attempted and fails; None when the agent is already
    present. The HR observer join never dispatches — the worker belongs to
    the candidate's session.
    """
    agent_present = await livekit_service.agent_in_room(interview.room_name)
    if agent_present:
        return None
    try:
        return await livekit_service.dispatch_interview_agent(
            interview.room_name,
            interview.active_session.id,  # the worker drives this session
            interview.language,
            integrity_notice=(interview.active_session.structure or {}).get(
                "integrity_notice", "counter"
            ),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to dispatch interview agent: {exc}",
        ) from exc


async def _mint_observer_join(
    interview,
    session: AsyncSession,
    request: Request,
    caller: User | None,
    interview_id: UUID,
) -> JoinTokenResponse:
    """Mint + log the HR observer join (P12 tier 1; subscribe-only token).

    The observer identity is ALWAYS server-chosen (never the client's
    ``identity`` param): the worker's sender checks key off the "hr-" prefix,
    so a caller-picked identity must not reach the room. Never dispatches the
    worker and never flips the SCHEDULED→IN_PROGRESS status.
    """
    token_identity = f"hr-{interview_id}"
    token = livekit_service.create_observer_token(
        room=interview.room_name,
        identity=token_identity,
        name=(caller.email or _OBSERVER_NAME) if caller else _OBSERVER_NAME,
        mode=interview.active_session.mode,  # D19: hidden unless human-led
    )
    await activity_log_service.log(
        session,
        "interview_joined",
        interview_id=interview.id,
        actor_type="hr",
        actor_id=token_identity,
        event_data={"observer": True},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()
    _ch_system_event(
        event_type="hr_observer_joined",
        message="HR observer joined the interview room",
        interview_id=str(interview.id),
        event_data={"identity": token_identity},
    )
    return JoinTokenResponse(
        interview_id=interview.id,
        room_name=interview.room_name,
        livekit_url=settings.livekit_public_url,
        token=token,
        identity=token_identity,
        expires_in=settings.livekit_token_ttl,
    )


async def _interviewer_waiting(session: AsyncSession, session_id: UUID) -> bool:
    """Whether an interviewer has joined this session's call (SOW-13 P2)."""
    joined = await session.scalar(
        select(SessionParticipant.id)
        .where(
            SessionParticipant.session_id == session_id,
            SessionParticipant.role == ParticipantRole.INTERVIEWER,
            SessionParticipant.joined_at.is_not(None),
        )
        .limit(1)
    )
    return joined is not None


def _guard_joinable_status(interview) -> None:
    """Shared join guards: COMPLETED → 409, DRAFT → 403 (review-before-link).

    The HR observer path re-checks status in _require_hr_observer, but these
    two guards also cover the candidate join unchanged.
    """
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


@router.get(
    "/{interview_id}/candidate-view",
    response_model=CandidateInterviewView,
    dependencies=[CANDIDATE_OR_STAFF],
    summary="The candidate room's view of an interview (no plan text, report or CV)",
)
async def get_candidate_view(
    interview_id: UUID, session: AsyncSession = Depends(get_session)
) -> CandidateInterviewView:
    interview = await _get_or_404(session, interview_id)
    return candidate_view.build(interview)


@router.get(
    "/{interview_id}/join-token",
    # Candidate link token / owning HR / service key; role=hr additionally
    # needs the HR JWT itself (caller, checked by _require_hr_observer).
    dependencies=[CANDIDATE_OR_STAFF],
    response_model=JoinTokenResponse,
    summary="Get a LiveKit token to join the interview room",
)
async def join_token(
    request: Request,
    interview_id: UUID,
    role: str = "candidate",
    session: AsyncSession = Depends(get_session),
    caller: User | None = Depends(get_current_user_optional),
    x_candidate_session: str | None = Header(None, alias="X-Candidate-Session"),
) -> JoinTokenResponse:
    role = (role or "candidate").lower()
    if role not in _JOIN_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"role must be one of {list(_JOIN_ROLES)}",
        )
    interview = await _get_or_404(session, interview_id)
    if role == "hr":
        # HR observer (P12 tier 1): JWT + owning HR + a live session. Runs
        # before the shared status gates below so an unauthenticated caller
        # never learns the interview's state.
        _require_hr_observer(interview, caller)
    _guard_joinable_status(interview)

    # Time gate for interviews not yet in progress (see _enforce_session_window).
    # A human-led call whose interviewer is already in the room lets the
    # candidate in whenever they arrive: the interviewer decides, the clock
    # does not cancel (SOW-13, SOW-08 D12).
    if interview.status == InterviewStatus.SCHEDULED and not (
        role == "candidate"
        and interview.session_mode == SessionMode.HUMAN_LED
        and await _interviewer_waiting(session, interview.active_session.id)
    ):
        await _enforce_session_window(interview, session, role)

    if role == "hr":
        return await _mint_observer_join(
            interview, session, request, caller, interview_id
        )

    # One candidate session at a time: a page that does not hold the live
    # lease gets no room token (it must acquire / take over first).
    if caller is None and not candidate_session.may_write(interview, x_candidate_session):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "session_active",
                "message": "This interview is already open in another tab or device.",
            },
        )

    # Server-chosen identity ALWAYS (P12): the worker's sender-trust checks
    # key off the "hr-"/"agent-"/"candidate-" prefixes, and this token is
    # publish-capable — a caller-supplied identity (e.g. "?identity=hr-x")
    # used to mint a trusted identity for the asking. No caller string may
    # reach the room as an identity.
    token_identity = f"{role}-{interview_id}"
    # SOW-13 P4: a human-led session is a two-way call with no AI worker —
    # the candidate publishes camera + mic + data (the shared notepad).
    human_led = interview.active_session.mode == SessionMode.HUMAN_LED
    mint = (
        livekit_service.create_call_token
        if human_led
        else livekit_service.create_access_token
    )
    token = mint(
        room=interview.room_name,
        identity=token_identity,
        name=interview.candidate_name or role,
    )

    dispatch_result = None
    is_active = interview.status in (InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS)
    if role == "candidate" and is_active and not tts_cache.ready(interview):
        # SOW-08: an AI-led session never starts with its questions' audio
        # still missing (HR sees "audio pending" and may force the start).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "audio_pending",
                "message": "The interview is being prepared. Please try again in a minute.",
            },
        )
    if role == "candidate" and is_active:
        # Session start: freeze the structure before the worker reads it (2.7).
        await snapshot_service.ensure_snapshot(session, interview)
        if not human_led:  # a human-led call never gets the AI worker (P4)
            dispatch_result = await _dispatch_candidate_agent(interview)

    # The SCHEDULED→IN_PROGRESS flip marks the CANDIDATE having joined — an
    # HR observer join must never flip it (P12: explicitly candidate-only).
    if role == "candidate" and interview.status == InterviewStatus.SCHEDULED:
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


# ── One candidate session at a time (the session lease) ──────────────────────

CANDIDATE_LEASE = Depends(interview_access(candidate=True, check_session=False))


class CandidateSessionRequest(BaseModel):
    session_id: str = Field(..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    takeover: bool = False


@router.post(
    "/{interview_id}/candidate-session",
    dependencies=[CANDIDATE_LEASE],
    summary="Candidate page: take the one-session lease (or take over another tab)",
)
async def acquire_candidate_session(
    request: Request,
    interview_id: UUID,
    req: CandidateSessionRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """409 ``session_active`` while another tab/device holds a live lease,
    unless ``takeover``: then the old page is kicked from the room and its
    later writes are refused; the takeover is in the activity log."""
    interview = await _get_or_404(session, interview_id)
    result = candidate_session.acquire(interview, req.session_id, takeover=req.takeover)
    if not result["acquired"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "session_active",
                "message": "This interview is already open in another tab or device.",
            },
        )
    if result["took_over"]:
        await activity_log_service.log(
            session,
            "candidate_session_takeover",
            interview_id=interview.id,
            actor_type="candidate",
            event_data={"from": result["took_over"][:8], "to": req.session_id[:8]},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    await session.commit()
    if result["took_over"] and interview.room_name:
        try:  # best effort: the old page also learns it from its heartbeat
            await livekit_service.remove_participant(
                interview.room_name, f"candidate-{interview_id}"
            )
        except Exception:  # noqa: BLE001 - not in the room / LiveKit down
            pass
    return {
        "session_id": req.session_id,
        "lease_ttl_s": candidate_session.LEASE_TTL_S,
        "took_over": bool(result["took_over"]),
    }


@router.post(
    "/{interview_id}/candidate-session/heartbeat",
    dependencies=[CANDIDATE_LEASE],
    summary="Candidate page: renew the one-session lease",
)
async def renew_candidate_session(
    interview_id: UUID,
    req: CandidateSessionRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    if not candidate_session.renew(interview, req.session_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "session_superseded",
                "message": "This interview is open in another tab or device.",
            },
        )
    await session.commit()
    return {"ok": True}


@router.post(
    "/{interview_id}/candidate-session/release",
    dependencies=[CANDIDATE_LEASE],
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Candidate page: drop the lease on page hide (sendBeacon, ?ct=)",
)
async def release_candidate_session(
    interview_id: UUID,
    req: CandidateSessionRequest,
    session: AsyncSession = Depends(get_session),
) -> None:
    interview = await _get_or_404(session, interview_id)
    if candidate_session.release(interview, req.session_id):
        await session.commit()


@router.post(
    "/{interview_id}/end",
    dependencies=[CANDIDATE_OR_STAFF],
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

    # Shared end flow (P12): the HR hr/control `end` action runs the same
    # body with actor_type="hr".
    await _end_session(
        session,
        interview,
        actor_type="candidate",
        ip_address=request.client.host if request.client else None,
    )

    return EndInterviewResponse(
        interview_id=interview.id,
        status=interview.status,
        report=None,
    )


@router.get(
    "/{interview_id}/transcript",
    dependencies=[CANDIDATE_OR_STAFF],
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
    dependencies=[STAFF_ONLY],
    summary="Append one finalized LiveKit voice transcript turn",
)
async def append_transcript_turn(
    interview_id: UUID,
    req: TranscriptAppendRequest,
    session: AsyncSession = Depends(get_session),
    x_service_key: str | None = Header(None, alias="X-Service-Key"),
) -> dict:
    # "hr" turns (P14 tier 2) are the worker sidecar's voice — a trusted
    # operator remark the inspector treats as session context. The append
    # route itself is unauthenticated (the candidate's worker path), so the
    # hr role is service-key-gated: a candidate holding the meeting URL can
    # fabricate agent/candidate turns (pre-existing posture) but never a
    # trusted "hr" one.
    if req.role == "hr":
        key = settings.internal_service_key
        if not key or x_service_key != key:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="hr transcript turns require the internal service key",
            )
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
    # Who issued a skip (P12, additive): "engine" (silence auto-skip) or
    # "hr" (observer pressed Skip). Omitted when unset.
    if req.by is not None:
        turn["by"] = req.by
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
    dependencies=[CANDIDATE_OR_STAFF],
    summary="Candidate editor pushes current code state (called by frontend)",
)
async def sync_code(
    interview_id: UUID,
    req: SyncCodeRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    # Multi-problem mode: 409 for a stale / already-submitted problem (B3b).
    index = problem_service.resolve_index(interview, req.problem_index)
    interview.current_code = req.code
    await session.commit()
    # B2: the FSM auto-submits a problem on its deadline from the latest
    # snapshot, so every sync is forwarded (background, never blocks).
    orchestrator_client.forward_event(
        interview,
        orchestrator_client.with_index({"type": "code_snapshot", "code": req.code}, index),
    )
    return {"ok": True}


@router.put(
    "/{interview_id}/sync-sandbox",
    dependencies=[CANDIDATE_OR_STAFF],
    summary="Sandpack project syncs all files to backend (called by frontend)",
)
async def sync_sandbox(
    interview_id: UUID,
    req: SyncSandboxRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    index = problem_service.resolve_index(interview, req.problem_index)
    interview.sandbox_files = req.files
    await session.commit()
    # B2: a PROJECT snapshot carries the files (exactly one of code / files).
    orchestrator_client.forward_event(
        interview,
        orchestrator_client.with_index({"type": "code_snapshot", "files": req.files}, index),
    )
    return {"ok": True}


@router.put(
    "/{interview_id}/sync-answers",
    dependencies=[CANDIDATE_OR_STAFF],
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


# Recording parts (SOW-13 P6): a recorder that names its run (recording_id)
# gets its own session_recordings row; without one, the older single-file
# recording of the session (one temp file, {id}/recording.webm) as before.
_PartId = Annotated[UUID | None, Form(
    description="This recorder run (one part per recorder start); omitted = the older single file",
)]
_PartKind = Annotated[Literal["video", "audio"], Form(
    description="The part's track: the camera video (+ mixed audio) or one speaker's mic audio",
)]
_PartSpeaker = Annotated[Literal["candidate", "interviewer"], Form(
    description="Whose part (forced by the caller's credential for a candidate / interviewer)",
)]
_PartName = Annotated[str | None, Form(max_length=255, description="Speaker's display name")]
_PartIdentity = Annotated[str | None, Form(max_length=128, description="LiveKit identity")]
# A candidate's or an interviewer's link credential decides the speaker.
_SPEAKER_OF = {"candidate": "candidate", "interviewer": "interviewer"}


def _require_part(principal: Principal, recording_id: UUID | None) -> None:
    """An interviewer only uploads parts: the single-file recording is the candidate's."""
    if recording_id is None and principal.kind == "interviewer":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="An interviewer's recording needs a recording_id",
        )


async def _open_part(
    session: AsyncSession,
    interview,
    principal: Principal,
    recording_id: UUID,
    *,
    kind: str,
    speaker: str,
    display_name: str | None,
    identity: str | None,
    started_at: float | None,
    client_now: float | None,
):
    """The part's row (created on its first chunk / upload); 409 when it is stored already."""
    speaker = _SPEAKER_OF.get(principal.kind, speaker)
    if speaker == "candidate" and not display_name:
        display_name = interview.candidate_name
    try:
        part = await recording_parts.open_part(
            session, interview.active_session, recording_id,
            kind=kind, speaker=speaker, identity=identity, display_name=display_name,
            started_at=started_at, client_now=client_now,
        )
    except recording_parts.PartConflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This recording id belongs to another session",
        ) from None
    if part.status != "recording":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This recording part is already stored; a new recorder start is a new part",
        )
    return part


@router.post(
    "/{interview_id}/recording/chunk",
    summary="Append an in-progress recording chunk (incremental upload during interview)",
)
async def upload_recording_chunk(
    interview_id: UUID,
    file: UploadFile = File(..., description="Raw webm chunk"),
    started_at: float | None = Form(None, description="Recorder start, browser clock (epoch s)"),
    client_now: float | None = Form(None, description="Browser clock when sent (epoch s)"),
    recording_id: _PartId = None,
    kind: _PartKind = "video",
    speaker: _PartSpeaker = "candidate",
    display_name: _PartName = None,
    identity: _PartIdentity = None,
    principal: Principal = PARTICIPANT_OR_STAFF,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    _require_part(principal, recording_id)
    if recording_id is not None:
        part = await _open_part(
            session, interview, principal, recording_id, kind=kind, speaker=speaker,
            display_name=display_name, identity=identity,
            started_at=started_at, client_now=client_now,
        )
        await session.commit()
        data = await file.read()
        written = (
            await asyncio.to_thread(recording_service.append_part_chunk, part.id, data)
            if data else 0
        )
        return {"ok": True, "bytes": written, "recording_id": str(part.id)}
    if _note_recording_start(interview, started_at, client_now):
        await session.commit()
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
    background: BackgroundTasks,
    interview_id: UUID,
    file: UploadFile = File(..., description="Recorded session (webm/mp4)"),
    started_at: float | None = Form(None, description="Recorder start, browser clock (epoch s)"),
    client_now: float | None = Form(None, description="Browser clock when sent (epoch s)"),
    recording_id: _PartId = None,
    kind: _PartKind = "video",
    speaker: _PartSpeaker = "candidate",
    display_name: _PartName = None,
    identity: _PartIdentity = None,
    principal: Principal = PARTICIPANT_OR_STAFF,
    session: AsyncSession = Depends(get_session),
) -> dict:
    interview = await _get_or_404(session, interview_id)
    _require_part(principal, recording_id)
    if recording_id is not None:
        return await _store_part(
            request, background, session, interview, principal, file, recording_id,
            kind=kind, speaker=speaker, display_name=display_name, identity=identity,
            started_at=started_at, client_now=client_now,
        )
    _note_recording_start(interview, started_at, client_now)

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
        # the case + the session (a later session's id is not an interview id)
        interview_id=interview.id,
        session_id=interview.active_session.id,
        actor_type="candidate",
        event_data={"bytes": length, "content_type": content_type},
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    # Answers whose live transcript was lost are filled from it (task 3.15).
    batch_stt.start(interview.active_session.id)
    # Seekable for the jump links (SOW-13 P6), after the response.
    background.add_task(media_remux.remux_object, object_key)
    return {"ok": True, "object_key": object_key}


async def _store_part(
    request: Request,
    background: BackgroundTasks,
    session: AsyncSession,
    interview,
    principal: Principal,
    file: UploadFile,
    recording_id: UUID,
    **fields,
) -> dict:
    """The final upload of one part: chunks + last blob → ``{sid}/rec/{id}.webm``.

    Also stores the parts of pages that died meanwhile (``close_idle``);
    every stored file is remuxed after the response (seekable).
    """
    target = interview.active_session
    spooled = file.file
    spooled.seek(0, os.SEEK_END)
    length = spooled.tell()
    spooled.seek(0)
    if length == 0 and recording_service.part_chunk_mtime(recording_id) is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty recording")
    part = await _open_part(session, interview, principal, recording_id, **fields)
    content_type = file.content_type or recording_parts.content_type(part.kind)
    try:
        key, size = await asyncio.to_thread(
            recording_service.store_part, target.id, part.id, spooled, length, content_type
        )
    except ValueError as exc:  # chunks and blob both empty
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:  # storage not initialised
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Recording storage unavailable: {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to store recording: {exc}",
        ) from exc
    ended_at = time.time()
    # A dead page's part (older) first: the first candidate video part is
    # the session's single recording for older consumers.
    stored = [*await recording_parts.close_idle(session, target, exclude=part.id), part]
    recording_parts.mark_ready(target, part, key=key, size=size, ended_at=ended_at)
    await activity_log_service.log(
        session,
        "recording_uploaded",
        interview_id=interview.id,
        session_id=target.id,
        actor_type=part.speaker,
        event_data={
            "bytes": size, "content_type": content_type, "recording_id": str(part.id),
            "kind": part.kind, "speaker": part.speaker,
        },
        ip_address=request.client.host if request.client else None,
    )
    await session.commit()
    if any(p.kind == "video" and p.speaker == "candidate" for p in stored):
        # Answers whose live transcript was lost are filled from it (task 3.15).
        batch_stt.start(target.id)
    for p in stored:
        background.add_task(media_remux.remux_object, p.key)
    return {"ok": True, "object_key": key, "recording_id": str(part.id), "bytes": size}


def _note_recording_start(
    interview, started_at: float | None, client_now: float | None
) -> bool:
    """Keep when the recording started, on the server clock (answer times are
    server times): the browser's start time shifted by its clock skew. Set once."""
    target = interview.active_session
    if started_at is None or client_now is None or target.recording_started_at is not None:
        return False
    target.recording_started_at = started_at + (time.time() - client_now)
    return True


@router.post(
    "/{interview_id}/switch-mode",
    dependencies=[STAFF_ONLY],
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
        return {"ok": False, "error": _NO_ROOM_DETAIL}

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
    "/{interview_id}/ui-command",
    dependencies=[STAFF_ONLY],
    summary="Relay an Orchestrator screen command (ui:problem, ui:timer_warning) into the room",
)
async def ui_command(
    interview_id: UUID,
    req: UiCommandRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """B4 (issue #4): the voice worker turns an Orchestrator ``{"ui": ...}``
    action into this call; the backend broadcasts it as LiveKit data, the
    same way ``switch-mode`` does.

    ``ui:problem {index, total, deadline}`` is the single source of truth
    for the problem being worked on (hop-dong-api.md §5): it moves the
    session to ``index`` BEFORE the broadcast (B3b — auto-submitting an
    unsubmitted previous problem, B3d — assistant flag per problem), and the
    message carries that problem so the frontend loads it at once.
    ``ui:timer_warning {phase}`` is relayed as-is.

    A LiveKit failure is a 502 (the worker retries once on 5xx; a 200 would
    read as delivered).
    """
    interview = await _get_or_404(session, interview_id)
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DRAFT_NO_SESSION_DETAIL,
        )

    message: dict = {**req.payload, "type": req.type}
    if req.type == "ui:phase":
        # The phase's server deadline is the timer a reload restores (D13).
        deadline = req.payload.get("deadline")
        if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="ui:phase 'deadline' must be epoch seconds or null",
            )
        interview.problem_deadline = float(deadline) if deadline is not None else None
        await session.commit()
        message["server_now"] = time.time()  # the countdown follows the server clock
        problem = _case_problem_of_phase(interview, req.payload.get("phase_id"))
        if problem is not None:
            # An OA phase on one of the case's problems (task 3.17a): the coding
            # screen opens it exactly as a per-part ui:problem does.
            index, total = problem
            req = UiCommandRequest(type="ui:problem", payload={
                "index": index, "total": total, "deadline": deadline})
            message = {**req.payload, "type": req.type}
    if req.type == "ui:problem":
        index = req.payload.get("index")
        deadline = req.payload.get("deadline")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="ui:problem payload needs a non-negative integer 'index'",
            )
        if deadline is not None and (
            isinstance(deadline, bool) or not isinstance(deadline, (int, float))
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="ui:problem 'deadline' must be epoch seconds",
            )
        problem_service.apply_ui_problem(
            interview, index, float(deadline) if deadline is not None else None
        )
        await session.commit()
        problem = problem_service.current_problem(interview)
        if problem is not None:
            message["problem"] = problem
        message["assistant_enabled"] = bool(interview.assistant_enabled)
        # F5: the deadline is server epoch seconds — the frontend counts down
        # against the SERVER clock (offset from this) so two machines with
        # different system clocks show the same time left.
        message["server_now"] = time.time()

    if req.type in ("ui:paused", "ui:resumed"):
        await _system_ticket(session, interview, req)

    if not interview.room_name:
        return {"ok": False, "error": _NO_ROOM_DETAIL}
    try:
        await livekit_service.send_room_data(interview.room_name, message)
    except Exception as exc:  # noqa: BLE001 - surfaced as 502 so the worker retries
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"LiveKit relay failed: {exc}",
        ) from exc
    return {"ok": True, "type": req.type}


async def _system_ticket(session: AsyncSession, interview, req: UiCommandRequest) -> None:
    """SOW-05 / task 5.2: a failure pause opens a system ticket HR sees at once;
    the resume resolves it. A pause the candidate's own ticket caused opens none."""
    if req.type == "ui:paused":
        changed = await ticket_service.open_system_ticket(
            session, interview, req.payload.get("reason")) is not None
        event = "ticket_raised"
    else:
        changed = await ticket_service.resolve_system_tickets(session, interview) > 0
        event = "ticket_updated"
    if changed:
        await session.commit()
        await _notify_event(str(interview.id), event)


def _case_problem_of_phase(interview, phase_id) -> tuple[int, int] | None:
    """(problem index, problem count) when ``phase_id`` is an OA phase on one of
    the case's own coding problems (``refs.from_case = assignment``)."""
    snapshot = interview.active_session.snapshot or {}
    for phase in snapshot.get("phases") or []:
        refs = phase.get("refs") or {}
        if phase.get("id") != phase_id or refs.get("from_case") != "assignment":
            continue
        index = refs.get("problem_index")
        problems = problem_service.problems_of(interview)
        if not isinstance(index, int) or phase.get("kind") not in ("coding", "project"):
            return None
        if not problems:  # a single-problem test: the plain test screen + the phase timer
            return None
        return index, len(problems)
    return None


@router.post(
    "/{interview_id}/send-agent-message",
    summary="Speak a message as the interviewer (HR tier 1.5, P12; agent MCP tool)",
)
async def send_agent_message(
    interview_id: UUID,
    req: ChatRequest,
    session: AsyncSession = Depends(get_session),
    caller: User | None = Depends(require_hr_or_service),
) -> dict:
    """Relay an interviewer-voiced message into the room as ``hr:say``.

    The worker speaks it (session.say) so the candidate hears it and the turn
    flows through the normal transcript pipeline (persisted, tagged, and
    published as ui:transcript to every room). The route no longer stores the
    message itself — the worker's speech pipeline persists exactly one turn,
    so a manual store here would double-write it.

    JWT callers must own the interview (the same rule as hr/control) — the
    spoken line lands in the transcript the Inspector scores, so it may not
    be injectable into someone else's session. Service-key callers (the
    agent's MCP tool) pass with no user.
    """
    interview = await _get_or_404(session, interview_id)
    if caller is not None and (
        interview.created_by is not None and interview.created_by != caller.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who created this interview may speak as the interviewer",
        )
    if interview.status == InterviewStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DRAFT_NO_SESSION_DETAIL,
        )
    if not interview.room_name:
        return {"ok": False, "error": _NO_ROOM_DETAIL}

    message = (req.message or "").strip()
    if not message:
        return {"ok": False, "error": "Message must not be empty"}

    try:
        await livekit_service.send_room_data(
            interview.room_name,
            {"type": "hr:say", "message": message},
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True}


@router.post(
    "/{interview_id}/proctor-event",
    dependencies=[CANDIDATE_OR_STAFF],
    summary="Candidate browser reports a proctoring / anti-cheat signal",
)
async def proctor_event(
    request: Request,
    interview_id: UUID,
    req: ProctorEventRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Record an anti-cheat signal and forward it to the live interview agent.

    The candidate's browser detects a secondary monitor, a tab switch, the
    candidate looking away, a device plugged in or out, a shortcut, and POSTs
    it here. The event is upserted into ``integrity_events`` by its
    ``event_id`` on the server clock (SOW-13 P7). Its START is also written
    to the activity log (so the Inspector can factor integrity into the
    report) and broadcast to the LiveKit room so the interview agent counts
    it live; the END update (same ``event_id`` + ``ended_ts``) only closes
    the row.
    """
    interview = await _get_or_404(session, interview_id)
    target = interview.active_session
    try:
        event, opened = await integrity_service.record(
            session,
            case_id=interview.id,
            session_id=target.id,
            kind=req.kind,
            severity=req.severity,
            detail=req.detail,
            event_id=req.event_id,
            ts=req.ts,
            started_ts=req.started_ts,
            ended_ts=req.ended_ts,
            client_now=req.client_now,
        )
    except integrity_service.EventConflict:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This event id belongs to another session",
        ) from None
    if not opened:
        await session.commit()
        return {"ok": True, "event_id": str(event.id), "notified": False}

    event_data = {
        "kind": req.kind,
        "severity": req.severity,
        "detail": req.detail,
        "ts": req.ts,
        "event_id": str(event.id),
        "started_at": event.started_at,
    }
    await activity_log_service.log(
        session,
        "proctor_violation",
        interview_id=interview.id,
        session_id=target.id,
        actor_type="candidate",
        event_data=event_data,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()

    # Notify the interview agent (also a room participant) so it can react live.
    # Broadcast is fine — the candidate UI ignores this message type. An OA
    # runs without a LiveKit room (SOW-13 P3): sending would only wait for
    # LiveKit's "no response" timeout (~3 s) on every event.
    if not interview.room_name or target.type == SessionType.OA:
        return {"ok": True, "event_id": str(event.id), "notified": False}
    try:
        await livekit_service.send_room_data(
            interview.room_name,
            {"type": "proctor:violation", **event_data},
        )
    except Exception as exc:  # noqa: BLE001 - notification is best-effort
        return {"ok": True, "event_id": str(event.id), "notified": False, "error": str(exc)}

    return {"ok": True, "event_id": str(event.id), "notified": True}


@router.get(
    "/{interview_id}/events",
    dependencies=[CANDIDATE_OR_STAFF],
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
