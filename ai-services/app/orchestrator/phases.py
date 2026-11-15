"""Walk a session's snapshot phases (SOW-11, tasks 3.2 / 3.4).

One generic in-session state (``in_phase``): voice phases of an AI-led
session ask questions (answer.py); test phases of an OA run timed on
screen (oa.py). Phases with nothing to do are skipped. After the last one
the session is evaluated; only an AI-led session says a closing line.
"""

from __future__ import annotations

from app.contracts import (
    Effect,
    InterviewContext,
    InterviewState,
    RunEvaluation,
    SayLine,
)
from app.orchestrator.session_lines import line

S = InterviewState
VOICE_KINDS = frozenset({"intro", "qa", "behavioral", "closing"})
TEST_KINDS = frozenset({"quiz", "coding", "project"})


def snapshot_flow(c: InterviewContext) -> bool:
    """A session run from a (non-legacy) snapshot by the FSM: AI-led or proctored OA."""
    snap = c.request.snapshot
    return bool(snap) and not snap.get("legacy") and c.request.mode in ("ai_led", "proctored")


def phases_of(c: InterviewContext) -> list[dict]:
    return (c.request.snapshot or {}).get("phases") or []


def current_phase(c: InterviewContext) -> dict | None:
    phases = phases_of(c)
    return phases[c.phase_index] if c.phase_index < len(phases) else None


def enter_phase(c: InterviewContext, start: int, at: float) -> list[Effect]:
    """Start the first phase at or after ``start`` that has something to do; finish when none."""
    # Imported here: both modules call back into this one.
    from app.orchestrator import answer, oa

    for i, phase in enumerate(phases_of(c)[start:], start):
        kind = phase.get("kind")
        if c.request.mode == "ai_led" and kind in VOICE_KINDS and answer.questions_of(c, i):
            return answer.ask(c, i, 0, at)
        if c.request.mode == "proctored" and kind in TEST_KINDS:
            return oa.start(c, i, at)
    return finish(c)


def finish(c: InterviewContext) -> list[Effect]:
    c.cursor = None
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
    if c.request.mode == "ai_led":
        return [SayLine(line_id="closing", text=line(c.request.language, "closing")), RunEvaluation()]
    return [RunEvaluation()]  # an OA has no voice
