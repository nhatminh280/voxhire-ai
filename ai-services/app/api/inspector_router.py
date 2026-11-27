import logging

from fastapi import APIRouter, HTTPException

from app.agents.inspector.agent import _summarize_integrity, run_inspector_agent
from app.infra.llm import get_agent_runner
from app.schemas.evaluation import (
    EvaluationRequest,
    EvaluationResponse,
    IntegritySummary,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/inspector", tags=["inspector"])


def _attach_integrity(
    resp: EvaluationResponse, integrity: IntegritySummary
) -> EvaluationResponse:
    """Add the proctoring section the Inspector LLM never sees.

    Only sets ``report["integrity"]``: the files (when the runner rendered
    them) were already built once with this same summary.
    """
    resp.report["integrity"] = integrity.model_dump(mode="json")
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
        integrity = _summarize_integrity(req.proctor_events)
        runner = get_agent_runner("inspector")
        if runner is not None:
            resp = await runner(req)
        else:
            resp = await run_inspector_agent(req, integrity=integrity)
        return _attach_integrity(resp, integrity)
    except Exception as exc:
        logger.exception("Inspector agent failed")  # full traceback server-side
        raise HTTPException(status_code=500, detail=f"Inspector agent error: {exc}")
