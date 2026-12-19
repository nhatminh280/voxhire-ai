"""Request and response shapes of the ranking routes (backend issue #89), plus the input limits.

Scores arrive on 0-100 (or ``None``); ``candidate_id`` is an opaque id (the backend sends the case id). Every field of
``criteria`` is optional: the defaults are the weights 0.45 / 0.15 / 0.40, school and custom boosts off.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_CANDIDATES = 200
MAX_CV_CHARS = 50_000
MAX_JD_CHARS = 100_000
MAX_NAME_CHARS = 200
MAX_LIST = 50
MAX_BOOST = 0.2
MAX_WEIGHT = 1000.0
MAX_NOTE_CHARS = 2000

Flag = Literal[
    "oa_missing", "interview_missing", "school_not_found", "cv_fit_missing", "evidence_missing", "not_final_stage"
]
Warning_ = Literal["mixed_grader_versions", "mixed_stages", "must_have_unavailable"]


class _In(BaseModel):
    """Inputs ignore extra keys (the backend may send more than the contract names) and read ``null`` as "not sent":
    the backend's text columns are nullable, so one ``null`` must not turn a whole batch into a 422."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _nulls_are_defaults(cls, data):
        if not isinstance(data, dict):
            return data
        return {k: ([x for x in v if x is not None] if isinstance(v, list) else v) for k, v in data.items() if v is not None}


class Jd(_In):
    position: str = Field(default="", max_length=MAX_NAME_CHARS)
    text: str = Field(default="", max_length=MAX_JD_CHARS)
    must_have: list[str] = Field(default_factory=list, max_length=MAX_LIST)
    language: Literal["vi", "en"] = "en"

    @field_validator("must_have", mode="before")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for s in v if isinstance(v, list) else []:
            s = " ".join(str(s).split())[:MAX_NAME_CHARS] if s is not None else ""
            if s and s.casefold() not in {x.casefold() for x in out}:
                out.append(s)
        return out


class Weights(_In):
    interview: float = Field(default=0.45, ge=0, le=MAX_WEIGHT)
    oa: float = Field(default=0.15, ge=0, le=MAX_WEIGHT)
    cv_fit: float = Field(default=0.40, ge=0, le=MAX_WEIGHT)

    @model_validator(mode="after")
    def _positive_sum(self) -> Weights:
        if self.interview + self.oa + self.cv_fit <= 0:
            raise ValueError("weights must have a positive sum")
        return self


class SchoolCriterion(_In):
    enabled: bool = False
    top_schools: list[str] = Field(default_factory=list, max_length=MAX_LIST)
    boost: float = Field(default=0.04, ge=0, le=MAX_BOOST)

    @field_validator("top_schools", mode="before")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for s in v if isinstance(v, list) else []:
            s = " ".join(str(s).split())[:MAX_NAME_CHARS] if s is not None else ""
            if s and s.casefold() not in {x.casefold() for x in out}:
                out.append(s)
        return out


class CustomCriterion(_In):
    enabled: bool = False
    text: str = Field(default="", max_length=1000)
    boost: float = Field(default=0.05, ge=0, le=MAX_BOOST)


class Criteria(_In):
    weights: Weights = Field(default_factory=Weights)
    school: SchoolCriterion = Field(default_factory=SchoolCriterion)
    custom: CustomCriterion = Field(default_factory=CustomCriterion)


class OaIn(_In):
    score: float | None = Field(default=None, ge=0, le=100)


class Column(_In):
    name: str = ""

    @field_validator("name", mode="before")
    @classmethod
    def _cut_name(cls, v):
        return str(v)[:MAX_NAME_CHARS]

    score: float | None = Field(default=None, ge=0, le=100)


class Grader(_In):
    model: str = ""
    prompt_version: str = ""

    @field_validator("model", "prompt_version", mode="before")
    @classmethod
    def _cut(cls, v):
        return str(v)[:MAX_NAME_CHARS]


class InterviewIn(_In):
    score: float | None = Field(default=None, ge=0, le=100)
    stage: int | None = Field(default=None, ge=1, le=9)
    columns: list[Column] = Field(default_factory=list, max_length=MAX_LIST)
    grader: Grader | None = None


class StoredSkill(_In):
    skill: str = Field(max_length=MAX_NAME_CHARS)
    status: Literal["evidenced", "listed_only", "absent"]
    quote: str = Field(default="", max_length=400)


