"""Shared helpers for the interviews API package.

Split out of the historical single-module ``app/api/interviews.py`` (pure
move, P5 of the refactor plan): the 404 lookup, the best-effort ClickHouse
loggers, the SSE subscriber registry (ONE module-level singleton shared by
the background evaluation/planning tasks and the ``/events`` stream), the
background Inspector Agent run kicked off by ``/end``, and the background
Planning/Assignment run kicked off by ``POST /draft`` (review-before-link).

This module must stay dependency-free of its sibling route modules — they
all import from here, never the other way around.
"""

import asyncio
import logging
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus
from app.databases.session import SessionLocal
from app.models.interview import Interview
from app.schemas.assignment import AssignmentType
from app.schemas.cv import CVFields
from app.schemas.plan import PlanRequest
from app.services import assignment_agent, inspector_agent, planning_agent

logger = logging.getLogger(__name__)

# ClickHouse logging is optional: clickhouse-connect may be absent or the server
# unreachable. Import defensively so the API never fails to load over logging.
try:
    from app.services import log_service
except Exception:  # noqa: BLE001
    log_service = None


def _ch_system_event(**kwargs) -> None:
    if log_service is None:
        return
    try:
        log_service.log_system_event(**kwargs)
    except Exception:  # noqa: BLE001 - logging must never break a request
        pass


def _ch_testcase(**kwargs) -> None:
    if log_service is None:
        return
    try:
        log_service.log_testcase_execution(**kwargs)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# SSE — per-interview event queues.
# Multiple tabs can subscribe; each gets its own Queue.
# ---------------------------------------------------------------------------
_sse_queues: dict[str, list[asyncio.Queue]] = {}


async def _notify_event(interview_id: str, event: str) -> None:
    """Push one SSE event to every subscriber queue of this interview."""
    for q in _sse_queues.get(interview_id, []):
        await q.put({"event": event, "interview_id": interview_id})


async def _plan_background(interview_id: UUID) -> None:
    """Planning + Assignment agents run here; called via asyncio.create_task
    from ``POST /interviews/draft`` (review-before-link).

    The row is already persisted as DRAFT with the extracted CV; this task
    fills in ``plan`` + ``assignment`` (the same LLM calls the deprecated
    /generate-link alias awaits inline, run concurrently), then notifies SSE
    subscribers with ``plan_ready``. On failure the row simply stays DRAFT
    with no plan — HR retries via refine/regenerate or the deprecated
    ``/generate-link`` alias. Lost on a restart (in-flight task gone) —
    acceptable, same tradeoff as evaluation.
    """
    try:
        async with SessionLocal() as session:
            interview = await session.get(Interview, interview_id)
            if interview is None:
                logger.error(
                    "_plan_background: interview %s not found", interview_id
                )
                return

            cv_fields = CVFields(
                **{**(interview.cv_fields or {}), "raw_text": interview.cv_text}
            )
            plan_req = PlanRequest(
                position=interview.position,
                jd_text=interview.jd_text,
                special_requirements=interview.special_requirements,
                cv_markdown=interview.cv_text,
            )
            # Transient carrier: the Assignment Agent reads JD/CV straight
            # off the Interview model; it never touches the persisted row.
            assignment_input = Interview(
                id=interview.id,
                position=interview.position,
                jd_text=interview.jd_text,
                special_requirements=interview.special_requirements,
                cv_text=interview.cv_text,
            )
            plan, assignment = await asyncio.gather(
                planning_agent.generate_plan(plan_req, cv_fields),
                assignment_agent.generate_assignment(assignment_input),
            )
            interview.plan = plan.model_dump()
            interview.assignment = assignment.model_dump(mode="json")
            interview.coding_assistant_enabled = (
                assignment.coding.ai_assistant_enabled
                if assignment.type == AssignmentType.coding and assignment.coding
                else False
            )
            await session.commit()

        await _notify_event(str(interview_id), "plan_ready")

    except Exception:  # noqa: BLE001
        # Stay DRAFT with no plan — the UI keeps showing "planning" and HR
        # can retry. No mock plan: a draft must only ever review real output.
        logger.exception(
            "_plan_background failed for interview %s — staying DRAFT (no plan)",
            interview_id,
        )


# Strong references to in-flight background planning tasks — the event loop
# only holds weak refs, so an unreferenced task can be garbage-collected
# mid-flight (the done-callback discard pattern from the asyncio docs).
_plan_tasks: set[asyncio.Task] = set()


def _kick_plan_background(interview_id: UUID) -> None:
    """Schedule _plan_background on the running loop, keeping a strong ref."""
    task = asyncio.create_task(_plan_background(interview_id))
    _plan_tasks.add(task)
    task.add_done_callback(_plan_tasks.discard)


async def _evaluate_background(
    interview_id: UUID, proctor_events: list[dict]
) -> None:
    """Inspector Agent runs here; called via asyncio.create_task from /end."""
    try:
        async with SessionLocal() as session:
            interview = await session.get(Interview, interview_id)
            if interview is None:
                logger.error(
                    "_evaluate_background: interview %s not found", interview_id
                )
                return

            report, report_path = await inspector_agent.generate_report(
                interview, proctor_events=proctor_events
            )
            interview.report = report
            interview.report_path = report_path
            interview.status = InterviewStatus.COMPLETED
            await session.commit()

        await _notify_event(str(interview_id), "report_ready")

    except Exception:  # noqa: BLE001
        # NO mock report and NO FAILED status — stay in EVALUATING so the UI shows
        # "scoring" (pending) and waits for the real Inspector. Call /end again to
        # retry once the Inspector is available.
        logger.exception(
            "_evaluate_background failed for interview %s — staying EVALUATING "
            "(pending, no mock)", interview_id
        )


async def _get_or_404(session: AsyncSession, interview_id: UUID) -> Interview:
    interview = await session.get(Interview, interview_id)
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Interview not found"
        )
    return interview
