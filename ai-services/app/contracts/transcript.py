"""Transcript contract (Orchestrator <- Interview Agent, streamed).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.contracts.enums import SessionPhase


# ---------------------------------------------------------------------------
# Transcript contract  (Orchestrator ← Interview Agent, streamed)
# ---------------------------------------------------------------------------


class TranscriptTurn(BaseModel):
    role: str = Field(..., pattern="^(agent|candidate|interviewer)$")  # interviewer: v2 quan_sat (spec 8.1)
    content: str
    name: str | None = None  # who spoke, only for an interviewer turn (the name they typed at the door)
    ts: float | None = None
    # Which competency this turn was probing (set by the adaptive orchestrator).
    competency: str | None = None
    phase: SessionPhase | None = None  # which part of the session this turn belongs to


class TranscriptContract(BaseModel):
    interview_id: str
    turns: list[TranscriptTurn] = Field(default_factory=list)
