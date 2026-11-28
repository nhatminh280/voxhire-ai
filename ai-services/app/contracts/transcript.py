"""Transcript contract (Orchestrator <- Interview Agent, streamed).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.contracts.enums import SessionPhase


# ---------------------------------------------------------------------------
# Transcript contract  (Orchestrator ← Interview Agent, streamed)
# ---------------------------------------------------------------------------


PART_REF_PATTERN = r"^[A-Za-z0-9_.:-]{1,80}$"  # the worker's id of one committed piece of a candidate turn
REPORT_TEXTS_MAX = 400  # ``InterviewContext.report_texts``: revised pieces kept per session; later ones are refused


class TurnPart(BaseModel):
    """One committed piece of a candidate turn, as the worker heard it (live text). ``ref`` names it for
    ``transcript_revised``; a piece without one (an old worker, a merged-in line with no pieces) is never revised.
    A ``ref`` must be unique within the SESSION (across worker jobs): the worker prefixes it with its job id. The
    Orchestrator keeps the first revision of a ref and refuses any later one, so a repeated ref can never move text."""

    ref: str | None = Field(None, pattern=PART_REF_PATTERN)
    text: str


class TranscriptTurn(BaseModel):
    role: str = Field(..., pattern="^(agent|candidate|interviewer)$")  # interviewer: v2 quan_sat (spec 8.1)
    content: str
    name: str | None = None  # who spoke, only for an interviewer turn (the name they typed at the door)
    ts: float | None = None
    # Candidate turns only: when the candidate began speaking (the Orchestrator's clock), the earliest of a merged turn.
    # None: the worker did not say (an old one, a rejoin); readers fall back to ``ts``.
    started_at: float | None = None
    # Which competency this turn was probing (set by the adaptive orchestrator).
    competency: str | None = None
    phase: SessionPhase | None = None  # which part of the session this turn belongs to
    # Candidate turns only. Empty = legacy: ``content`` is the one piece. Else ``" ".join(p.text for p in parts) == content``;
    # ``content`` (the live text) is never overwritten, a re-transcribed piece lives in ``InterviewContext.report_texts``.
    parts: list[TurnPart] = Field(default_factory=list)


def post_session_text(turn: TranscriptTurn, report_texts: dict[str, str]) -> str:
    """What HR reads after the session: the turn's pieces, each re-transcribed text where there is one (``report_texts``
    by ``ref``), else the live text, joined by one space. ``content`` for a turn without pieces."""
    if not turn.parts:
        return turn.content
    return " ".join(report_texts.get(p.ref, p.text) if p.ref is not None else p.text for p in turn.parts)


class TranscriptContract(BaseModel):
    interview_id: str
    turns: list[TranscriptTurn] = Field(default_factory=list)
