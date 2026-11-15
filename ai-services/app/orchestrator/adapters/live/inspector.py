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

from agent_framework.exceptions import ChatClientException
from pydantic import ValidationError

from app.agents.inspector.agent import run_inspector_agent
from app.agents.inspector.domain.metered_client import (
    build_metered_chat_client,
    metered_chat_options,
)
from app.agents.inspector.domain.report import build_markdown
from app.agents.inspector.domain.rules import overall_from, recommendation_for
from app.contracts import (
    CodeRunSummary,
    CompetencyScore,
    EvaluationContract,
    InspectorInput,
    ScoreCard,
    ScoreColumn,
    SkillFinding,
    Track,
)
from app.infra.llm import get_agent_runner
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.errors import LlmBudgetExceeded, LlmTransportError
from app.llm.settings import LlmSettings, load_settings
from app.orchestrator.adapters.mock.inspector import MockInspector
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


def _code_runs(inp: InspectorInput) -> CodeRunSummary | None:
    """Sum of the last run of each problem; None if no run or inconsistent."""
    runs = [r.last_run for r in inp.problem_results if r.last_run is not None]
    if not runs:
        return None
    try:
        return CodeRunSummary(
            passed=sum(r.passed for r in runs),
            total=sum(r.total for r in runs),
            source="raw_run",
        )
    except ValidationError:
        logger.warning(
            "inspector %s: inconsistent run counts, code_runs dropped",
            inp.interview_id,
        )
        return None


def _scorecard(inp: InspectorInput, report: dict) -> ScoreCard:
    competencies = _five_columns(inp, report)
    overall = overall_from(competencies)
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
        coding_eval=None,  # test counts come from real runs, never the LLM
        code_runs=_code_runs(inp),
        skill_findings=_skill_findings(inp),
        next_steps=report.get("next_steps") or None,
    )


def _sanitized(exc: ChatClientException) -> Exception:
    """Error safe to surface: never carries the provider's response body."""
    cause = exc.__cause__
    if isinstance(cause, LlmBudgetExceeded):
        return cause
    name = type(cause).__name__ if cause is not None else type(exc).__name__
    return LlmTransportError(f"inspector LLM call failed: {name}")


class LiveInspector:
    """``InspectorPort`` backed by the real Inspector agent.

    On the real path every LLM call goes through the session ``Budget`` and
    ``CallLogger`` (metered client). In mock mode it delegates to
    ``MockInspector`` and needs neither.
    """

    def __init__(
        self,
        *,
        budget: Budget | None = None,
        logger: CallLogger | None = None,
        settings: LlmSettings | None = None,
        language: str = "vi",
    ) -> None:
        self._budget = budget
        self._logger = logger
        self._settings = settings
        self._language = language

    def evaluate(self, inp: InspectorInput) -> EvaluationContract:
        """Score one finished interview. Agent errors propagate to the caller.

        Runs from a worker thread without an event loop, so ``asyncio.run``
        is safe here; do not call this from inside a running loop.
        """
        if get_agent_runner("inspector") is not None:
            return MockInspector().evaluate(inp)
        if self._budget is None or self._logger is None:
            raise ValueError(
                "LiveInspector needs the session Budget and CallLogger"
            )
        settings = self._settings or load_settings()
        client = build_metered_chat_client(
            settings, self._budget, self._logger, inp.interview_id
        )
        try:
            response = asyncio.run(
                run_inspector_agent(
                    _request(inp, self._language),
                    render=False,
                    chat_client=client,
                    chat_options=metered_chat_options(settings),
                )
            )
        except ChatClientException as exc:
            err = _sanitized(exc)
            if err is exc.__cause__:
                raise err
            raise err from None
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
