"""People & case routes (SOW-13 §5.1, §5.6) — the ``people`` slice.

- ``GET /candidates/lookup``: earlier cases of the same person, company-wide
  (B1, P11).
- ``PUT /interviews/{id}/candidate``: the candidate card.
- ``POST /interviews/{id}/phases``: the case's three phase sessions (P1),
  idempotent.
- ``PUT /sessions/{sid}/mode``: a screening's AI-led / human-led switch,
  until the session is scheduled.
- ``GET|POST /sessions/{sid}/interviewers``, ``DELETE …/interviewers/{pid}``:
  interviewers invited by email (P2); mailed at once when the session is
  scheduled, else when it is approved (generation.approve_draft).
- ``GET /sessions/{sid}/links``: the candidate link and the interviewer link.
- ``GET /sessions/{sid}/interviewer-view``, ``POST …/interviewer-join``: the
  interviewer link page (B3) and its LiveKit join (never an agent dispatch).
- ``PUT /sessions/{sid}/evaluation``, ``PUT /interviews/{id}/decision``: HR's
  call on one phase (B8) and on the case (B10).
- ``GET /interviews/{id}/overview``: the setup screen's read model (§5.6).

Session routes take a session id (the first session's id is the case id).
"""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import INTERVIEWER_OR_STAFF, STAFF_ONLY, Principal, get_current_user
from app.api.interviews._shared import _get_or_404
from app.api.interviews.rounds import _out as session_out
from app.api.interviews.session import _guard_joinable_status
from app.common.enums import InterviewStatus, ParticipantRole, SessionType
from app.config import settings
from app.databases.session import get_session
from app.models.interview import Interview
from app.models.session import InterviewSession, SessionParticipant
from app.models.user import User
from app.schemas.people import (
    AddInterviewers,
    CandidateUpdate,
    CaseOut,
    CaseOverview,
    DecisionOut,
    DecisionRequest,
    EvaluationOut,
    EvaluationRequest,
    InterviewerJoinRequest,
    InterviewerJoinResponse,
    InterviewerOut,
    InterviewerView,
    LookupResponse,
    ModeChange,
    SessionLinks,
)
from app.schemas.session import SessionOut
from app.services import activity_log_service, people_service

router = APIRouter(tags=["people"])

Db = Annotated[AsyncSession, Depends(get_session)]
HrUser = Annotated[User, Depends(get_current_user)]
# The owning HR user or the service key (STAFF_ONLY: the same dependency the
# other routes use, so test overrides of it apply here too).
Staff = Annotated[Principal, STAFF_ONLY]
# ... or the holder of THIS session's interviewer link (SOW-13 P2).
StaffOrInterviewer = Annotated[Principal, INTERVIEWER_OR_STAFF]


def _hr_only(principal: Principal) -> None:
    if principal.kind != "hr":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the HR user who owns this interview may do this",
        )


async def _target(db: AsyncSession, sid: UUID) -> tuple[Interview, InterviewSession]:
    """The case and the session ``sid`` names, the case bound to that session.

    Bound explicitly: an unbound case acts on its lowest-order session, which
    is the one with the case id (people_service.ensure_phases keeps it so)."""
    interview = await _get_or_404(db, sid)
    target = next((s for s in interview.sessions if s.id == sid), None)
    if target is None:
        target = interview.active_session
    interview.bind_session(target)
    return interview, target


