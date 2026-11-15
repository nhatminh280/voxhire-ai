"""LiveInspector: the real Inspector agent behind ``InspectorPort``.

The orchestrator hands over content only (plan, assignment, transcript, quiz and
code results). This adapter maps it to an ``EvaluationRequest``, runs the agent,
then rebuilds the verdict with fixed rules: five fixed score columns, overall
and recommendation from ``domain.rules`` (never the LLM's), and a markdown
report in both languages rendered without any proctoring section.
"""

from __future__ import annotations

import asyncio
import logging

from app.agents.inspector.agent import run_inspector_agent
from app.agents.inspector.domain.report import build_markdown
from app.agents.inspector.domain.rules import overall_from, recommendation_for
from app.contracts import (
    CodingEval,
    CompetencyScore,
    EvaluationContract,
    InspectorInput,
    ScoreCard,
    ScoreColumn,
    SkillFinding,
    Track,
)
from app.schemas.evaluation import EvaluationRequest

logger = logging.getLogger(__name__)

NOT_ASSESSED = "không được đánh giá trong buổi này"
_LANGUAGES = ("vi", "en")


def _evaluation_brief(inp: InspectorInput) -> str:
    """Plan columns (weights as 0..1) and JD skills as plain text lines."""
    plan = inp.plan
    lines = ["Cột điểm và trọng số:"]
    lines += [f"- {c.name.value}: {c.weight / 100:.2f}" for c in plan.competencies]
    lines.append("Kỹ năng trong JD (kỹ năng, cột điểm, loại):")
    lines += [
        f"- {s.name} ({s.column.value}, {s.kind.value})" for s in plan.jd_skills
    ]
    if plan.evaluation_narrative:
        lines.append(plan.evaluation_narrative)
    return "\n".join(lines)


def _interview_brief(inp: InspectorInput) -> str:
    plan = inp.plan
    lines = [f"Cấp độ: {plan.seniority_level.value}"]
    if plan.domain:
        lines.append(f"Lĩnh vực: {plan.domain}")
    if plan.seniority_reason:
        lines.append(plan.seniority_reason)
    if plan.interview_narrative:
        lines.append(plan.interview_narrative)
    quiz = inp.quiz_result
    if quiz is not None:
        line = f"Trắc nghiệm: {quiz.correct}/{quiz.total} câu đúng"
        if quiz.wrong_skills:
            line += f"; sai ở: {', '.join(quiz.wrong_skills)}"
        lines.append(line)
    return "\n".join(lines)


def _assignment(inp: InspectorInput) -> dict:
    asg = inp.assignment
    return {
        "type": "coding",
        "summary": asg.summary,
        "problems": [
            {
                "title": p.title,
                "difficulty": p.difficulty.value,
                "mode": "project" if p.starter_files else "dsa",
                "statement": p.statement,
            }
            for p in asg.problems
        ],
    }


def _run_dict(run) -> dict:
    return {"tests_passed": run.passed, "tests_total": run.total}


def _assignment_result(inp: InspectorInput) -> tuple[dict | None, dict | None]:
    """(assignment_result, last_run_result) from the per-problem results."""
    results = sorted(inp.problem_results, key=lambda r: r.index)
    if not results:
        return None, None
    by_index = {r.index: r for r in results}
    problems: list[dict | None] = []
    for i in range(len(inp.assignment.problems)):
        res = by_index.get(i)
        if res is None:
            problems.append(None)
            continue
        entry: dict = {"code": res.code, "auto_submitted": res.auto_submitted}
        if res.last_run is not None:
            entry["last_run_result"] = _run_dict(res.last_run)
        problems.append(entry)
    runs = [r.last_run for r in results if r.last_run is not None]
    last_run = _run_dict(runs[-1]) if runs else None
    result = {"type": "coding", "code": results[-1].code, "problems": problems}
    return result, last_run


