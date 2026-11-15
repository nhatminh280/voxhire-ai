"""Reports v2 (SOW-13 P10): evaluate one session, summarise a whole case.

One LLM call each, through the provider seam (``app/infra/llm``, the
``inspector`` purpose: same model, temperature and token budget as the
Inspector). The answer is parsed leniently and normalised (normalize.py).
Any LLM failure — unreachable, timeout, unusable answer — returns the
deterministic fallback instead: these functions never raise for the LLM.
"""

from __future__ import annotations

import asyncio
import logging

from app.agents.session_report import normalize, prompts
from app.infra.llm import (
    get_chat_options,
    get_model_id,
    get_raw_async_client,
    postprocess_response,
)
from app.schemas.session_report import (
    ReportItem,
    RollupRequest,
    RollupResponse,
    SessionReportRequest,
    SessionReportResponse,
)

logger = logging.getLogger(__name__)

PURPOSE = "inspector"  # same model + options as the Inspector (configs/ai-services.yml)
# Longer than a healthy report takes even on a slow forced-thinking gateway, shorter than
# the backend's wait (inspector_request_timeout, 360 s), so the fallback still arrives.
LLM_TIMEOUT_S = 240.0


async def _complete(messages: list[dict[str, str]]) -> str:
    """The model's text answer for ``messages`` (raises on any failure)."""
    client = get_raw_async_client(PURPOSE)
    response = await asyncio.wait_for(
        client.chat.completions.create(
            model=get_model_id(PURPOSE), messages=messages, **get_chat_options(PURPOSE)
        ),
        LLM_TIMEOUT_S,
    )
    response = postprocess_response(PURPOSE, response)
    return response.choices[0].message.content or ""


async def evaluate_session(req: SessionReportRequest) -> SessionReportResponse:
    """Score one session (0-100) with a summary, strengths, concerns and items."""
    try:
        raw = await _complete(prompts.session_messages(req))
    except Exception as exc:  # noqa: BLE001 - any LLM failure: the deterministic report
        logger.warning("session report: LLM unavailable (%s: %s); fallback used",
                       type(exc).__name__, str(exc)[:200])
        return normalize.session_fallback(req)
    data = normalize.extract_json(raw)
    report = normalize.session_report(data, req) if data is not None else None
    if report is None:
        logger.warning("session report: no usable JSON in the answer (%d chars); fallback used",
                       len(raw))
        return normalize.session_fallback(req)
    return report


async def rollup(req: RollupRequest) -> RollupResponse:
    """One summary over every phase of a case, with a recommendation and the risks."""
    if not req.phases:
        return normalize.rollup_fallback(req)
    try:
        raw = await _complete(prompts.rollup_messages(req))
    except Exception as exc:  # noqa: BLE001 - any LLM failure: the deterministic roll-up
        logger.warning("rollup: LLM unavailable (%s: %s); fallback used",
                       type(exc).__name__, str(exc)[:200])
        return normalize.rollup_fallback(req)
    data = normalize.extract_json(raw)
    report = normalize.rollup_report(data, req) if data is not None else None
    if report is None:
        logger.warning("rollup: no usable JSON in the answer (%d chars); fallback used", len(raw))
        return normalize.rollup_fallback(req)
    return report


# --- LLM_PROVIDER=mock: deterministic stand-ins (P4 seam, served by the mock provider) ----


def _words(text: str) -> int:
    return len(text.split())


async def mock_session_report(req: SessionReportRequest) -> SessionReportResponse:
    """A canned but content-derived report: no LLM, same inputs → same report."""
    if req.session_type == "oa":
        score = normalize.oa_score(req.oa)
        items = normalize.oa_items(req.oa)
        summary = f"Mock evaluation: the automatic OA score is {score}/100." if score is not None \
            else "Mock evaluation: the OA has no automatic result."
    elif req.qa:
        answered = [q for q in req.qa
                    if _words(q.answer) + sum(_words(f.answer) for f in q.followups) >= 5]
        score = round(40 + 50 * len(answered) / len(req.qa))
        items = [ReportItem(label=normalize.clean_text(q.question, 120),
                            score=75 if q in answered else 30,
                            comment="Answered with detail." if q in answered else "Little or no answer.")
                 for q in req.qa][:normalize.MAX_ITEMS]
        summary = f"Mock evaluation: {len(answered)} of {len(req.qa)} questions answered with detail."
    else:
        said = [line for line in req.transcript or [] if line.speaker == "candidate" and line.text.strip()]
        score = 65 if said else 50
        items = [ReportItem(label="Communication", score=score,
                            comment=f"{len(said)} candidate turns in the transcript.")]
        summary = f"Mock evaluation: {len(said)} candidate turns in the transcript."
    return SessionReportResponse(
        score=score, verdict_hint=normalize.verdict_for(score), summary=summary,
        strengths=["Mock strength: stayed on topic."], concerns=["Mock concern: limited examples."],
        items=items, integrity_note=normalize.integrity_note(req.integrity, req.language),
        source="mock",
    )


async def mock_rollup(req: RollupRequest) -> RollupResponse:
    """A canned roll-up from the phases' own numbers and HR decisions."""
    decisions = [p.hr_decision for p in req.phases if p.hr_decision]
    if "fail" in decisions:
        recommendation = "reject"
    elif decisions and len(decisions) == len(req.phases) and all(d == "pass" for d in decisions):
        recommendation = "hire"
    else:
        recommendation = "hold"
    parts = [f"{p.type}: {'not scored' if p.score is None else f'{round(p.score)}/100'}"
             for p in req.phases]
    risks = [f"{p.type} scored below 50" for p in req.phases if p.score is not None and p.score < 50]
    return RollupResponse(
        summary="Mock roll-up: " + ("; ".join(parts) if parts else "no phase yet") + ".",
        recommendation=recommendation, risks=risks,
        integrity_overview=normalize.integrity_overview(req), source="mock",
    )
