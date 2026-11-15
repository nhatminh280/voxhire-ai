"""Inspector (Judge) Agent — scores the interview and renders a polished report.

Flow (tool-based, agentic):
  1. Infer ``track`` (tech/nontech) from the assignment.
  2. Compute question coverage from ``plan.phases`` + the transcript's P10/P12
     tags. Proctor data is NOT read here: the model never sees it, and the
     HTTP router attaches the integrity section after the run.
  3. Build the tools via ``make_inspector_tools(req, None, coverage)``; the
     agent pulls data (transcript, coding, briefs...) through tools, records each
     competency with ``score_competency()``, and finally calls ``finalize_scorecard()``.
  4. Overwrite identity fields + backfill test counts from last_run_result.
  5. ``render=True``: build PDF + markdown ONCE, after the loop (coverage
     section when the plan carried phases; the caller's ``integrity`` or a
     neutral ``IntegritySummary()``). ``render=False`` returns no files.

ai-services keeps no database/disk → the PDF goes back base64-encoded in the
EvaluationResponse; the backend stores the file and the record.
"""

import base64
import logging

from agent_framework import Agent

from app.agents.inspector.domain import report as report_builder
from app.agents.inspector.domain.prompts import build_instructions, build_user_prompt
from app.agents.inspector.domain.tools import make_inspector_tools
from app.agents.interview.domain.question_engine import PACED_KINDS
from app.infra.llm import get_chat_client, get_chat_options
from app.schemas.evaluation import (
    CoverageSummary,
    EvaluationRequest,
    EvaluationResponse,
    IntegritySummary,
    ScoreCard,
    SkippedQuestion,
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


def _planned_questions(phases: list[dict]) -> dict[str, str]:
    """id → text for the questions the engine can pace (``PACED_KINDS``
    phases — intro/wrapup stay LLM-led, coding is the assignment). Ids are
    unique per plan (assigned positionally by the planning repair step)."""
    texts: dict[str, str] = {}
    for phase in phases:
        if (phase or {}).get("kind") not in PACED_KINDS:
            continue
        questions = (phase or {}).get("questions") or []
        if not isinstance(questions, list):  # junk phase: degrade, not crash
            continue
        for q in questions:
            if isinstance(q, dict) and q.get("id"):
                texts[q["id"]] = str(q.get("text") or "")
    return texts


def _collect_tagged(
    turns: list[dict], texts: dict[str, str]
) -> tuple[set[str], list[SkippedQuestion]]:
    """Split the tagged transcript turns into asked ids + skip records.

    Skips split by the P12 ``by`` tag: ``"hr"`` → HR observer, anything else
    → engine silence (pre-P12 skips could only be silence). Untagged turns
    (legacy / engine flag off) count towards neither."""
    asked: set[str] = set()
    skipped: list[SkippedQuestion] = []
    for turn in turns:
        turn = turn or {}
        qid = turn.get("question_id")
        if not qid:
            continue
        if turn.get("kind") == "ask":
            asked.add(qid)
        elif turn.get("kind") == "skip":
            skipped.append(
                SkippedQuestion(
                    question_id=qid,
                    text=texts.get(qid, ""),
                    by=turn.get("by") or "engine",
                )
            )
    return asked, skipped


def _summarize_coverage(req: EvaluationRequest) -> CoverageSummary | None:
    """Roll plan.phases + the transcript tags up into question coverage.

    Deterministic (never LLM-invented), mirroring ``_summarize_integrity``.
    ``None`` when the request carries no phases: v1 plans and old payloads
    get no coverage anywhere (the report omits the section).
    """
    phases = req.phases or []
    if not phases:
        return None
    texts = _planned_questions(phases)
    asked, skipped = _collect_tagged(req.transcript or [], texts)
    # A skip always follows an ask for the SAME question (the engine speaks,
    # then skips), so asked ∩ skipped ids is the common case — the untagged
    # count must subtract the UNION, not asked + skips (double-subtraction
    # would silently hide questions the session never reached).
    skip_ids = {s.question_id for s in skipped}
    return CoverageSummary(
        planned=len(texts),
        asked=len(asked),
        skipped_silence=sum(1 for s in skipped if s.by != "hr"),
        skipped_hr=sum(1 for s in skipped if s.by == "hr"),
        skipped_questions=skipped,
        unaccounted=sum(1 for qid in texts if qid not in asked and qid not in skip_ids),
    )


def _reasoning_only(content: object) -> bool:
    """True when a text content exists ONLY because reasoning existed.

    The glm chat path surfaces ``reasoning_content`` by copying it into text
    (``providers/glm_api.py`` response_parser) and pins the raw provider
    message on that text content — so this check needs no provider hard-coding:
    the raw message's ``content`` is empty while ``reasoning_content`` is not.
    """
    rm = getattr(content, "raw_representation", None)
    if rm is None:
        return False
    return not str(getattr(rm, "content", "") or "").strip() and bool(
        str(getattr(rm, "reasoning_content", "") or "").strip()
    )


def _final_turn_signature(resp: object) -> str | None:
    """Classify a failed attempt's final model turn — the distinct glm
    thinking-trap signature gets logged for the provider profile
    (``.local/docs/llm-provider-profile.md``).
    """
    raw = getattr(resp, "raw_representation", None)
    messages = getattr(raw, "messages", None) or []
    for msg in reversed(messages):
        if getattr(msg, "role", None) != "assistant":
            continue
        contents = list(getattr(msg, "contents", None) or [])
        if any(_reasoning_only(c) for c in contents):
            return (
                "reasoning-only final turn (glm thinking trap:"
                " reasoning_content present, content empty)"
            )
        if not any(
            getattr(c, "type", None) in ("text", "function_call") for c in contents
        ):
            return "empty final turn (no text, no tool calls)"
        return None
    return None


def _build_agent(
    tools: list,
    language: str,
    score_columns: list | None = None,
    chat_client: object | None = None,
) -> Agent:
    client = chat_client if chat_client is not None else get_chat_client("inspector")
    return Agent(
        client,
        build_instructions(language, score_columns),
        name="InspectorAgent",
        tools=tools,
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


async def run_inspector_agent(
    req: EvaluationRequest,
    *,
    integrity: IntegritySummary | None = None,
    render: bool = True,
    chat_client: object | None = None,
    chat_options: object | None = None,
) -> EvaluationResponse:
    """Score the interview and (optionally) render the report files.

    ``integrity`` is NEVER shown to the model; it only feeds the files built
    after the loop (None → a neutral ``IntegritySummary()``). ``render=False``
    returns empty ``pdf_base64`` / ``report_markdown``. ``chat_client`` /
    ``chat_options`` None → the team's ``inspector`` profile. Raises if the
    agent never calls finalize_scorecard().
    """
    track = _derive_track(req)
    coverage = _summarize_coverage(req)

    # One retry with a firmer instruction: small local models sometimes answer in
    # plain text instead of emitting a tool call, which ends the run with no
    # ScoreCard. Fresh tools per attempt (they hold the accumulated state).
    options = chat_options
    if options is None:
        options = get_chat_options("inspector")
    sc: ScoreCard | None = None
    scored = 0
    for attempt in (1, 2):
        tools, result = make_inspector_tools(req, None, coverage)
        agent = _build_agent(tools, req.language, req.score_columns, chat_client)
        prompt = build_user_prompt(req, track)
        if attempt == 2:
            prompt += (
                "\nIMPORTANT: complete the workflow ONLY by calling tools — do NOT"
                " write a plain-text answer. Start by calling get_evaluation_brief()."
            )
        resp = await agent.run(prompt, options=options)
        sc = result.get("scorecard")
        scored = result.get("scored", 0)
        if sc is not None:
            break
        # Diagnose the failed turn: the glm thinking trap (reasoning present,
        # content empty) has its own signature so the provider profile can
        # correlate it — see .local/docs/llm-provider-profile.md.
        signature = _final_turn_signature(resp)
        logger.warning(
            "inspector attempt %d ended without finalize_scorecard() "
            "(%d competencies scored%s)",
            attempt,
            scored,
            f"; final turn: {signature}" if signature else "",
        )

    if sc is None:
        raise ValueError(
            f"Inspector Agent did not call finalize_scorecard() after 2 attempts "
            f"({scored} competencies scored). The model likely answered in plain "
            f"text instead of calling tools."
        )

    sc = _backfill(sc, req, track)

    # Files are built exactly once, here, after scoring (the model has no
    # render tool and never sees ``integrity``).
    pdf_bytes = b""
    markdown = ""
    if render:
        final_integrity = integrity if integrity is not None else IntegritySummary()
        pdf_bytes = report_builder.build_pdf(
            sc, final_integrity, req.language, coverage=coverage
        )
        markdown = report_builder.build_markdown(
            sc, final_integrity, req.language, coverage=coverage
        )

    report_dict = sc.model_dump(mode="json")
    if coverage is not None:
        report_dict["coverage"] = coverage.model_dump(mode="json")
    report_dict["is_mock"] = False

    logger.info(
        "inspector: scored %s (%s) overall=%.1f rec=%s — PDF %d bytes (render=%s)",
        sc.candidate_name,
        track,
        sc.overall_score,
        sc.recommendation.value,
        len(pdf_bytes),
        render,
    )

    return EvaluationResponse(
        interview_id=req.interview_id,
        report=report_dict,
        report_markdown=markdown,
        pdf_base64=base64.b64encode(pdf_bytes).decode("ascii") if render else "",
        source="inspector-agent",
    )
