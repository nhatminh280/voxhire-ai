import logging

from fastapi import APIRouter, HTTPException

from app.agents.inspector.agent import run_inspector_agent
from app.schemas.evaluation import EvaluationRequest, EvaluationResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/inspector", tags=["inspector"])


@router.post("/evaluate", response_model=EvaluationResponse)
async def evaluate(req: EvaluationRequest) -> EvaluationResponse:
    """Score the interview and produce the report (PDF + markdown + scorecard).

    Called by the backend when an interview ends (/end). On error → 500; the
    backend then keeps the interview in EVALUATING (no mock report) so it can be
    retried.
    """
    try:
        return await run_inspector_agent(req)
    except Exception as exc:
        logger.exception("Inspector agent failed")  # full traceback server-side
        raise HTTPException(status_code=500, detail=f"Inspector agent error: {exc}")
