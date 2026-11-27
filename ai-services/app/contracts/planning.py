"""Planning contract (Orchestrator <- Planning Agent).

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from app.contracts.enums import CodingMode, Difficulty, SeniorityLevel
from app.contracts.values import Competency, JdSkill, SkillEvidence
from app.contracts.assignment import QaQuestion  # noqa: F401 (forward ref list["QaQuestion"])


# ---------------------------------------------------------------------------
# Planning contract  (Orchestrator ← Planning Agent)
# ---------------------------------------------------------------------------


class PlanContract(BaseModel):
    """Output of the Planning Agent: the CV/JD analysis (kept on reschedule, #27).

    Timing and the coding format are not here: they come from the per-level
    defaults + HR overrides (``AssignmentDirective``, I10).
    """

    seniority_level: SeniorityLevel
    seniority_reason: str = Field("", max_length=160)
    domain: str = ""
    competencies: list[Competency] = Field(..., min_length=3)
    jd_skills: list[JdSkill] = Field(..., min_length=1)
    skill_evidence: list[SkillEvidence] = Field(default_factory=list)

    # Human-facing prose (optional, non-load-bearing).
    interview_narrative: str = ""
    evaluation_narrative: str = ""

    source: str = "planning-agent"

    @model_validator(mode="after")
    def _columns_consistent(self) -> "PlanContract":
        names = [c.name for c in self.competencies]
        if len(names) != len(set(names)):
            raise ValueError("each score column may appear only once")
        missing = {s.column for s in self.jd_skills} - set(names)
        if missing:
            raise ValueError(
                f"jd_skills point at columns with no weight: {sorted(m.value for m in missing)}"
            )
        return self


class ProblemSpec(BaseModel):
    """One coding item to build: difficulty + its own clock (I9, I11)."""

    difficulty: Difficulty
    minutes: int = Field(..., ge=1, le=60)


class AssignmentDirective(BaseModel):
    """What the Assignment Agent must build.

    Computed by the Orchestrator from per-level defaults + HR overrides
    (orchestrator/config.py, I10); no LLM decides it.
    """

    coding_mode: CodingMode  # dsa = coding interview (intern/junior), project = mid/senior (I7)
    ai_assistant_enabled: bool
    # v2 sessions may leave a part out (0 = none); v1 stays strict through ``directive_for`` and ``_assignment_ready``.
    quiz_count: int = Field(..., ge=0, le=20)
    quiz_minutes: int = Field(..., ge=0, le=30)
    qa_minutes: int = Field(..., ge=0, le=30)
    problems: list[ProblemSpec] = Field(..., min_length=0, max_length=5)

    @model_validator(mode="after")
    def _consistent(self) -> "AssignmentDirective":
        if self.ai_assistant_enabled != (self.coding_mode == CodingMode.project):
            raise ValueError("the AI assistant is on exactly in project mode (I8)")
        if self.coding_mode == CodingMode.project and len(self.problems) > 2:
            raise ValueError("project mode has 1-2 projects (I9)")
        return self


class HrOverrides(BaseModel):
    """Per-session changes HR makes when creating the interview (I10)."""

    quiz_count: int | None = Field(None, ge=1, le=20)
    quiz_minutes: int | None = Field(None, ge=1, le=30)
    qa_minutes: int | None = Field(None, ge=1, le=30)
    problems: list[ProblemSpec] | None = Field(None, min_length=1, max_length=5)
    coding_mode: CodingMode | None = None  # HR forces DSA or project; None = the level/position rule
    # B11: the Q&A questions HR approved on plan review, in asking order (must-ask first, ``required``).
    # Asked verbatim before the generated ones; a generated question with the same text is dropped.
    qa_questions: list["QaQuestion"] | None = Field(None, max_length=40)
    # Structure v2 (create form): no test part at all -> the session goes from Q&A to the closing.
    skip_coding: bool = False
    # Structure v2: the candidate's questions after coding (None = no such part) and the facts the
    # agent may answer from (anything else: HR follows up).
    closing_minutes: int | None = Field(None, ge=1, le=30)
    closing_facts: list[str] = Field(default_factory=list, max_length=20)
