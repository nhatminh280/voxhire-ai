"""Session grading for ``LiveInspector.evaluate_session``: prompt, LLM output shape, and the contract.

Pure functions only: no LLM, no I/O. Numbers come from code: OA scores from the quiz and the judge (B3); for the other
session types the LLM scores the five columns and every quote must match a candidate turn (B4). Integrity never goes in
(rule #12): the prompt is built from ``inspector_content`` only.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.inspector.domain.injection import Hit, scan_code, scan_turn
from app.agents.inspector.domain.report import build_markdown
from app.agents.inspector.domain.rules import overall_from, recommendation_for, verified_quote
from app.contracts import (
    CompetencyScore,
    EvaluationContract,
    ScoreCard,
    ScoreColumn,
    SessionEvidence,
    Track,
)
from app.orchestrator.evidence_pack import inspector_content

PROMPT_VERSION = "inspector-session-v1"
_EQUAL_WEIGHT = 0.2  # five columns; used only when the session has no weights (OA)
_NOT_ASSESSED = {"vi": "không được đánh giá trong buổi này", "en": "not assessed in this session"}
_LANG_NAME = {"vi": "Vietnamese (tiếng Việt)", "en": "English"}
_LABELS = {
    "quiz": {"vi": "Trắc nghiệm {c}/{t} câu đúng", "en": "Quiz: {c}/{t} correct"},
    "judge": {"vi": "Điểm judge trung bình {s:.0f}/100 ({n} bài)", "en": "Judge average {s:.0f}/100 ({n} problem(s))"},
}

_SCREEN_RULES = """You grade one finished interview session for an HR team. Reply with one JSON object only:
{"headline": str, "summary": str, "code_review": "", "columns": [{"name": str, "score": number, "assessed": bool,
"rationale": str, "evidence": str or null}]}
- The columns are exactly these five names: %s. One entry per name at most.
- score is 0 to 5. assessed is true only when the candidate gave evidence for that column; otherwise assessed is false and score is 0.
- evidence is a quote copied word for word from one candidate turn, or null. Never invent a quote.
- Do not state an overall score or a hire / no-hire verdict.
- Write all narrative text in %s."""

_OA_RULES = """You write the comments on one online assessment (quiz and code) for an HR team. The system computes every
score; you write no scores. Reply with one JSON object only:
{"headline": str, "summary": str, "code_review": str, "columns": []}
- summary: what the quiz and the code results show, in 2 to 4 sentences.
- code_review: how the code is written (structure, naming, clarity). For a problem with code_status ac true, comment on
  its quality. For ac false, say what is missing. For ac null (no judge result), say nothing about that problem.
- Do not state an overall score or a hire / no-hire verdict.
- Write all narrative text in %s."""


class SheetColumn(BaseModel):
    """One column as the LLM scored it (not OA)."""

    name: ScoreColumn
    score: float = Field(0, ge=0, le=5)
    assessed: bool = False
    rationale: str = ""
    evidence: str | None = None


class SessionSheet(BaseModel):
    """The LLM's answer. ``columns`` is empty for OA: the system scores those."""

    headline: str = ""
    summary: str = ""
    code_review: str = ""
    columns: list[SheetColumn] = Field(default_factory=list)


def _lang(language: str | None) -> Literal["vi", "en"]:
    return "vi" if str(language or "").lower().startswith("vi") else "en"


def _ac(item) -> bool | None:
    """True: every judge group passed. False: some did not. None: no judge result (not AC, not failed)."""
    judge = item.judge
    if judge is None or judge.status != "ok" or not judge.groups:
        return None
    return all(g.passed == g.total for g in judge.groups.values())


def _system(evidence: SessionEvidence) -> str:
    name = _LANG_NAME[_lang(evidence.language)]
    if evidence.session_type == "oa":
        return _OA_RULES % name
    columns = ", ".join(c.value for c in ScoreColumn)
    return _SCREEN_RULES % (columns, name)


def build_messages(evidence: SessionEvidence) -> list[dict[str, str]]:
    """System prompt plus the content JSON. ``integrity`` is never read (rule #12)."""
    content = inspector_content(evidence)
    if evidence.session_type == "oa":
        content["code_status"] = [{"problem_id": c.problem_id, "ac": _ac(c)} for c in evidence.coding]
    return [
        {"role": "system", "content": _system(evidence)},
        {"role": "user", "content": json.dumps(content, ensure_ascii=False)},
    ]


