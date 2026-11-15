"""Human-led call routes (SOW-13 §5.4, slice ``live``).

A human-led session (phase-2 screening in human mode, phase-3 technical) is
a two-way LiveKit call with no AI worker (P4). The interviewer page saves
the shared notepad (synced live between the browsers with Yjs over the room
data channel, P9) and their own notes every few seconds, picks coding
problems from the bank, and ends the call; the candidate page reads the
notepad back after a reload.

Every route here is per session (``/sessions/{sid}/…``): an interviewer's
link token grants exactly one session id. ``POST /sessions/{sid}/end`` is
registered ahead of the generic per-session copy of ``/interviews/{id}/end``
(see ``__init__``), so a candidate keeps that route's behaviour here.
"""

import logging
import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    INTERVIEWER_OR_STAFF,
    PARTICIPANT_OR_STAFF,
    Principal,
)
from app.api.interviews._shared import _end_session, _get_or_404
from app.api.interviews.session import end_interview
from app.common.enums import InterviewStatus, SessionMode
from app.databases.session import get_session
from app.models.bank import Problem
from app.models.session import InterviewSession
from app.schemas.interview import EndInterviewResponse
from app.schemas.live import (
    BankProblemOut,
    NotepadIn,
    NotepadOut,
    NotesIn,
    NotesOut,
)
from app.services import livekit_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sessions"])
DB = Annotated[AsyncSession, Depends(get_session)]

# A call can be ended while it is scheduled (the candidate never came) or
# running — the same rule as the HR observer's end.
_LIVE = (InterviewStatus.SCHEDULED, InterviewStatus.IN_PROGRESS)
# The notepad and the notes take writes from the approval on, and for a few
# seconds after the end (the last autosave); never once the session is
# closed for good.
_CLOSED = (InterviewStatus.DRAFT, InterviewStatus.COMPLETED, InterviewStatus.CANCELED)
_BANK_LIMIT = 200


def notepad_out(stored: dict | None) -> NotepadOut:
    """The stored notepad, or an empty QA notepad before the first save."""
    if not stored:
        return NotepadOut()
    try:
        return NotepadOut.model_validate(stored)
    except ValueError:  # an older / foreign shape: keep the text at least
        logger.warning("notepad does not validate; returning its text only")
        return NotepadOut(text=str(stored.get("text") or ""))


def starter_code_of(problem: Problem) -> str:
    """A bank problem's starter code as one string (Python first).

    Read from the ``starter_code`` column (``{language: code}``) or, for
    the OA bank format, ``content.starter_code``."""
    for source in (problem.starter_code, (problem.content or {}).get("starter_code")):
        if isinstance(source, str) and source.strip():
            return source
        if isinstance(source, dict):
            code = source.get("python") or next(
                (v for v in source.values() if isinstance(v, str) and v.strip()), ""
            )
            if code:
                return code
    return ""


def bank_problem_out(problem: Problem) -> BankProblemOut:
    """The picker's view of a bank problem: no test cases, no answers."""
    statement = problem.statement or str((problem.content or {}).get("statement") or "")
    return BankProblemOut(
        id=f"{problem.id}@{problem.version}",
        title=problem.title,
        statement=statement,
        starter_code=starter_code_of(problem),
        difficulty=problem.difficulty,
    )


def _writable(target: InterviewSession) -> None:
    """409 unless ``target`` is a human-led session that is not closed."""
    if target.mode != SessionMode.HUMAN_LED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a human-led session has a notepad and interviewer notes",
        )
    if target.status in _CLOSED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"The session is {target.status.value}",
        )


@router.get(
    "/sessions/{interview_id}/notepad",
    response_model=NotepadOut,
    dependencies=[PARTICIPANT_OR_STAFF],
    summary="The shared notepad of a human-led call (text, mode, shown problem)",
)
async def get_notepad(
    interview_id: UUID, db: DB
) -> NotepadOut:
    interview = await _get_or_404(db, interview_id)
    return notepad_out(interview.active_session.notepad)


