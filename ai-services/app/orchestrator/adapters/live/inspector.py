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
from collections.abc import Callable
from typing import Any

from agent_framework.exceptions import ChatClientException
from agent_framework.openai import OpenAIChatCompletionClient
from pydantic import ValidationError

from app.agents.inspector.agent import run_inspector_agent
from app.agents.inspector.domain.session_eval import (
    SessionSheet,
    build_contract,
    build_messages,
)
from app.agents.inspector.domain.metered_client import (
    build_metered_chat_client,
    metered_chat_options,
)
from app.agents.inspector.domain.injection import (
    Hit,
    answer_texts,
    mostly_silent,
    scan_code,
    scan_turn,
    silent_note,
)
from app.agents.inspector.domain.report import build_markdown
from app.agents.inspector.domain.rules import (
    overall_from,
    recommendation_for,
    verify_quote,
)
from app.contracts import (
    CodeRunSummary,
    CompetencyScore,
    EvaluationContract,
    InspectorInput,
    ScoreCard,
    ScoreColumn,
    SessionEvidence,
    SkillFinding,
    Track,
)
from app.infra.llm import get_agent_runner
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.errors import LlmBudgetExceeded, LlmConfigError, LlmTransportError
from app.llm.settings import LlmSettings, load_settings
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.ports import ProviderUnavailable, RateLimited
from app.schemas.evaluation import EvaluationRequest, EvaluationResponse

logger = logging.getLogger(__name__)