def _unprocessable(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


# ----- candidate ---------------------------------------------------------------


@router.get(
    "/candidates/lookup",
    response_model=LookupResponse,
    summary="Earlier cases of a candidate by email or phone, company-wide (SOW-13 B1)",
)
async def lookup_candidate(
    db: Db,
    caller: HrUser,
    email: Annotated[str | None, Query(max_length=255)] = None,
    phone: Annotated[str | None, Query(max_length=64)] = None,
    exclude: Annotated[UUID | None, Query(description="A case to leave out")] = None,
) -> dict:
    return await people_service.lookup(
        db, email=email, phone=phone, exclude=exclude, caller_id=caller.id
    )


@router.put(
    "/interviews/{interview_id}/candidate",
    response_model=CaseOut,
    summary="Edit the candidate's name, email or phone",
)
async def update_candidate(
    interview_id: UUID, req: CandidateUpdate, principal: Staff, db: Db
) -> dict:
    _hr_only(principal)
    interview = await _get_or_404(db, interview_id)
    try:
        people_service.apply_candidate_update(
            interview, name=req.name, email=req.email, phone=req.phone
        )
    except ValueError as exc:
        raise _unprocessable(exc) from exc
    await db.commit()
    return people_service.case_out(interview)


@router.put(
    "/interviews/{interview_id}/decision",
    response_model=DecisionOut,
    summary="HR's final decision on the case: hire, reject or hold (SOW-13 B10)",
)
async def decide_case(
    interview_id: UUID, req: DecisionRequest, principal: Staff, db: Db
) -> dict:
    _hr_only(principal)
    interview = await _get_or_404(db, interview_id)
    interview.final_decision = req.decision
    interview.final_note = (req.note or "").strip() or None
    interview.decided_at = datetime.now(UTC)
    await db.commit()
    return {
        "final_decision": interview.final_decision,
        "final_note": interview.final_note,
        "decided_at": interview.decided_at,
    }


# ----- phases + overview -------------------------------------------------------


@router.post(
    "/interviews/{interview_id}/phases",
    response_model=list[SessionOut],
    summary="Make the case's three phases: OA, screening, interview (idempotent)",
)
async def ensure_phases(interview_id: UUID, principal: Staff, db: Db) -> list[SessionOut]:
    """409 ``phases_unavailable`` for a case whose first session is already
    in use as something else (an old-flow case): it cannot become phase 1.

    Two calls at once (two tabs, React StrictMode) must not both create the
    missing phases: the case row is locked first, so the second call waits
    and then finds them. Where the lock is not available (SQLite), a clash
    on the session order is retried once instead of answering 500."""
    _hr_only(principal)
    for attempt in (1, 2):
        await db.execute(
            select(Interview.id).where(Interview.id == interview_id).with_for_update()
        )
        interview = await _get_or_404(db, interview_id)
        try:
            phases = await people_service.ensure_phases(db, interview)
        except people_service.PhaseError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "phases_unavailable", "message": str(exc)},
            ) from exc
        try:
            await db.commit()
            break
        except IntegrityError:
            await db.rollback()
            if attempt == 2:
                raise
    for s in phases:
        await db.refresh(s)
    return [session_out(s) for s in phases]


@router.put(
    "/sessions/{interview_id}/mode",
    response_model=SessionOut,
    summary="Switch a screening between AI-led and human-led (until it is scheduled)",
)
async def change_mode(
    interview_id: UUID, req: ModeChange, principal: Staff, db: Db
) -> SessionOut:
    """409 for another session type or a session already scheduled; 422 for
    an AI-led structure with timed voice phases (D11)."""
    _hr_only(principal)
    _, target = await _target(db, interview_id)
    try:
        people_service.change_mode(target, req.mode)
    except people_service.ModeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise _unprocessable(exc) from exc
    await db.commit()
    await db.refresh(target)
    return session_out(target)


@router.get(
    "/interviews/{interview_id}/overview",
    response_model=CaseOverview,
    dependencies=[STAFF_ONLY],
    summary="The case setup screen: candidate + the three phases (SOW-13 §5.6)",
)
async def case_overview(interview_id: UUID, db: Db) -> dict:
    interview = await _get_or_404(db, interview_id)
    return await people_service.overview(db, interview)


# ----- a session's interviewers, links, evaluation -----------------------------------


@router.get(
    "/sessions/{interview_id}/interviewers",
    response_model=list[InterviewerOut],
    dependencies=[STAFF_ONLY],
    summary="The session's interviewers: invited by email, or joined by name",
)
async def list_interviewers(interview_id: UUID, db: Db) -> list[dict]:
    _, target = await _target(db, interview_id)
    rows = await people_service.list_interviewers(db, target.id)
    return [people_service.interviewer_out(p) for p in rows]


@router.post(
    "/sessions/{interview_id}/interviewers",
    response_model=list[InterviewerOut],
    summary="Invite interviewers by email (mailed now if scheduled, else at approval)",
)
async def add_interviewers(
    interview_id: UUID, req: AddInterviewers, principal: Staff, db: Db
) -> list[dict]:
    _hr_only(principal)
    interview, target = await _target(db, interview_id)
    if target.type == SessionType.OA:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="An OA session has no interviewers",
        )
    try:
        added = await people_service.add_interviewers(db, target, req.emails)
    except ValueError as exc:
        raise _unprocessable(exc) from exc
    await db.commit()
    await people_service.mail_interviewers(db, interview, target, rows=added)
    rows = await people_service.list_interviewers(db, target.id)
    return [people_service.interviewer_out(p) for p in rows]


