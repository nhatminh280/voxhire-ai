"""Where the live session stands, for the room's screens (worker -> ``ui:progress``).

``progress_of`` carries no question text: the worker broadcasts it to the whole room, and the
candidate must not see what comes next. ``hr_questions_of`` does carry the text of the questions
the HR observer added; the worker sends it to the observer only.
"""

from __future__ import annotations

from typing import Any

from app.contracts import CodingMode, InterviewContext, InterviewState as S, SessionMode, SessionPhase, SessionType
from app.orchestrator.fsm import asked_main_count, hr_question_refusal, phase_of, planned_qa

_ORDER = (SessionPhase.quiz, SessionPhase.qa, SessionPhase.coding, SessionPhase.closing)
_RANK_BEFORE = frozenset({S.created, S.planned, S.assigned, S.scheduled, S.precheck})
_IN_ROOM = frozenset({S.in_quiz, S.in_qa, S.in_coding, S.in_closing})
_RANK_AFTER = frozenset({S.awaiting_hr, S.evaluating, S.awaiting_review, S.completed, S.failed,
                         S.canceled})


def _rank(ctx: InterviewContext) -> int:
    """0..3 = the part under way (quiz, Q&A, coding, closing); -1 before the session, 4 after it."""
    state = ctx.resume_to if ctx.state == S.disconnected else ctx.state
    if state in _RANK_BEFORE:
        return -1
    if state in _RANK_AFTER or state is None:
        return 4
    return {S.in_quiz: 0, S.in_qa: 1, S.in_coding: 2, S.in_closing: 3}[state]


def progress_of(ctx: InterviewContext) -> dict[str, Any] | None:
    """Parts of the session (quiz, Q&A, coding) with their status and question number."""
    if ctx.assignment is None:
        return None
    rank = _rank(ctx)
    current = phase_of(ctx)
    asked = asked_main_count(ctx)
    overrides = ctx.request.overrides
    skip_coding = bool(overrides and overrides.skip_coding)
    closing = bool(overrides and overrides.closing_minutes)
    totals = (len(ctx.assignment.quiz), len(planned_qa(ctx)), len(ctx.directive.problems), 0)
    parts = []
    for i, (phase, total) in enumerate(zip(_ORDER, totals)):
        if (phase == SessionPhase.coding and skip_coding) or (phase == SessionPhase.closing and not closing):
            continue
        status = "done" if i < rank else "current" if i == rank else "upcoming"
        index = None
        if status == "current" and phase == SessionPhase.qa:
            index = min(asked, total) or None  # the main question being asked (1-based)
        elif status == "current" and phase == SessionPhase.coding:
            index = ctx.problem_index + 1
        if phase == SessionPhase.coding and ctx.directive.coding_mode == CodingMode.project:
            phase = SessionPhase.project  # same part, the name the room shows (I8)
        parts.append({"phase": phase.value, "status": status, "index": index, "total": total})
    return {
        "phase": current.value if current is not None else None,
        "parts": parts,
        "accepts_hr_questions": hr_question_refusal(ctx, SessionPhase.qa) is None,
    }


def _v2_state(ctx: InterviewContext) -> S | None:
    """The part state a v2 session stands in: the remembered one while disconnected or waiting for HR."""
    if ctx.state in (S.disconnected, S.awaiting_hr):
        return ctx.resume_to
    return ctx.state


def _v2_part_phases(ctx: InterviewContext) -> list[SessionPhase]:
    spec = ctx.spec
    if spec.session_type == SessionType.oa:
        return ([SessionPhase.quiz] if spec.oa.quiz is not None else []) + (
            [SessionPhase.coding] if spec.oa.coding is not None else [])
    if spec.session_type == SessionType.human:
        return [SessionPhase.qa, SessionPhase.coding]
    if spec.mode == SessionMode.quan_sat:
        return [SessionPhase.qa]
    return [SessionPhase.qa] + ([SessionPhase.closing] if ctx.request.overrides.closing_minutes else [])


def progress_v2(ctx: InterviewContext) -> dict[str, Any]:
    """v2 ``progress`` (spec 4.2): the parts of this session type, the open part's ``deadline``; no question text.

    A human session lists Q&A and coding, and the one not open is ``upcoming`` (the interviewer picks the order).
    ``deadline`` is the open part's, the saved one while disconnected, ``None`` otherwise.
    """
    state = _v2_state(ctx)
    live = ctx.state in (S.disconnected, S.awaiting_hr)
    phase = {S.in_quiz: SessionPhase.quiz, S.in_qa: SessionPhase.qa, S.in_coding: SessionPhase.coding,
             S.in_closing: SessionPhase.closing}.get(state)
    # before the session (nothing opened, e.g. a no-show) -1; after it 4; else the open part's rank
    rank = _ORDER.index(phase) if phase is not None else 4 if ctx.state in _RANK_AFTER and not live else -1
    human = ctx.spec.session_type == SessionType.human
    ai_screening = ctx.spec.session_type == SessionType.screening and ctx.spec.mode == SessionMode.ai
    totals = {SessionPhase.quiz: len(ctx.assignment.quiz), SessionPhase.qa: len(planned_qa(ctx)),
              SessionPhase.coding: len(ctx.assignment.problems), SessionPhase.closing: 0}
    parts = []
    for part in _v2_part_phases(ctx):
        i = _ORDER.index(part)
        if part == phase:
            status = "current"
        elif human:
            status = "done" if rank == 4 else "upcoming"
        else:
            status = "done" if i < rank else "upcoming"
        index = None
        if status == "current" and part == SessionPhase.qa and ai_screening:
            index = min(asked_main_count(ctx), totals[part]) or None
        elif status == "current" and part == SessionPhase.coding:
            index = ctx.problem_index + 1
        parts.append({"phase": part.value, "status": status, "index": index, "total": totals[part]})
    deadline = ctx.deadline if ctx.state in _IN_ROOM else ctx.saved_deadline if ctx.state == S.disconnected else None
    return {
        "phase": phase.value if phase is not None else None,
        "parts": parts,
        "deadline": deadline,
        "accepts_hr_questions": ai_screening and hr_question_refusal(ctx, SessionPhase.qa) is None,
    }


def hr_questions_of(ctx: InterviewContext) -> list[dict[str, Any]]:
    """The HR observer's live questions: ``queued`` -> ``asked``, or ``not_reached`` when the
    part ended first (Q&A time ran out before the end of the queue)."""
    if not ctx.hr_questions:
        return []
    planned = planned_qa(ctx)
    live = [h for h in ctx.hr_questions if h.phase == SessionPhase.qa]
    base = len(planned) - len(live)
    asked = asked_main_count(ctx)
    over = _rank(ctx) > 1  # Q&A is over from the coding part on
    out = []
    for k, h in enumerate(live):
        position = base + k
        status = "asked" if position < asked else "not_reached" if over else "queued"
        out.append({"id": h.id, "text": h.text, "phase": h.phase.value, "status": status,
                    "position": position + 1, "total": len(planned)})
    return out
