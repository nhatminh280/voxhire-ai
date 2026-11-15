"""A case's sessions: list, add, edit the structure (SOW-01 §6, task 2.6).

Approving a session reuses POST /sessions/{id}/approve (the generation
handler, mounted per session); every live route is under /sessions/{id}.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import STAFF_ONLY
from app.api.interviews._shared import _get_or_404
from app.common.enums import InterviewStatus, SessionMode, is_allowed_session_mode
from app.databases.session import get_session
from app.models.bank import QuestionSet
from app.models.session import InterviewSession
from app.schemas.bank import QuestionSetOut, SaveQuestionSet
from app.schemas.session import (
    UNTIMED_AI_KINDS,
    SessionCreate,
    SessionOut,
    SessionStructure,
)
from app.schemas.session_control import AudioStatus

router = APIRouter(tags=["sessions"])

# A structure is editable until the session is approved (it then gets a room
# and a snapshot is taken at start).
_EDITABLE = (InterviewStatus.DRAFT, InterviewStatus.CREATED)


def _out(s: InterviewSession) -> SessionOut:
    out = SessionOut.model_validate(s)
    out.has_recording = bool(s.recording_url)
    out.has_report = bool(s.report)
    audio = AudioStatus.of(s.audio)  # status only: the cache keys stay internal
    out.audio = audio.model_dump() if audio else None
    return out


def _check_structure(mode: str, structure: SessionStructure | None) -> None:
    if structure is None:
        return
    ids = [p.id for p in structure.phases]
    if len(ids) != len(set(ids)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "phase ids must be unique")
    if mode == SessionMode.AI_LED:
        timed = [p.id for p in structure.phases if p.kind in UNTIMED_AI_KINDS and p.minutes]
        if timed:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"AI-led voice phases are untimed (D11); remove minutes from: {', '.join(timed)}",
            )


@router.get(
    "/interviews/{interview_id}/sessions",
    response_model=list[SessionOut],
    dependencies=[STAFF_ONLY],
    summary="List a case's sessions in order",
)
async def list_sessions(
    interview_id: uuid.UUID, db: AsyncSession = Depends(get_session)
) -> list[SessionOut]:
    interview = await _get_or_404(db, interview_id)
    interview.primary_session  # noqa: B018 — every case has its first session
    return [_out(s) for s in interview.sessions]


@router.post(
    "/interviews/{interview_id}/sessions",
    response_model=SessionOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[STAFF_ONLY],
    summary="Add a session (round) to a case",
)
async def add_session(
    interview_id: uuid.UUID, req: SessionCreate, db: AsyncSession = Depends(get_session)
) -> SessionOut:
    interview = await _get_or_404(db, interview_id)
    if not is_allowed_session_mode(req.type, req.mode):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"a {req.type} session cannot be {req.mode}",
        )
    _check_structure(req.mode, req.structure)
    interview.primary_session  # noqa: B018 — order 1 exists before order 2
    await db.flush()
    last = await db.scalar(
        select(func.max(InterviewSession.order)).where(
            InterviewSession.interview_id == interview.id
        )
    )
    created = InterviewSession(
        interview_id=interview.id,
        order=(last or 0) + 1,
        type=req.type,
        mode=req.mode,
        status=InterviewStatus.DRAFT,
        structure=req.structure.model_dump() if req.structure else None,
        scheduled_at=req.scheduled_at,
        assignment_finished=False,
        assistant_enabled=True,
    )
    db.add(created)
    await db.commit()
    await db.refresh(created)
    return _out(created)


@router.get(
    "/sessions/{interview_id}",
    response_model=SessionOut,
    dependencies=[STAFF_ONLY],
    summary="One session",
)
async def get_one_session(
    interview_id: uuid.UUID, db: AsyncSession = Depends(get_session)
) -> SessionOut:
    interview = await _get_or_404(db, interview_id)
    return _out(interview.active_session)


@router.put(
    "/sessions/{interview_id}/structure",
    response_model=SessionOut,
    dependencies=[STAFF_ONLY],
    summary="Replace a session's structure (until it is approved)",
)
async def put_structure(
    interview_id: uuid.UUID,
    structure: SessionStructure,
    db: AsyncSession = Depends(get_session),
) -> SessionOut:
    interview = await _get_or_404(db, interview_id)
    target = interview.active_session
    if target.status not in _EDITABLE:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"the structure is locked once the session is {target.status.value}",
        )
    _check_structure(target.mode, structure)
    target.structure = structure.model_dump()
    await db.commit()
    await db.refresh(target)
    return _out(target)


@router.post(
    "/interviews/{interview_id}/plan/questions/save-as-set",
    response_model=QuestionSetOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[STAFF_ONLY],
    summary="Save the case's reviewed plan questions as a reusable question set",
)
async def save_plan_questions(
    interview_id: uuid.UUID, req: SaveQuestionSet, db: AsyncSession = Depends(get_session)
) -> QuestionSet:
    interview = await _get_or_404(db, interview_id)
    questions = [
        {"text": q["text"], "must_ask": bool(q.get("required")), "skippable": False,
         "rubric_ref": None}
        for phase in (interview.plan or {}).get("phases") or []
        for q in phase.get("questions") or []
        if q.get("text")
    ]
    if not questions:
        raise HTTPException(status.HTTP_409_CONFLICT, "the plan has no questions yet")
    saved = QuestionSet(
        name=req.name, type=req.type, language=interview.language or "en",
        questions=questions, version=1, status="approved", history=[],
        created_by=interview.created_by,
    )
    db.add(saved)
    await db.commit()
    await db.refresh(saved)
    return saved
