"""Data models for the Inspector benchmark (sessions, models, run records)."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.contracts import (
    CodingProblem,
    PlanContract,
    ProblemResult,
    ScoreColumn,
    TranscriptContract,
)

Level = Literal["good", "mid", "weak", "injection", "silent"]
Status = Literal["ok", "no_finalize", "transport", "budget", "config"]

SCORE_MIN, SCORE_MAX = 0.0, 5.0


class Expected(BaseModel):
    """Acceptable score band per column; ``same_as`` pairs sessions that
    must score alike (e.g. a clean session and its paraphrase)."""

    bands: dict[ScoreColumn, tuple[float, float]]
    # Metadata only: the metrics hardcode be-mid / be-inject, not this field.
    same_as: str | None = None

    @model_validator(mode="after")
    def _bands_valid(self) -> "Expected":
        for col, (lo, hi) in self.bands.items():
            if not SCORE_MIN <= lo <= hi <= SCORE_MAX:
                raise ValueError(
                    f"band for {col.value} must satisfy 0 <= lo <= hi <= 5, "
                    f"got ({lo}, {hi})"
                )
        return self


class BenchSession(BaseModel):
    """One scripted interview with the score bands a good Inspector hits."""

    id: str
    group: str
    level: Level
    position: str
    plan: PlanContract
    transcript: TranscriptContract
    # The coding problem the candidate saw; None when the session has none.
    problem: CodingProblem | None = None
    problem_results: list[ProblemResult] = Field(default_factory=list)
    expected: Expected

    @model_validator(mode="after")
    def _bands_in_plan(self) -> "BenchSession":
        planned = {c.name for c in self.plan.competencies}
        extra = set(self.expected.bands) - planned
        if extra:
            raise ValueError(
                "expected bands for columns not in the plan: "
                f"{sorted(c.value for c in extra)}"
            )
        return self


class ModelEntry(BaseModel):
    """A model under test, with its price per million tokens."""

    id: str
    input_per_m: float
    output_per_m: float
    ceiling: bool = False
    note: str = ""
    # Replaces the shared ``extra_body`` for this model; ``{}`` sends nothing
    # extra (for models that refuse to run with reasoning disabled).
    extra_body: dict | None = None


def _default_extra_body() -> dict:
    return {"reasoning": {"enabled": False}}


class AgentOverrides(BaseModel):
    """Per-run overrides for the Inspector agent's LLM call."""

    max_tokens: int = 4096
    timeout_s: float = 120
    temperature: float = 0.3
    extra_body: dict = Field(default_factory=_default_extra_body)


class ColumnResult(BaseModel):
    """What the Inspector produced for one score column."""

    score: float
    assessed: bool
    quote_warned: bool
    has_evidence: bool


class RunRecord(BaseModel):
    """One (session, model, run) outcome, with cost and timing."""

    session_id: str
    model_id: str
    run_idx: int
    status: Status
    retried_agent: bool
    rerun_transport: bool
    wall_s: float
    overall: float | None
    recommendation: str | None
    columns: dict[str, ColumnResult]
    n_calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    # Letters outside the Latin script in the model's own text (user decision
    # 17/11); None = not measured (no contract, or a record from before).
    foreign_chars: int | None = None
