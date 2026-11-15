import base64
import logging

from fastapi import APIRouter, HTTPException

from app.agents.inspector.agent import _summarize_integrity, run_inspector_agent
from app.agents.inspector.domain import report as report_builder
from app.infra.llm import get_agent_runner
from app.schemas.evaluation import (
    CoverageSummary,
    EvaluationRequest,
    EvaluationResponse,
    ScoreCard,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/inspector", tags=["inspector"])


def _attach_integrity(
    req: EvaluationRequest, resp: EvaluationResponse
) -> EvaluationResponse:
    """Add the proctoring section the Inspector LLM never sees.

    Deterministic, computed from ``req.proctor_events``. The PDF/markdown the
    agent rendered carry a neutral integrity placeholder, so when they exist
    they are rendered again here with the real summary.
    """
    integrity = _summarize_integrity(req.proctor_events)
    resp.report["integrity"] = integrity.model_dump(mode="json")
    if not (resp.pdf_base64 or resp.report_markdown):
        return resp  # mock runner: no files to refresh
    sc = ScoreCard.model_validate(resp.report)
    raw_cov = resp.report.get("coverage")
    cov = CoverageSummary.model_validate(raw_cov) if raw_cov else None
    if resp.report_markdown:
        resp.report_markdown = report_builder.build_markdown(
            sc, integrity, req.language, coverage=cov
        )
    if resp.pdf_base64:
        pdf = report_builder.build_pdf(sc, integrity, req.language, coverage=cov)
        resp.pdf_base64 = base64.b64encode(pdf).decode("ascii")
    return resp


@router.post("/evaluate", response_model=EvaluationResponse)
async def evaluate(req: EvaluationRequest) -> EvaluationResponse:
    """Score the interview and produce the report (PDF + markdown + scorecard).

    Called by the backend when an interview ends (/end). On error → 500; the
    backend then keeps the interview in EVALUATING (no mock report) so it can be
    retried. Under LLM_PROVIDER=mock the active provider serves a canned
    fixture runner instead (P4) — same seam, no LLM reachability.
    """
    try:
        runner = get_agent_runner("inspector")
        if runner is not None:
            resp = await runner(req)
        else:
            resp = await run_inspector_agent(req)
        return _attach_integrity(req, resp)
    except Exception as exc:
        logger.exception("Inspector agent failed")  # full traceback server-side
        raise HTTPException(status_code=500, detail=f"Inspector agent error: {exc}")
