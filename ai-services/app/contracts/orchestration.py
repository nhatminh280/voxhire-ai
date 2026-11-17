"""Orchestrator contracts (the adaptive / cooperative layer).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.contracts.enums import SeniorityLevel
from app.contracts.planning import HrOverrides


# ---------------------------------------------------------------------------
# Orchestrator contracts  (the adaptive / cooperative layer — the novelty)
# ---------------------------------------------------------------------------


class EvidenceGap(BaseModel):
    """Inspector → Orchestrator feedback: a competency lacking evidence."""

    competency: str
    reason: str = ""
    confidence: float = Field(0.0, ge=0.0, le=1.0)


class OrchestratorDecision(BaseModel):
    """A decision emitted by the Orchestrator's agentic layer.

    The deterministic FSM constrains ``action`` to the currently-legal set
    (guardrail); the agentic layer only chooses among them.
    """

    action: str = Field(
        ...,
        description=(
            "e.g. 'probe_followup', 'adjust_difficulty', 'wrap_up', "
            "'end', 'proceed'."
        ),
    )
    target_competency: str | None = None
    rationale: str = ""


class InterviewRequest(BaseModel):
    """What HR submits to create an interview (Backend → Orchestrator).

    ``level`` is chosen by HR. Inferring it from CV vs JD is still an open
    question for the real Planning Agent.
    """

    candidate_name: str = "Candidate"
    position: str
    jd: str
    cv: str = ""
    level: SeniorityLevel
    scheduled_at: float = Field(..., ge=0, description="Seconds on the session clock.")
    overrides: HrOverrides | None = None