class StoredReading(_In):
    """What a ranking already read for this candidate (its ``cv_fit.score``, ``components.school_boost`` /
    ``custom_boost`` and ``cv_fit.skills``). With it the model is not called for that candidate, so a comparison gives
    the same numbers as the ranking it follows."""

    cv_fit: float | None = Field(default=None, ge=0, le=100)
    school_boost: float = Field(default=0.0, ge=0, le=MAX_BOOST)
    custom_boost: float = Field(default=0.0, ge=0, le=MAX_BOOST)
    skills: list[StoredSkill] = Field(default_factory=list, max_length=MAX_LIST)


class CandidateIn(_In):
    @field_validator("hr_note", mode="before", check_fields=False)
    @classmethod
    def _cut_note(cls, v):
        return str(v)[:MAX_NOTE_CHARS]

    candidate_id: str = Field(min_length=1, max_length=100)
    cv_text: str = Field(default="", max_length=MAX_CV_CHARS)
    oa: OaIn = Field(default_factory=OaIn)
    interview: InterviewIn = Field(default_factory=InterviewIn)
    hr_note: str = ""  # not used in the score; cut to MAX_NOTE_CHARS, never a reason to refuse a batch
    stored: StoredReading | None = None


class RankRequest(_In):
    jd: Jd = Field(default_factory=Jd)
    criteria: Criteria = Field(default_factory=Criteria)
    candidates: list[CandidateIn] = Field(min_length=1, max_length=MAX_CANDIDATES)

    @model_validator(mode="after")
    def _unique_ids(self) -> RankRequest:
        ids = [c.candidate_id for c in self.candidates]
        if len(set(ids)) != len(ids):
            raise ValueError("candidate_id must be unique")
        return self


class CompareRequest(_In):
    """``final_stage`` is the batch's final stage (the highest ``interview.stage`` in the batch): a pair alone cannot know
    it. Left out, the higher stage of the two is used."""

    jd: Jd = Field(default_factory=Jd)
    criteria: Criteria = Field(default_factory=Criteria)
    a: CandidateIn
    b: CandidateIn
    final_stage: int | None = Field(default=None, ge=1, le=9)

    @model_validator(mode="after")
    def _different(self) -> CompareRequest:
        if self.a.candidate_id == self.b.candidate_id:
            raise ValueError("a and b must be different candidates")
        return self


class Components(BaseModel):
    interview: float | None = None
    oa: float | None = None
    cv_fit: float | None = None
    school_boost: float = 0.0
    custom_boost: float = 0.0


class SkillEvidence(BaseModel):
    skill: str
    status: Literal["evidenced", "listed_only", "absent"]
    quote: str = ""


class CvFit(BaseModel):
    score: int | None = None
    skills: list[SkillEvidence] = Field(default_factory=list)


class Explanation(BaseModel):
    one_line: str
    details: list[str] = Field(default_factory=list)


class RankedCandidate(BaseModel):
    candidate_id: str
    rank: int
    score_100: int
    components: Components
    cv_fit: CvFit
    explanation: Explanation
    flags: list[Flag] = Field(default_factory=list)
    near_tie_with: list[str] = Field(default_factory=list)
    # must-haves of the job that the CV does not show in real use (a name in a skills list is not enough); the HR filter
    missing_must_have: list[str] = Field(default_factory=list)
    meets_must_have: bool | None = None  # None: no must-haves, or the CV or the skill reading is not available


class RankMeta(BaseModel):
    weights_used: dict[str, float]
    school_applied: bool
    grader_versions: list[str] = Field(default_factory=list)
    warnings: list[Warning_] = Field(default_factory=list)
    cost_usd: float = 0.0
    must_have: list[str] = Field(default_factory=list)  # the skills the evidence was checked against
    must_have_source: Literal["request", "jd", "none"] = "none"  # sent by the caller, read from the JD, or not available


class RankResponse(BaseModel):
    ranking: list[RankedCandidate]
    meta: RankMeta


class CompareComponents(BaseModel):
    a: Components
    b: Components


class CompareResponse(BaseModel):
    winner: Literal["A", "B", "tie"]
    components: CompareComponents
    reasons: list[str]
    confidence: Literal["high", "medium", "low"]
    flags: dict[str, list[Flag]] = Field(default_factory=dict)
    missing_must_have: dict[str, list[str]] = Field(default_factory=dict)
