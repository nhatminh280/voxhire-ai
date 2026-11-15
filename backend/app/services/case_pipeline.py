"""A case approved without a session structure becomes a pipeline (task 3.17a).

Decision 2026-11-15 (SOW-12 3.17): the old single session (quiz / Q&A /
coding run by the AI, its questions generated live) is split when HR
approves the case, so every session runs from a frozen structure:

- the test (HR's "Test" part, when on) → an **OA** session: one timed phase
  (coding / project / quiz) on the case's assignment, minutes from the
  create form (30 by default);
- the plan's reviewed questions → a **Screening, AI-led** session: one voice
  phase per plan phase, read word for word.

The first session (id = the case id, the candidate's existing link) becomes
the OA when there is a test, else the screening. A screening that follows an
OA gets its own room, link and time: the OA's end plus a short gap. A case
whose plan has no phases (an old plan format) is left as it was.
"""

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus, SessionMode, SessionType
from app.models.interview import Interview
from app.models.session import InterviewSession
from app.services import (
    assignment_agent,
    case_sources,
    interview_service,
    livekit_service,
)

OA_DEFAULT_MINUTES = 30
GAP_MINUTES = 5  # between the end of the OA and the start of the screening
# Plan phase kind → voice phase kind of the screening (the AI only reads).
PLAN_TO_VOICE = {"intro": "intro", "quiz": "qa", "qa": "qa", "coding": "qa", "wrapup": "closing"}


@dataclass
class Split:
    sessions: list[InterviewSession] = field(default_factory=list)  # every session now scheduled
    added: list[InterviewSession] = field(default_factory=list)  # created here (need an invite)


def needs_split(interview: Interview) -> bool:
    """The case's first session, approved with no structure, from a plan with phases.

    Never a case that already has an OA session: a three-phase case (SOW-13
    P1, people_service.ensure_phases) would get a second OA + screening."""
    target = interview.active_session
    return (target.id == interview.id and not target.structure
            and bool((interview.plan or {}).get("phases"))
            and not any(s.type == SessionType.OA for s in interview.sessions))


def screening_structure(interview: Interview) -> dict | None:
    phases = [
        {"id": p["id"], "kind": PLAN_TO_VOICE.get(p.get("kind"), "qa"),
         "refs": {"from_case": case_sources.PLAN_QUESTIONS, "plan_phase": p["id"]}}
        for p in (interview.plan or {}).get("phases") or []
        if p.get("id") and case_sources.plan_questions(interview, p["id"])
    ]
    return {"version": 1, "phases": phases} if phases else None


def oa_structure(interview: Interview) -> dict | None:
    assignment = interview.assignment or {}
    if not assignment or not assignment_agent.test_enabled(interview):
        return None
    if assignment.get("type") == "cognitive":
        kind = "quiz"
    elif ((assignment.get("coding") or {}).get("mode")) == "project":
        kind = "project"
    else:
        kind = "coding"
    minutes = int(assignment_agent.test_spec(interview).get("minutes") or OA_DEFAULT_MINUTES)
    problems = assignment.get("problems") or []
    if kind == "coding" and len(problems) > 1:
        # One timed phase per problem (the time split evenly): submitting or
        # running out on one opens the next, as the coding screen expects.
        each = max(1, minutes // len(problems))
        return {"version": 1, "phases": [
            {"id": f"test-{i + 1}", "kind": "coding", "minutes": each,
             "refs": {"from_case": case_sources.ASSIGNMENT, "problem_index": i}}
            for i in range(len(problems))
        ]}
    refs: dict = {"from_case": case_sources.ASSIGNMENT}
    if kind in ("coding", "project"):
        refs["problem_index"] = 0
    return {"version": 1, "phases": [{"id": "test", "kind": kind, "minutes": minutes, "refs": refs}]}


def oa_minutes(structure: dict) -> int:
    return sum(int(p.get("minutes") or 0) for p in structure.get("phases") or [])


async def split(db: AsyncSession, interview: Interview) -> Split:
    """Give the just-approved first session its structure and add the screening after
    an OA. Call after the first session is scheduled (room, link, time); caller commits."""
    first = interview.active_session
    oa, screening = oa_structure(interview), screening_structure(interview)
    out = Split(sessions=[first])
    if oa is None and screening is None:
        return out
    if oa is None:
        first.structure = screening  # stays screening / AI-led
        return out
    first.type, first.mode, first.structure = SessionType.OA, SessionMode.PROCTORED, oa
    if screening is None:
        return out
    await _make_room_after(db, first)
    second = InterviewSession(
        id=uuid.uuid4(), interview_id=interview.id, order=first.order + 1,
        type=SessionType.SCREENING, mode=SessionMode.AI_LED, structure=screening,
        status=InterviewStatus.SCHEDULED,
        scheduled_at=first.scheduled_at + timedelta(minutes=oa_minutes(oa) + GAP_MINUTES),
    )
    second.room_name = livekit_service.room_name_for(second.id)
    db.add(second)
    await db.flush()
    interview.bind_session(second)
    try:
        second.meeting_url = interview_service.candidate_meeting_url(interview)
    finally:
        interview.bind_session(first)
    out.sessions.append(second)
    out.added.append(second)
    return out


async def _make_room_after(db: AsyncSession, first: InterviewSession) -> None:
    """Sessions HR already added keep their order, one place further down."""
    later = (await db.scalars(
        select(InterviewSession)
        .where(InterviewSession.interview_id == first.interview_id,
               InterviewSession.order > first.order)
        .order_by(InterviewSession.order.desc())
    )).all()
    for s in later:  # from the last, so the unique (interview, order) never clashes
        s.order += 1
        await db.flush()
