"""Planning's CV analysis: read the CV against the JD, return a ``PlanContract``.

One model call (``cv_analysis`` in ``configs/llm.toml``) yields a compact
grounding; every proof quote it gives is checked against the CV text and dropped
when it is not really there. Any failure returns ``None`` and the caller goes on without a CV plan (a v2 session stores
none; the suggest step works from the JD alone): a session must never break because of this step.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from typing import Any

from pydantic import BaseModel, Field

from app.contracts import (
    Competency,
    InterviewRequest,
    JdSkill,
    PlanContract,
    ScoreColumn,
    SkillEvidence,
    SkillKind,
)

logger = logging.getLogger(__name__)

MAX_INPUT_CHARS = 12000  # CV and JD are each cut to this before they go to the model
MAX_SKILLS = 12
_SKILL_NAME_CHARS = 48
_EVIDENCE_CHARS = 160
_REASON_CHARS = 160
_SOURCE = "planning-cv"
_AGENT = "cv_analysis"

# Same fixed columns and weights as the mock planning (kept in step by hand).
_WEIGHTS = [
    (ScoreColumn.technical_depth, 35),
    (ScoreColumn.problem_solving, 25),
    (ScoreColumn.domain_knowledge, 20),
    (ScoreColumn.communication, 20),
]

CV_ANALYSIS_SYS = """You are a senior technical recruiter doing pre-interview analysis.
Read the JOB DESCRIPTION and CANDIDATE CV and extract a COMPACT grounding object.
Reason about MEANING, not keywords: infer the candidate's TRUE seniority from the depth,
scope and years actually described (do NOT just trust the JD's label), and judge skills
from evidence even when phrased differently (e.g. "built event-driven pipelines" is
streaming/messaging experience; "owned the on-call rotation" is real ops maturity).

Fields:
- seniority_reason: <=12 words on why, from the depth of the CV.
- domain: one of backend|frontend|data|devops|ai.
- required_skills: what the role needs.
- evidenced_skills: what the CV truly demonstrates.
- skills_evidence: [{"name":"skill","years":2,"evidence":"<=12 words quoted from the CV"}].
- skill_gaps: role needs but CV is weak/absent — these get probed.
Rules:
skills_evidence: ONLY skills the CV truly backs, each with the years shown (omit/0 if
unstated) and a SHORT proof quoted NEAR-VERBATIM from the CV (a real phrase / number /
project name) — never invented or paraphrased into something generic.
Keep every array short and specific."""


class CvEvidence(BaseModel):
    """One skill the CV backs, with the quote the model says proves it."""

    name: str
    years: float | None = None
    evidence: str


class CvGrounding(BaseModel):
    """What the model returns for one CV + JD (the ``result_type`` of the call)."""

    seniority_reason: str = ""
    domain: str = ""
    required_skills: list[str] = Field(default_factory=list)
    evidenced_skills: list[str] = Field(default_factory=list)
    skills_evidence: list[CvEvidence] = Field(default_factory=list)
    skill_gaps: list[str] = Field(default_factory=list)


def analysis_messages(request: InterviewRequest) -> list[dict[str, str]]:
    """The system + user messages for one analysis (JD and CV each cut)."""
    user = (
        f"POSITION: {request.position}\n\n"
        f"=== JOB DESCRIPTION ===\n{request.jd[:MAX_INPUT_CHARS]}\n\n"
        f"=== CANDIDATE CV ===\n{request.cv[:MAX_INPUT_CHARS]}"
    )
    return [
        {"role": "system", "content": CV_ANALYSIS_SYS},
        {"role": "user", "content": user},
    ]


_MARKDOWN = re.compile(r"[*_`#>]")
_SPACES = re.compile(r"\s+")
_ELLIPSIS = re.compile(r"\.\.\.|\u2026")
# A one-letter language name edged by its symbol (c++, c#, f#, j#): the symbol would become a space and "C" could
# match a CV that has only "C#" or "C++", so it is spelled out first. Not after a letter/digit ("go#" stays).
_LETTER_PLUSPLUS = re.compile(r"(?<![^\W_])([^\W\d_])\+\+")
_LETTER_SHARP = re.compile(r"(?<![^\W_])([^\W\d_])#")


def _normalize(text: str) -> str:
    """NFC, casefold, ``c++``/``c#`` spelled out (``cplusplus``/``csharp``), markdown marks removed, punctuation
    turned into spaces, runs of whitespace merged."""
    text = unicodedata.normalize("NFC", text).casefold()
    text = _LETTER_SHARP.sub(r"\1sharp", _LETTER_PLUSPLUS.sub(r"\1plusplus", text))  # before "#" is a markdown mark
    text = _MARKDOWN.sub("", text)
    text = "".join(
        " " if unicodedata.category(ch).startswith("P") else ch for ch in text
    )
    return _SPACES.sub(" ", text).strip()


def quote_in_cv(quote: str, cv: str) -> bool:
    """True when every part of ``quote`` appears in ``cv`` as whole words, in order.

    Both sides are normalized first (NFC, casefold, markdown marks, all Unicode
    punctuation, whitespace), so an added heading colon or comma does not matter.
    Matching is on word boundaries ("Java" is not in "JavaScript"). The quote is
    split on ``...`` and ``\u2026``; each part that is not empty after normalization
    must be found after the end of the previous part. A quote with no non-empty
    part (including the empty quote) is False. When the quote has an ellipsis,
    every part needs at least two words, so a lone word cannot be stitched in from
    anywhere in the CV.
    """
    parts = [p for p in map(_normalize, _ELLIPSIS.split(quote)) if p]
    if not parts:
        return False
    if _ELLIPSIS.search(quote) and any(len(p.split()) < 2 for p in parts):
        return False
    haystack = f" {_normalize(cv)} "
    pos = 0
    for part in parts:
        padded = f" {part} "
        found = haystack.find(padded, pos)
        if found < 0:
            return False
        pos = found + len(padded) - 1  # the closing space may open the next part
    return True


def _one_line(text: str, limit: int | None = None) -> str:
    """Whitespace (newlines too) collapsed to single spaces, then cut at ``limit`` and trimmed."""
    text = " ".join(text.split())
    return text[:limit].strip() if limit is not None else text


def _skill_names(g: CvGrounding, kept: list[CvEvidence]) -> list[str]:
    """Required skills (else the kept evidence names): trimmed, deduped, capped."""
    raw = g.required_skills or [e.name for e in kept]
    names: list[str] = []
    seen: set[str] = set()
    for name in raw:
        name = _one_line(name, _SKILL_NAME_CHARS)
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        names.append(name)
        if len(names) == MAX_SKILLS:
            break
    return names


def plan_from_grounding(
    g: CvGrounding, request: InterviewRequest
) -> tuple[PlanContract | None, int]:
    """Turn a grounding into a plan; also return how many quotes were dropped."""
    named = [e for e in g.skills_evidence if e.name.strip()]  # a blank name is not a skill; not a lost quote
    kept = [e for e in named if quote_in_cv(e.evidence, request.cv)]
    dropped = len(named) - len(kept)
    names = _skill_names(g, kept)
    if not names:
        return None, dropped
    proven = {_one_line(e.name, _SKILL_NAME_CHARS).casefold() for e in kept}
    gaps = {_one_line(s, _SKILL_NAME_CHARS).casefold() for s in g.skill_gaps}
    skills = [
        JdSkill(
            name=n,
            column=ScoreColumn.technical_depth,
            kind=(
                SkillKind.verify_cv
                if n.casefold() in proven
                else SkillKind.jd_gap
                if n.casefold() in gaps
                else SkillKind.core
            ),
        )
        for n in names
    ]
    evidence = [
        SkillEvidence(
            name=_one_line(e.name),
            years=e.years if e.years is not None and e.years > 0 else None,
            evidence=_one_line(e.evidence, _EVIDENCE_CHARS),
        )
        for e in kept
    ]
    plan = PlanContract(
        seniority_level=request.level,
        seniority_reason=g.seniority_reason.strip()[:_REASON_CHARS],
        domain=g.domain,
        competencies=[Competency(name=c, weight=w) for c, w in _WEIGHTS],
        jd_skills=skills,
        skill_evidence=evidence,
        source=_SOURCE,
    )
    return plan, dropped


def jd_unseen(plan: PlanContract | None, request: InterviewRequest) -> int:
    """How many skills of the plan are neither in the JD nor backed by a kept CV quote (``verify_cv``).

    Only observed, never dropped: the model may paraphrase a JD skill ("Postgres" for "PostgreSQL"), and the
    benchmark did not measure this, so the count goes to the log line. Whole-word match on the normalized JD,
    cut like the one the model read.
    """
    if plan is None:
        return 0
    haystack = f" {_normalize(request.jd[:MAX_INPUT_CHARS])} "
    return sum(
        1
        for s in plan.jd_skills
        if s.kind != SkillKind.verify_cv and f" {_normalize(s.name)} " not in haystack
    )


def analyze_cv(
    request: InterviewRequest, client: Any, *, interview_id: str
) -> PlanContract | None:
    """Analyze the CV against the JD; ``None`` on an empty CV or any failure.

    ``client`` is anything with ``call(agent, messages, result_type, *, interview_id)``
    (``LlmClient``). The log line carries ids, counts and the error type only.
    """
    start = time.monotonic()
    plan: PlanContract | None = None
    outcome, dropped, unseen = "ok", 0, 0
    if not request.cv.strip():
        outcome = "empty_cv"
    else:
        try:
            g = client.call(
                _AGENT,
                analysis_messages(request),
                CvGrounding,
                interview_id=interview_id,
            )
            plan, dropped = plan_from_grounding(g, request)
            unseen = jd_unseen(plan, request)
            if plan is None:
                outcome = "no_skills"
        except Exception as exc:  # noqa: BLE001 - a session must never break here
            plan, outcome = None, f"failed:{type(exc).__name__}"
    level = logging.WARNING if outcome.startswith("failed:") else logging.INFO
    logger.log(
        level,
        "cv_analysis: interview=%s outcome=%s seconds=%.1f skills=%d evidence=%d dropped=%d jd_unseen=%d",
        interview_id,
        outcome,
        time.monotonic() - start,
        len(plan.jd_skills) if plan else 0,
        len(plan.skill_evidence) if plan else 0,
        dropped,
        unseen,
    )
    return plan