@router.delete(
    "/sessions/{interview_id}/interviewers/{participant_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Remove an interviewer from the session",
)
async def remove_interviewer(
    interview_id: UUID, participant_id: UUID, principal: Staff, db: Db
) -> Response:
    _hr_only(principal)
    _, target = await _target(db, interview_id)
    row = await db.get(SessionParticipant, participant_id)
    if row is None or row.session_id != target.id or row.role != ParticipantRole.INTERVIEWER:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    await db.delete(row)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/sessions/{interview_id}/links",
    response_model=SessionLinks,
    dependencies=[STAFF_ONLY],
    summary="The session's candidate link and interviewer link (null before approval)",
)
async def session_links(interview_id: UUID, db: Db) -> dict:
    _, target = await _target(db, interview_id)
    return people_service.links(target)


@router.put(
    "/sessions/{interview_id}/evaluation",
    response_model=EvaluationOut,
    summary="HR's evaluation of one phase: notes + pass / fail / hold (SOW-13 B8)",
)
async def evaluate_session(
    interview_id: UUID, req: EvaluationRequest, principal: Staff, db: Db
) -> dict:
    _hr_only(principal)
    _, target = await _target(db, interview_id)
    text = req.text.strip()
    target.hr_evaluation = text or None
    target.hr_decision = req.decision
    target.hr_evaluated_at = datetime.now(UTC) if (text or req.decision) else None
    await db.commit()
    return {
        "hr_evaluation": target.hr_evaluation,
        "hr_decision": target.hr_decision,
        "hr_evaluated_at": target.hr_evaluated_at,
    }


# ----- the interviewer link (B3) ---------------------------------------------------


@router.get(
    "/sessions/{interview_id}/interviewer-view",
    response_model=InterviewerView,
    dependencies=[INTERVIEWER_OR_STAFF],
    summary="What the interviewer link shows before the call",
)
async def interviewer_view(interview_id: UUID, db: Db) -> dict:
    interview, target = await _target(db, interview_id)
    return {
        "session": {
            "id": target.id,
            "type": str(target.type),
            "mode": str(target.mode),
            "status": str(target.status),
            "scheduled_at": target.scheduled_at,
            "language": interview.language or "en",
        },
        "candidate": {"name": interview.candidate_name, "position": interview.position},
        "questions": await people_service.interviewer_questions(db, interview),
    }


@router.post(
    "/sessions/{interview_id}/interviewer-join",
    response_model=InterviewerJoinResponse,
    summary="Join the session's call as an interviewer (LiveKit token)",
)
async def interviewer_join(
    request: Request,
    interview_id: UUID,
    req: InterviewerJoinRequest,
    principal: StaffOrInterviewer,
    db: Db,
) -> dict:
    """A scheduled or running session, at any time: no "not open yet" gate
    (an interviewer may wait in the room) and no expiry flip — a late
    interviewer must not cancel the session (only a human cancels, SOW-08
    D12; the link token itself still expires a day after the slot).
    Human-led: visible with camera + mic + data; otherwise hidden and
    subscribe-only (D19). Never dispatches the AI agent and never changes
    the session status."""
    if principal.kind not in ("hr", "interviewer"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an interviewer or the owning HR user may join",
        )
    login = (principal.user.username or principal.user.email) if principal.user else None
    try:
        name = people_service.join_name(req.name, login)
    except ValueError as exc:
        raise _unprocessable(exc) from exc
    interview, target = await _target(db, interview_id)
    _guard_joinable_status(interview)  # COMPLETED 409, DRAFT 403
    if interview.status not in (InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "session_closed", "status": str(interview.status)},
        )
    if not target.room_name:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="The session has no call room"
        )
    row = await people_service.record_join(
        db, target, name, user_id=principal.user.id if principal.user else None
    )
    token = people_service.interviewer_livekit_token(
        target.room_name, row.livekit_identity, name, str(target.mode)
    )
    await activity_log_service.log(
        db,
        "interviewer_joined",
        interview_id=interview.id,
        actor_type=principal.kind,
        actor_id=row.livekit_identity,
        event_data={"session_id": str(target.id), "name": name},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await db.commit()
    return {
        "token": token,
        "url": settings.livekit_public_url,
        "room": target.room_name,
        "identity": row.livekit_identity,
        "name": name,
    }
