"""OA test routes (SOW-13 §5.2): the candidate's Codility-like test page and
HR's finalize. No LiveKit, worker or Orchestrator (P3): the page drives the
test over REST and the server owns the clock (``server_now`` + ``deadline``
in every answer).

The candidate (link token; writes need the one-tab lease) takes the test;
HR may read it (answer keys and the full results included) and finalize an
abandoned one. Any call more than ``oa_service.GRACE_S`` after the deadline
auto-submits first. Starting is gated like the candidate join of the live
room (``session._guard_joinable_status`` + ``_enforce_session_window``:
approved, not over, inside the slot window).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CANDIDATE_OR_STAFF, STAFF_ONLY, Principal
from app.api.interviews._shared import _get_or_404, _notify_event
from app.api.interviews.session import _enforce_session_window, _guard_joinable_status
from app.common.enums import InterviewStatus
from app.databases.session import get_session
from app.models.interview import Interview
from app.schemas.oa import OaAnswersIn, OaCodeIn, OaSubmitIn
from app.services import activity_log_service, oa_service

router = APIRouter(tags=["oa"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
Caller = Annotated[Principal, CANDIDATE_OR_STAFF]
Staff = Annotated[Principal, STAFF_ONLY]

_BASE = "/sessions/{interview_id}/oa"
# A test that was never started cannot start in these states.
_CLOSED = (InterviewStatus.CANCELED, InterviewStatus.FAILED, InterviewStatus.EVALUATING)
_ACTOR = {"candidate": "candidate", "hr": "hr", "service": "system"}


def _candidate_only(principal: Principal) -> None:
    if principal.kind != "candidate":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the candidate takes the test")


def _require_open(interview: Interview) -> None:
    """A candidate write to a session HR canceled (or that failed) is refused."""
    if interview.status in oa_service.CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "session_closed", "message": "This test is no longer available."})


async def _load(db: AsyncSession, session_id: UUID) -> Interview:
    interview = await _get_or_404(db, session_id)
    oa_service.require_oa(interview)
    return interview


async def _log(db: AsyncSession, interview: Interview, event: str, actor: str,
               request: Request, **data: object) -> None:
    await activity_log_service.log(
        db, event, interview_id=interview.id, actor_type=actor,
        event_data={"session_id": str(interview.active_session.id), **data},
        ip_address=request.client.host if request.client else None,
    )


async def _submitted(db: AsyncSession, interview: Interview, actor: str,
                     request: Request) -> None:
    """Log and commit a test that was just submitted, then finish the session
    (post-session job) in the background."""
    target = interview.active_session
    oa = target.oa_state
    await _log(db, interview, "oa_submitted", actor, request,
               auto=oa["auto"], score=oa["result"]["score"])
    await db.commit()
    for key in {str(target.id), str(interview.id)}:  # HR live views of the session / case
        await _notify_event(key, "oa_submitted")
    oa_service.finish_later(target.id)


async def _deadline(db: AsyncSession, interview: Interview, request: Request) -> None:
    """Any OA call after deadline + grace auto-submits first (§5.2)."""
    if await oa_service.enforce_deadline(db, interview):
        await _submitted(db, interview, "system", request)


async def _gate_start(db: AsyncSession, interview: Interview) -> None:
    """The candidate join gate: approved (not DRAFT), not over, inside the slot."""
    _guard_joinable_status(interview)  # COMPLETED 409, DRAFT 403 draft_not_approved
    if interview.status in _CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "session_closed", "message": "This test is no longer available."})
    if interview.status == InterviewStatus.SCHEDULED:
        # 403 session_not_open before the slot; 410 session_expired after it.
        await _enforce_session_window(interview, db, "candidate")


def _clock(interview: Interview) -> dict:
    oa = interview.active_session.oa_state or {}
    return {"server_now": oa_service.now(), "deadline": oa.get("deadline")}


@router.get(_BASE, summary="The OA test: state, server clock, items (candidate: no keys)")
async def get_oa(interview_id: UUID, request: Request, db: DbSession, principal: Caller) -> dict:
    """``{state, status, server_now, deadline, minutes, counts, items, answers,
    code, result?}``. The candidate gets the items once the test has started,
    without answer keys or hidden tests; HR gets those plus ``review``."""
    interview = await _load(db, interview_id)
    if principal.kind == "candidate" and interview.status == InterviewStatus.DRAFT:
        _guard_joinable_status(interview)  # 403 draft_not_approved
    await _deadline(db, interview, request)
    return await oa_service.view(db, interview, staff=principal.kind != "candidate")


@router.post(f"{_BASE}/start", summary="Start the OA: freeze the items, start the server clock")
async def start_oa(interview_id: UUID, request: Request, db: DbSession,
                   principal: Caller) -> dict:
    """Idempotent: a started test keeps its deadline. Status → IN_PROGRESS."""
    interview = await _load(db, interview_id)
    _candidate_only(principal)
    await _deadline(db, interview, request)
    if oa_service.state_of(interview.active_session.oa_state) == oa_service.NOT_STARTED:
        await _gate_start(db, interview)
    if await oa_service.start(db, interview):
        oa = interview.active_session.oa_state
        await _log(db, interview, "oa_started", "candidate", request,
                   minutes=oa["minutes"], deadline=oa["deadline"])
        await db.commit()
    return await oa_service.view(db, interview, staff=False)


@router.put(f"{_BASE}/answers", summary="Autosave quiz answers (merged)")
async def save_oa_answers(interview_id: UUID, req: OaAnswersIn, request: Request,
                          db: DbSession, principal: Caller) -> dict:
    interview = await _load(db, interview_id)
    _candidate_only(principal)
    _require_open(interview)
    await _deadline(db, interview, request)
    answers = await oa_service.save_answers(db, interview, req.answers)
    await db.commit()
    return {"answers": answers, **_clock(interview)}


@router.put(f"{_BASE}/code", summary="Autosave one coding task's code")
async def save_oa_code(interview_id: UUID, req: OaCodeIn, request: Request,
                       db: DbSession, principal: Caller) -> dict:
    interview = await _load(db, interview_id)
    _candidate_only(principal)
    _require_open(interview)
    await _deadline(db, interview, request)
    await oa_service.save_code(db, interview, req.task_id, req.code)
    await db.commit()
    return {"task_id": req.task_id, "saved": True, **_clock(interview)}


@router.post(f"{_BASE}/run", summary="Run a coding task's VISIBLE tests (saves the code)")
async def run_oa_code(interview_id: UUID, req: OaCodeIn, request: Request,
                      db: DbSession, principal: Caller) -> dict:
    """The run-code harness on the visible tests only; hidden ones run at submit."""
    interview = await _load(db, interview_id)
    _candidate_only(principal)
    _require_open(interview)
    await _deadline(db, interview, request)
    task = await oa_service.save_code(db, interview, req.task_id, req.code, count_run=True)
    await db.commit()  # the row lock is released before the (≤ 10 s) run
    result = await oa_service.run_visible(task, req.code)
    return {"task_id": req.task_id, **result, **_clock(interview)}


@router.post(f"{_BASE}/submit", summary="Submit the OA: graded on the server (idempotent)")
async def submit_oa(interview_id: UUID, request: Request, db: DbSession, principal: Caller,
                    req: OaSubmitIn | None = None) -> dict:
    """Grades the quiz from the keys and the code on every test (hidden ones
    too); ``result = {quiz, coding, score}``. Status → EVALUATING, then the
    post-session job. A repeat returns the same result."""
    interview = await _load(db, interview_id)
    _candidate_only(principal)
    _require_open(interview)
    await _deadline(db, interview, request)
    body = req or OaSubmitIn()
    if await oa_service.submit(db, interview, auto=body.auto, answers=body.answers,
                               code=body.code):
        await _submitted(db, interview, "candidate", request)
    return await oa_service.view(db, interview, staff=False)


@router.post(f"{_BASE}/finalize", summary="HR: submit an abandoned OA now")
async def finalize_oa(interview_id: UUID, request: Request, db: DbSession,
                      principal: Staff) -> dict:
    """Grades what the candidate saved (``auto`` = true). 409 when the test
    was never started; idempotent once submitted."""
    interview = await _load(db, interview_id)
    if oa_service.state_of(interview.active_session.oa_state) == oa_service.NOT_STARTED:
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "code": "oa_not_started", "message": "The candidate has not started the test."})
    if await oa_service.submit(db, interview, auto=True):
        await _submitted(db, interview, _ACTOR.get(principal.kind, "hr"), request)
    return await oa_service.view(db, interview, staff=True)