@router.put(
    "/sessions/{interview_id}/notepad",
    response_model=NotepadOut,
    dependencies=[INTERVIEWER_OR_STAFF],
    summary="Save the shared notepad (the interviewer's autosave)",
)
async def put_notepad(
    interview_id: UUID, req: NotepadIn, db: DB
) -> NotepadOut:
    interview = await _get_or_404(db, interview_id)
    target = interview.active_session
    _writable(target)
    target.notepad = {**req.model_dump(), "updated_at": time.time()}
    await db.commit()
    return notepad_out(target.notepad)


@router.get(
    "/sessions/{interview_id}/notes",
    response_model=NotesOut,
    dependencies=[INTERVIEWER_OR_STAFF],
    summary="The interviewer's notes (never shown to the candidate)",
)
async def get_notes(
    interview_id: UUID, db: DB
) -> NotesOut:
    interview = await _get_or_404(db, interview_id)
    return NotesOut(text=interview.active_session.interviewer_notes or "")


@router.put(
    "/sessions/{interview_id}/notes",
    response_model=NotesOut,
    dependencies=[INTERVIEWER_OR_STAFF],
    summary="Save the interviewer's notes",
)
async def put_notes(
    interview_id: UUID, req: NotesIn, db: DB
) -> NotesOut:
    interview = await _get_or_404(db, interview_id)
    target = interview.active_session
    _writable(target)
    target.interviewer_notes = req.text
    await db.commit()
    return NotesOut(text=req.text)


@router.get(
    "/sessions/{interview_id}/bank-problems",
    response_model=list[BankProblemOut],
    dependencies=[INTERVIEWER_OR_STAFF],
    summary="Approved bank problems for the interviewer's picker (read-only)",
)
async def list_bank_problems(
    interview_id: UUID,
    db: DB,
    kind: Annotated[str, Query(pattern="^(dsa|project)$")] = "dsa",
) -> list[BankProblemOut]:
    """The HR bank API needs an HR login; an interviewer only has the link,
    so this read-only list (title, statement, starter code, difficulty) is
    what the picker shows. Test cases and quiz answers never leave."""
    await _get_or_404(db, interview_id)
    rows = (await db.scalars(
        select(Problem)
        .where(Problem.kind == kind, Problem.status == "approved")
        .order_by(Problem.title)
        .limit(_BANK_LIMIT)
    )).all()
    return [bank_problem_out(p) for p in rows]


@router.post(
    "/sessions/{interview_id}/end",
    response_model=EndInterviewResponse,
    summary="End the call (interviewer / HR): control:end, EVALUATING, post-session job",
)
async def end_call(
    request: Request,
    interview_id: UUID,
    db: DB,
    principal: Principal = PARTICIPANT_OR_STAFF,
) -> EndInterviewResponse:
    """The interviewer's "End interview", equivalent to the HR end: the
    room gets ``control:end`` at once (both browsers stop their recorders and
    upload the last part), then the shared end flow flips the session to
    EVALUATING and starts its post-session job. 409 when the session is not
    live. A candidate calling this path keeps the generic
    ``/sessions/{id}/end`` it shadows."""
    if principal.kind == "candidate":
        return await end_interview(request, interview_id, db)
    interview = await _get_or_404(db, interview_id)
    if interview.status not in _LIVE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "session_not_live",
                "message": "This session has no live call to end",
            },
        )
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name, {"type": "control:end"}
            )
        except Exception:  # noqa: BLE001 - _end_session broadcasts it again
            logger.warning("control:end for session %s not delivered", interview_id)
    await _end_session(
        db,
        interview,
        actor_type=principal.kind,  # interviewer | hr | service
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return EndInterviewResponse(
        interview_id=interview.id, status=interview.status, report=None
    )
