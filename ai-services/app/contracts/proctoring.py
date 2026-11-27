"""Proctoring contracts (Orchestrator/Proctor Agent <- browser signals).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from app.contracts.enums import CodingMode, RiskLevel, SessionPhase, Severity


# ---------------------------------------------------------------------------
# Proctoring contracts  (Orchestrator/Proctor Agent ← browser signals)
# ---------------------------------------------------------------------------


class ProctorSignal(BaseModel):
    """One raw anti-cheat signal emitted by the candidate's browser.

    Input to the Proctor Agent's fusion layer. ``kind`` is open on purpose so
    new detectors (audio, keystroke, ...) can be added without a schema change.
    """

    kind: str
    severity: Severity
    ts: float
    detail: str = ""


class ProctorContext(BaseModel):
    """Orchestrator → Proctor: what the candidate is allowed to do right now.

    The reference browser hook has no notion of phase or policy. Passing it
    lets the Proctor discount behaviour that is legitimate in the current
    phase (e.g. looking down at the keyboard while coding).
    """

    phase: SessionPhase
    ai_assistant_enabled: bool = False
    coding_mode: CodingMode | None = None


class ProctorEpisode(BaseModel):
    """One violation episode: consecutive signals of one kind, merged server-side.

    The browser re-reports a persisting violation every 0.25–8 s, so counting
    raw signals conflates duration with frequency. Episodes are also the unit
    the ground-truth labels use (``CheatLabel`` segments). One episode = one
    realtime notification to HR; the candidate is never told (silent proctoring).
    """

    kind: str
    start_ts: float
    end_ts: float
    n_signals: int = Field(1, ge=1)
    phase: SessionPhase | None = None

    @model_validator(mode="after")
    def _ordered(self) -> "ProctorEpisode":
        if self.end_ts < self.start_ts:
            raise ValueError("end_ts must be >= start_ts")
        return self


class ProctorCheckpoint(BaseModel):
    """A silent proctoring checkpoint for HR: one episode of high-severity signals.

    ``start_s``/``end_s`` are seconds from the interview start (the recording
    offset HR seeks to). Counts, kind and times only; never candidate speech.
    """

    checkpoint_id: str
    kind: str
    start_ts: float
    end_ts: float
    start_s: float
    end_s: float
    n_signals: int = Field(1, ge=1)
    note: str = ""
    # v2 (spec 6.3), optional so the v1 shape and the Inspector side keep working
    session_id: str | None = None      # the session the mark belongs to; ``checkpoint_id`` starts with ``f"{session_id}:"``
    superseded_by: str | None = None   # id of the mark this one was merged into; the BE and the report skip such a mark


class SignalRecord(BaseModel):
    """A raw signal as stored by the Orchestrator, with the session part it arrived in.

    The Orchestrator keeps every signal, so the Proctor stays stateless and a
    resumed session loses nothing (durable state).
    """

    signal: ProctorSignal
    phase: SessionPhase | None = None


class RiskScore(BaseModel):
    """Proctor Agent output: a fused, calibrated risk assessment.

    Replaces the reference's fixed-threshold integrity summary. ``score`` is a
    continuous calibrated probability; ``level`` is the bucketed label.
    """

    score: float = Field(..., ge=0.0, le=1.0, description="Calibrated P(cheat).")
    level: RiskLevel
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    total_signals: int = 0
    high_severity_count: int = 0
    episodes: list[ProctorEpisode] = Field(default_factory=list)
    # Per-kind evidence for the noisy-OR score: sum of -ln(1 - P(real)) over that
    # kind's episodes, so score == 1 - exp(-sum(contributions.values())).
    contributions: dict[str, float] = Field(default_factory=dict)
    note: str = ""