def _request(inp: InspectorInput, language: str) -> EvaluationRequest:
    assignment_result, last_run = _assignment_result(inp)
    return EvaluationRequest(
        interview_id=inp.interview_id,
        candidate_name=inp.candidate_name,
        position=inp.position,
        language=language,
        track="tech",
        evaluation_brief=_evaluation_brief(inp),
        interview_brief=_interview_brief(inp),
        phases=None,
        transcript=[
            {"role": t.role, "content": t.content} for t in inp.transcript.turns
        ],
        assignment=_assignment(inp),
        assignment_result=assignment_result,
        last_run_result=last_run,
        proctor_events=[],
        score_columns=list(ScoreColumn),
    )


def _five_columns(
    inp: InspectorInput, report: dict
) -> list[CompetencyScore]:
    """One entry per fixed column; the last score wins.

    Weights come from the plan (weight / 100), never from the LLM. A column
    missing from the report or absent from the plan is left unassessed.
    """
    plan_weights = {c.name.value: c.weight / 100 for c in inp.plan.competencies}
    scored: dict[str, dict] = {}
    for item in report.get("competencies") or []:
        scored[item.get("name")] = item  # later duplicates overwrite earlier
    columns: list[CompetencyScore] = []
    for col in ScoreColumn:
        item = scored.get(col.value)
        if item is None or col.value not in plan_weights:
            columns.append(
                CompetencyScore(
                    name=col.value, score=0, assessed=False, rationale=NOT_ASSESSED
                )
            )
            continue
        columns.append(
            CompetencyScore(
                name=col.value,
                score=item["score"],
                weight=plan_weights[col.value],
                rationale=item.get("rationale") or "",
                evidence=item.get("evidence") or None,
            )
        )
    return columns


def _first_mention(inp: InspectorInput, skill: str) -> str | None:
    """First candidate turn that names the skill, cut to 160 characters."""
    for turn in inp.transcript.turns:
        if turn.role == "candidate" and skill.lower() in turn.content.lower():
            return turn.content[:160]
    return None


def _skill_findings(inp: InspectorInput) -> list[SkillFinding]:
    return [
        SkillFinding(
            skill=s.name, column=s.column, evidence=_first_mention(inp, s.name)
        )
        for s in inp.plan.jd_skills
    ]


def _scorecard(inp: InspectorInput, report: dict) -> ScoreCard:
    competencies = _five_columns(inp, report)
    overall = overall_from(competencies)
    coding = report.get("coding_eval")
    return ScoreCard(
        candidate_name=inp.candidate_name,
        position=inp.position,
        track=Track.tech,
        overall_score=overall,
        recommendation=recommendation_for(overall),
        headline=report.get("headline") or "",
        summary=report.get("summary") or "",
        competencies=competencies,
        strengths=list(report.get("strengths") or []),
        concerns=list(report.get("concerns") or []),
        red_flags=list(report.get("red_flags") or []),
        coding_eval=CodingEval(**coding) if coding else None,
        skill_findings=_skill_findings(inp),
        next_steps=report.get("next_steps") or None,
    )


class LiveInspector:
    """``InspectorPort`` backed by the real Inspector agent."""

    def __init__(self, language: str = "vi") -> None:
        self._language = language

    def evaluate(self, inp: InspectorInput) -> EvaluationContract:
        """Score one finished interview. Agent errors propagate to the caller.

        Runs from a worker thread without an event loop, so ``asyncio.run``
        is safe here; do not call this from inside a running loop.
        """
        response = asyncio.run(run_inspector_agent(_request(inp, self._language)))
        sc = _scorecard(inp, response.report)
        # The agent's own PDF/markdown carry a placeholder integrity section,
        # so only the markdown rebuilt here (integrity=None) is returned.
        markdown = {lang: build_markdown(sc, None, lang) for lang in _LANGUAGES}
        logger.info(
            "inspector %s: overall=%.2f rec=%s assessed=%d/5",
            inp.interview_id,
            sc.overall_score,
            sc.recommendation.value,
            sum(1 for c in sc.competencies if c.assessed),
        )
        return EvaluationContract(
            interview_id=inp.interview_id,
            scorecard=sc,
            report_markdown=markdown,
        )
