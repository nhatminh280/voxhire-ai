import logging

from fastapi import APIRouter, HTTPException

from app.agents.planning.agent import run_planning_agent, run_refine_agent
from app.agents.planning.hr_config import apply_config
from app.infra.llm import get_agent_runner
from app.schemas.plan import InterviewPlan, PlanRefineRequest, PlanRequest

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/planning", tags=["planning"])


def _vi(req: PlanRequest | PlanRefineRequest) -> bool:
    return str(getattr(req, "language", "") or "").lower().startswith("vi")


@router.post("/plan", response_model=InterviewPlan)
async def create_plan(req: PlanRequest) -> InterviewPlan:
    """Generate a structured interview plan from CV + JD.

    Called by the backend when HR submits a new interview request.
    The Planning Agent (MAF) analyzes the inputs and returns an InterviewPlan.
    Under LLM_PROVIDER=mock the active provider serves a canned fixture
    runner instead (P4) — same seam, no LLM reachability. HR's checklist
    (``req.config``, issue 4A) is enforced on whichever plan comes back.
    """
    try:
        runner = get_agent_runner("planning")
        if runner is not None:
            plan = await runner(req)
        else:
            plan = await run_planning_agent(req)
        return apply_config(plan, req.config, vietnamese=_vi(req))
    except Exception as exc:
        logger.error("Planning agent failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"Planning agent error: {exc}")


@router.post("/refine", response_model=InterviewPlan)
async def refine_plan(req: PlanRefineRequest) -> InterviewPlan:
    """Refine a draft plan's question set from an HR message (P8b).

    ONE bounded LLM call: the current plan + the HR message + the original
    context, re-run through the same validate/repair chain. The briefs are
    NOT regenerated. On failure this 500s — the backend keeps the previous
    plan and surfaces a visible error instead of persisting garbage.
    Under LLM_PROVIDER=mock the provider serves a deterministic refine
    runner through the same seam (no LLM reachability). HR's checklist is
    re-enforced on the refined set (must-ask questions, sections) but the
    Q&A count is not re-trimmed: the refine message is newer HR intent.
    """
    try:
        runner = get_agent_runner("planning_refine")
        if runner is not None:
            plan = await runner(req)
        else:
            plan = await run_refine_agent(req)
        return apply_config(plan, req.config, trim_qa=False, vietnamese=_vi(req))
    except Exception as exc:
        logger.error("Planning refine failed: %s", exc)
        raise HTTPException(
            status_code=500, detail=f"Planning refine error: {exc}"
        )
