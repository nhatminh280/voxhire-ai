"""OA test phases: timed on screen, auto-submitted at the deadline (D13, task 3.4).

The server clock is the only clock. The candidate's answers / code arrive
as quiz_answered / code_snapshot / code_run; part_submitted submits the
phase; at the deadline the last saved state is submitted for them. A
paused session freezes the deadline (fsm._pause); a disconnected one keeps
it running. Nothing here speaks.
"""

from __future__ import annotations

from app.contracts import (
    Effect,
    InterviewContext,
    InterviewState,
    PhaseResult,
    PhaseStarted,
)
from app.orchestrator import phases

S = InterviewState


def _refs(phase: dict) -> list[str]:
    refs = (phase.get("refs") or {}).get("problems") or []
    return list(refs) if isinstance(refs, list) else [refs]


def start(c: InterviewContext, phase_index: int, at: float) -> list[Effect]:
    phase = phases.phases_of(c)[phase_index]
    minutes = phase.get("minutes")
    c.state, c.phase_index, c.cursor = S.in_phase, phase_index, None
    c.phase_started_at, c.warned = at, False
    c.deadline = at + minutes * 60 if minutes else None
    c.quiz_draft, c.latest_code, c.latest_code_at, c.last_run = {}, "", None, None
    return [_started(c, phase)]


def _started(c: InterviewContext, phase: dict) -> PhaseStarted:
    return PhaseStarted(phase_id=phase.get("id"), kind=phase.get("kind"), deadline=c.deadline,
                        problem_refs=_refs(phase))


def submit(c: InterviewContext, at: float, auto: bool) -> list[Effect]:
    phase = phases.current_phase(c)
    c.phase_results.append(PhaseResult(
        phase_id=phase.get("id"), kind=phase.get("kind"), started_at=c.phase_started_at or at,
        submitted_at=at, auto_submitted=auto, quiz_answers=dict(c.quiz_draft),
        code=c.latest_code, last_run=c.last_run,
    ))
    c.deadline = None
    return phases.enter_phase(c, c.phase_index + 1, at)


def on_rejoin(c: InterviewContext) -> list[Effect]:
    """Back on the page: the same phase with its (still running) deadline — not a restart."""
    phase = phases.current_phase(c)
    return [_started(c, phase)] if phase is not None else []
