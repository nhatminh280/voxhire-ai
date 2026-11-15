"""Reports v2 (SOW-13 §5.5), called by the backend after a session and for the final summary.

An LLM failure never becomes a 5xx: the evaluator answers with a deterministic
fallback report (``source: "fallback"``). Under ``LLM_PROVIDER=mock`` the active
provider serves canned, content-derived reports instead (the P4 seam).
"""

import logging

from fastapi import APIRouter

from app.agents.session_report import normalize
from app.agents.session_report.agent import evaluate_session, rollup
from app.infra.llm import get_agent_runner
from app.schemas.session_report import (
    RollupRequest,
    RollupResponse,
    SessionReportRequest,
    SessionReportResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


def _mock_runner(agent: str):
    """The active provider's canned runner for ``agent`` (mock only), else None."""
    try:
        return get_agent_runner(agent)
    except Exception:  # a broken provider config means: no canned runner
        logger.exception("reports: provider lookup failed; the real evaluator runs")
        return None


@router.post("/session", response_model=SessionReportResponse)
async def session_report(req: SessionReportRequest) -> SessionReportResponse:
    """Evaluate one session: score 0-100, verdict hint, summary, strengths, concerns, items
    and the integrity note ("N moments flagged for review", never a verdict)."""
    try:
        runner = _mock_runner("session_report")
        if runner is not None:
            return await runner(req)
        return await evaluate_session(req)
    except Exception:  # never a 5xx for the evaluator: the fallback answers
        logger.exception("session report failed; deterministic fallback returned")
        return normalize.session_fallback(req)


@router.post("/rollup", response_model=RollupResponse)
async def rollup_report(req: RollupRequest) -> RollupResponse:
    """Summarise every phase of a case for HR's final decision (HR decides)."""
    try:
        runner = _mock_runner("report_rollup")
        if runner is not None:
            return await runner(req)
        return await rollup(req)
    except Exception:  # never a 5xx for the roll-up: the fallback answers
        logger.exception("rollup failed; deterministic fallback returned")
        return normalize.rollup_fallback(req)