_REFUSED_STATUS = frozenset({401, 402})  # bad key / no credit: every call is refused. Not 403: on OpenRouter it is one input flagged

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
    out: dict = {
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
    if len(asg.problems) == 1:
        # get_coding_context lists statements only for 2+ problems; with one
        # it reads the single ``coding`` entry.
        only = asg.problems[0]
        out["coding"] = {"title": only.title, "statement": only.statement}
    return out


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
        score_columns=[c.name for c in inp.plan.competencies],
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


def _mock_evaluation(inp: InspectorInput) -> EvaluationContract:
    """MockInspector's verdict in the real path's shape: five fixed columns.

    Columns outside the plan become unassessed; overall and recommendation
    come from the same fixed rules as the real path. Only the five-column
    shape matches the real path: mock mode keeps MockInspector's
    ``coding_eval`` test counts, has no ``code_runs`` and no
    ``report_markdown``.
    """
    contract = MockInspector().evaluate(inp)
    card = contract.scorecard
    report = {"competencies": [c.model_dump() for c in card.competencies]}
    competencies = _five_columns(inp, report)
    overall = overall_from(competencies)
    card = card.model_copy(
        update={
            "competencies": competencies,
            "overall_score": overall,
            "recommendation": recommendation_for(overall),
        }
    )
    return contract.model_copy(update={"scorecard": card})


async def _run_and_close(
    inp: InspectorInput,
    language: str,
    client: OpenAIChatCompletionClient,
    settings: LlmSettings,
) -> EvaluationResponse:
    """Build the request and run the agent; always close the client's pool.

    The request is built inside the ``try`` so that every exit path closes
    the client, in the same event loop that opened its connections.
    """
    try:
        return await run_inspector_agent(
            _request(inp, language),
            render=False,
            chat_client=client,
            chat_options=metered_chat_options(settings),
        )
    finally:
        await _close_client(client)


async def _close_client(client: object) -> None:
    """Close the AsyncOpenAI handle; a close failure never hides the result."""
    close = getattr(getattr(client, "client", None), "close", None)
    if close is None:
        return
    try:
        await close()
    except Exception:
        logger.warning("inspector: closing the chat client failed", exc_info=True)


def _first_mention(inp: InspectorInput, skill: str) -> str | None:
    """First candidate turn that names the skill as a whole word, cut to 160."""
    for turn in inp.transcript.turns:
        if turn.role == "candidate" and verify_quote(skill, [turn.content]):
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


def _injection_hits(inp: InspectorInput) -> list[Hit]:
    """Suspect grader-injection sentences in candidate turns and submitted
    code. Nothing is removed: the model reads the full input (user decision
    17/11), HR gets one red flag per hit."""
    hits = [
        Hit("turn", i, s)
        for i, turn in enumerate(inp.transcript.turns)
        if turn.role == "candidate"
        for s in scan_turn(turn.content)
    ]
    hits += [
        Hit("code", res.index, line)
        for res in inp.problem_results
        for line in scan_code(res.code)
    ]
    return hits


def _with_code_notes(
    sc: ScoreCard, inp: InspectorInput, hits: list[Hit], language: str
) -> ScoreCard:
    """Red flags for suspect sentences and the silent-session next step,
    added by code; scores and recommendation are left as they are."""
    silent = mostly_silent(answer_texts(inp.transcript.turns, language), language)
    if not hits and silent is None:
        return sc
    steps = sc.next_steps
    if silent is not None:
        note = silent_note(silent, language)
        steps = f"{note}\n\n{steps}" if steps else note
    return sc.model_copy(
        update={
            "red_flags": [*sc.red_flags, *(h.red_flag(language) for h in hits)],
            "next_steps": steps,
        }
    )


_MAX_CAUSE_DEPTH = 10


def _budget_cause(exc: BaseException) -> LlmBudgetExceeded | None:
    """The first LlmBudgetExceeded down the ``__cause__`` chain (bounded)."""
    seen: set[int] = set()
    cause = exc.__cause__
    for _ in range(_MAX_CAUSE_DEPTH):
        if cause is None or id(cause) in seen:
            return None
        if isinstance(cause, LlmBudgetExceeded):
            return cause
        seen.add(id(cause))
        cause = cause.__cause__
    return None


def _sanitized(exc: ChatClientException) -> Exception:
    """Error safe to surface: never carries the provider's response body."""
    budget_cause = _budget_cause(exc)
    if budget_cause is not None:
        return budget_cause
    cause = exc.__cause__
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
        call_logger: CallLogger | None = None,
        settings: LlmSettings | None = None,
        language: str = "vi",
        llm: LlmClient | None = None,
    ) -> None:
        self._budget = budget
        self._logger = call_logger
        self._settings = settings
        self._language = language
        self._llm = llm  # injected by tests; the real path builds an LlmClient per call

    def evaluate(self, inp: InspectorInput) -> EvaluationContract:
        """Score one finished interview. Agent errors propagate to the caller.

        The language is the session's (``inp.language``); an input built
        without one uses this inspector's ``language``.

        Runs from a worker thread without an event loop, so ``asyncio.run``
        is safe here; do not call this from inside a running loop.
        """
        if get_agent_runner("inspector") is not None:
            return _mock_evaluation(inp)
        if self._budget is None or self._logger is None:
            raise ValueError(
                "LiveInspector needs the session Budget and CallLogger"
            )
        settings = self._settings or load_settings()
        client = build_metered_chat_client(
            settings, self._budget, self._logger, inp.interview_id
        )
        language = inp.language if "language" in inp.model_fields_set else self._language
        hits = _injection_hits(inp)
        if hits:
            logger.info(
                "inspector %s: %d suspect injection line(s) flagged",
                inp.interview_id,
                len(hits),
            )
        try:
            response = asyncio.run(
                _run_and_close(inp, language, client, settings)
            )
        except ChatClientException as exc:
            err = _sanitized(exc)
            if err is exc.__cause__:
                raise err
            raise err from None
        sc = _with_code_notes(
            _scorecard(inp, response.report), inp, hits, language
        )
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

    def evaluate_session(self, evidence: SessionEvidence) -> EvaluationContract:
        """v2 (``InspectorPort.evaluate_session``): grade one session from its content only.

        One JSON call through ``LlmClient``, so the session Budget and CallLogger apply (B7). OA numbers come from the
        quiz and the judge; the LLM writes only the comment there. A provider 429 becomes ``RateLimited``. A 401 or 402
        (a bad key, no credit) or a missing-key ``LlmConfigError`` becomes ``ProviderUnavailable`` (the queue waits); 403
        is not in that set (on OpenRouter it is one flagged input). Any other failure propagates as an ordinary error,
        including a spent budget. Runs in a worker thread, not in an event loop.
        """
        if get_agent_runner("inspector") is not None:  # LLM_PROVIDER=mock: the fixed mock grade, no model call
            return MockInspector().evaluate_session(evidence)
        try:
            client = self._session_llm()  # settings load and the model lookup can raise LlmConfigError too
            model = client.settings.for_agent("inspector").model
            sheet, _ = client.call_with_record(
                "inspector",
                build_messages(evidence),
                SessionSheet,
                interview_id=evidence.session_id,
            )
        except LlmTransportError as exc:
            if exc.status_code == 429:
                raise RateLimited() from exc
            if exc.status_code in _REFUSED_STATUS:
                logger.warning("inspector %s: provider refuses every call status=%s", evidence.session_id, exc.status_code)
                raise ProviderUnavailable() from exc
            raise
        except LlmConfigError as exc:  # e.g. the API key is missing: the same for every session
            logger.warning("inspector %s: provider refuses every call status=config", evidence.session_id)
            raise ProviderUnavailable() from exc
        contract = build_contract(evidence, sheet, model=model)
        sc = contract.scorecard
        logger.info(
            "inspector %s: graded session_type=%s assessed=%d/5 overall=%.2f red_flags=%d",
            evidence.session_id,
            evidence.session_type,
            sum(1 for c in sc.competencies if c.assessed),
            sc.overall_score,
            len(sc.red_flags),
        )
        return contract

    def _session_llm(self) -> LlmClient:
        if self._llm is not None:
            return self._llm
        if self._budget is None or self._logger is None:
            raise ValueError("LiveInspector needs the session Budget and CallLogger")
        return LlmClient(self._settings or load_settings(), self._budget, self._logger)


def inspector_for_grading(factory: Callable[[], Any]) -> Callable[[], Any]:
    """The grading loop's way to get an Inspector: ``factory().inspector`` (``factory`` is the ports factory).

    Building the ports loads the LLM settings, so a missing or broken config raises ``LlmConfigError`` there, before
    ``evaluate_session`` runs. That is the same for every session: it becomes ``ProviderUnavailable`` (the queue waits,
    no attempt is counted), as it does inside ``evaluate_session``. Other errors pass through. The grading loop itself
    stays free of ``app.llm``; ``factory`` behaves as before for every other caller.
    """

    def make() -> Any:
        try:
            return factory().inspector
        except LlmConfigError as exc:
            logger.warning("inspector: building the ports failed: config error (provider_unavailable)")
            raise ProviderUnavailable() from exc

    return make
