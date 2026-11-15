"""Where the live session stands, for the room's screens (worker -> ``ui:progress``).

``progress_of`` carries no question text: the worker broadcasts it to the whole room, and the
candidate must not see what comes next. ``hr_questions_of`` does carry the text of the questions
the HR observer added; the worker sends it to the observer only.
"""

from __future__ import annotations

from typing import Any

from app.contracts import CodingMode, InterviewContext, InterviewState as S, SessionPhase
from app.orchestrator import answer, phases
from app.orchestrator.fsm import asked_main_count, hr_question_refusal, phase_of, planned_qa

_ORDER = (SessionPhase.quiz, SessionPhase.qa, SessionPhase.coding, SessionPhase.closing)
_RANK_BEFORE = frozenset({S.created, S.planned, S.assigned, S.scheduled, S.precheck})
_RANK_AFTER = frozenset({S.awaiting_hr, S.evaluating, S.awaiting_review, S.completed, S.failed,
                         S.canceled})


def _live_state(ctx: InterviewContext) -> S | None:
    """The state the session is really in: through a pause and a disconnect (SOW-08)."""
    state = ctx.paused_resume_to if ctx.state == S.paused else ctx.state
    return ctx.resume_to if state == S.disconnected else state


def _rank(ctx: InterviewContext) -> int:
    """0..3 = the part under way (quiz, Q&A, coding, closing); -1 before the session, 4 after it."""
    state = _live_state(ctx)
    if state in _RANK_BEFORE:
        return -1
    if state in _RANK_AFTER or state is None:
        return 4
    return {S.in_quiz: 0, S.in_qa: 1, S.in_coding: 2, S.in_closing: 3, S.in_phase: 1}[state]


def _phase_progress(ctx: InterviewContext) -> dict[str, Any]:
    """A snapshot session's phases (SOW-11): status, and the question number of a voice phase."""
    state = _live_state(ctx)
    before, after = state in _RANK_BEFORE, state in _RANK_AFTER or state is None
    parts = []
    for i, phase in enumerate(phases.phases_of(ctx)):
        status = ("upcoming" if before else "done" if after or i < ctx.phase_index
                  else "current" if i == ctx.phase_index else "upcoming")
        total = len(answer.questions_of(ctx, i)) if phase.get("kind") in phases.VOICE_KINDS else 0
        index = ctx.cursor.question_index + 1 if status == "current" and ctx.cursor else None
        parts.append({"phase": phase.get("kind"), "id": phase.get("id"), "status": status,
                      "index": index, "total": total})
    current = phases.current_phase(ctx) if not (before or after) else None
    return {"phase": (current or {}).get("kind"), "parts": parts,
            "accepts_hr_questions": False, "paused": ctx.state == S.paused}


def progress_of(ctx: InterviewContext) -> dict[str, Any] | None:
    """Parts of the session (quiz, Q&A, coding) with their status and question number."""
    if phases.snapshot_flow(ctx):
        return _phase_progress(ctx)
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
