"""Inspector (Judge) Agent — scores the interview and renders a polished report.

Flow (tool-based, agentic):
  1. Infer ``track`` (tech/nontech) from the assignment.
  2. Compute integrity DETERMINISTICALLY from proctor_events (never LLM-invented).
  3. Build the tools via ``make_inspector_tools(req, integrity)``; the agent pulls
     data (transcript, coding, briefs...) through tools, records each competency
     with ``score_competency()``, and finally calls ``finalize_scorecard()``.
  4. Overwrite identity fields + backfill test counts from last_run_result.
  5. Render charts theo track → build PDF + markdown.

ai-services keeps no database/disk → the PDF goes back base64-encoded in the
EvaluationResponse; the backend stores the file and the record.
"""

import base64
import logging

from agent_framework import Agent
from agent_framework.openai import OpenAIChatCompletionClient

from app.agents.inspector.domain import report as report_builder
from app.agents.inspector.domain.prompts import build_instructions, build_user_prompt
from app.agents.inspector.domain.tools import make_inspector_tools

from app.config import settings
from app.schemas.evaluation import (
    EvaluationRequest,
    EvaluationResponse,
    IntegritySummary,
    ScoreCard,
    Track,
)

logger = logging.getLogger(__name__)


def _derive_track(req: EvaluationRequest) -> str:
    if req.track in ("tech", "nontech"):
        return req.track
    asg = req.assignment or {}
    if asg.get("type") == "coding":
        return "tech"
    if asg.get("type") == "cognitive":
        return "nontech"
    res = req.assignment_result or {}
    if res.get("type") == "coding" or req.last_run_result:
        return "tech"
    return "tech"


def _summarize_integrity(events: list[dict] | None) -> IntegritySummary:
    """Roll proctor_events up into a risk level — purely deterministic."""
    events = events or []
    counts: dict[str, int] = {}
    high = 0
    for ev in events:
        kind = (ev or {}).get("kind", "unknown")
        counts[kind] = counts.get(kind, 0) + 1
        if (ev or {}).get("severity") == "high":
            high += 1
    total = len(events)
    if total == 0:
        risk, note = "clean", "No anomalies detected during the session."
    elif high >= 2 or total >= 6:
        risk, note = "high", "Multiple signals or high-severity events — review the recording."
    elif high >= 1 or total >= 3:
        risk, note = "medium", "Some notable signals observed."
    else:
        risk, note = "low", "Scattered low-severity signals."
    return IntegritySummary(
        total_violations=total,
        high_severity_count=high,
        counts_by_kind=counts,
        risk=risk,
        note=note,
    )


def _build_agent(tools: list, language: str) -> Agent:
    model = settings.inspector_model or settings.planning_model
    client = OpenAIChatCompletionClient(
        model=model,
        api_key=settings.openai_api_key or None,
        base_url=settings.openai_base_url or None,
    )
    return Agent(
        client, build_instructions(language), name="InspectorAgent", tools=tools
    )


def _backfill(sc: ScoreCard, req: EvaluationRequest, track: str) -> ScoreCard:
    """Overwrite identity + fill test counts from last_run_result (more reliable than the LLM)."""
    sc.candidate_name = req.candidate_name or sc.candidate_name
    sc.position = req.position or sc.position
    sc.track = Track.tech if track == "tech" else Track.nontech
    run = req.last_run_result or {}
    if sc.coding_eval and run.get("tests_total") is not None:
        sc.coding_eval.tests_passed = run.get("tests_passed")
        sc.coding_eval.tests_total = run.get("tests_total")
    return sc


async def run_inspector_agent(req: EvaluationRequest) -> EvaluationResponse:
    """Score + render the report. Raises if the agent never calls finalize_scorecard()."""
    track = _derive_track(req)
    integrity = _summarize_integrity(req.proctor_events)

    # One retry with a firmer instruction: small local models sometimes answer in
    # plain text instead of emitting a tool call, which ends the run with no
    # ScoreCard. Fresh tools per attempt (they hold the accumulated state).
    sc: ScoreCard | None = None
    scored = 0
    for attempt in (1, 2):
        tools, result = make_inspector_tools(req, integrity)
        agent = _build_agent(tools, req.language)
        prompt = build_user_prompt(req, track)
        if attempt == 2:
            prompt += (
                "\nIMPORTANT: complete the workflow ONLY by calling tools — do NOT"
                " write a plain-text answer. Start by calling get_evaluation_brief()."
            )
        await agent.run(
            prompt,
            options={
                "temperature": settings.inspector_temperature,
                "max_tokens": settings.inspector_max_tokens,
            },
        )
        sc = result.get("scorecard")
        scored = result.get("scored", 0)
        if sc is not None:
            break
        logger.warning(
            "inspector attempt %d ended without finalize_scorecard() "
            "(%d competencies scored)",
            attempt,
            scored,
        )

    if sc is None:
        raise ValueError(
            f"Inspector Agent did not call finalize_scorecard() after 2 attempts "
            f"({scored} competencies scored). The model likely answered in plain "
            f"text instead of calling tools."
        )

    sc = _backfill(sc, req, track)

    # Agent should have called generate_report(); fallback if it skipped the step.
    pdf_bytes: bytes = result.get("pdf_bytes") or report_builder.build_pdf(
        sc, integrity, req.language
    )
    markdown: str = result.get("markdown") or report_builder.build_markdown(
        sc, integrity, req.language
    )

    report_dict = sc.model_dump(mode="json")
    report_dict["integrity"] = integrity.model_dump(mode="json")
    report_dict["is_mock"] = False

    logger.info(
        "inspector: scored %s (%s) overall=%.1f rec=%s — PDF %d bytes",
        sc.candidate_name,
        track,
        sc.overall_score,
        sc.recommendation.value,
        len(pdf_bytes),
    )

    return EvaluationResponse(
        interview_id=req.interview_id,
        report=report_dict,
        report_markdown=markdown,
        pdf_base64=base64.b64encode(pdf_bytes).decode("ascii"),
        source="inspector-agent",
    )