def _oa_columns(evidence: SessionEvidence, lang: str) -> dict[str, CompetencyScore]:
    cols = {
        c.value: CompetencyScore(name=c.value, score=0, assessed=False, rationale=_NOT_ASSESSED[lang])
        for c in ScoreColumn
    }
    if evidence.quiz is not None and evidence.quiz.total > 0:
        quiz = evidence.quiz
        cols[ScoreColumn.technical_depth.value] = CompetencyScore(
            name=ScoreColumn.technical_depth.value,
            score=round(quiz.correct / quiz.total * 5, 2),
            rationale=_LABELS["quiz"][lang].format(c=quiz.correct, t=quiz.total),
        )
    judged = [c.judge.score for c in evidence.coding if c.judge is not None and c.judge.status == "ok" and c.judge.score is not None]
    if judged:
        average = sum(judged) / len(judged)
        cols[ScoreColumn.problem_solving.value] = CompetencyScore(
            name=ScoreColumn.problem_solving.value,
            score=round(average / 20, 2),
            rationale=_LABELS["judge"][lang].format(s=average, n=len(judged)),
        )
    return cols


def _sheet_columns(evidence: SessionEvidence, sheet: SessionSheet, lang: str) -> dict[str, CompetencyScore]:
    last = {col.name.value: col for col in sheet.columns}  # a duplicate name: the last one wins
    candidate_turns = [t.text for t in evidence.transcript if t.speaker == "candidate"]
    cols: dict[str, CompetencyScore] = {}
    for name in ScoreColumn:
        col = last.get(name.value)
        if col is None or not col.assessed:
            cols[name.value] = CompetencyScore(name=name.value, score=0, assessed=False, rationale=_NOT_ASSESSED[lang])
            continue
        quote = verified_quote(col.evidence, candidate_turns) if col.evidence else None
        cols[name.value] = CompetencyScore(
            name=name.value, score=col.score, rationale=col.rationale, evidence=quote,
        )
    return cols


def _weights(evidence: SessionEvidence) -> dict[str, float]:
    if evidence.weights:
        return {c.value: evidence.weights.get(c.value, 0.0) for c in ScoreColumn}
    return {c.value: _EQUAL_WEIGHT for c in ScoreColumn}


def _red_flags(evidence: SessionEvidence, lang: str) -> list[str]:
    flags = [
        Hit("turn", t.turn, s).red_flag(lang)
        for t in evidence.transcript
        if t.speaker == "candidate"
        for s in scan_turn(t.text)
    ]
    flags += [
        Hit("code", i, line).red_flag(lang)
        for i, item in enumerate(evidence.coding)
        for line in scan_code(item.final_code or "")
    ]
    return flags


def build_contract(
    evidence: SessionEvidence,
    sheet: SessionSheet,
    *,
    model: str,
    prompt_version: str = PROMPT_VERSION,
) -> EvaluationContract:
    """The verdict: five fixed columns, overall and recommendation from code, both report languages."""
    lang = _lang(evidence.language)
    if evidence.session_type == "oa":
        cols = _oa_columns(evidence, lang)
        summary = sheet.code_review or sheet.summary
    else:
        cols = _sheet_columns(evidence, sheet, lang)
        summary = sheet.summary
    weights = _weights(evidence)
    competencies = [cols[c.value].model_copy(update={"weight": weights[c.value]}) for c in ScoreColumn]
    overall = overall_from(competencies)
    card = ScoreCard(
        position=evidence.job.position,
        track=Track.tech,
        overall_score=overall,
        recommendation=recommendation_for(overall),
        headline=sheet.headline,
        summary=summary,
        competencies=competencies,
        red_flags=_red_flags(evidence, evidence.language),
    )
    markdown = {code: build_markdown(card, None, code) for code in ("vi", "en")}
    return EvaluationContract(
        interview_id=evidence.session_id,
        scorecard=card,
        model=model,
        prompt_version=prompt_version,
        report_markdown=markdown,
    )
