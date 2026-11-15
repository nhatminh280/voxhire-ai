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
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import InterviewStatus
from app.databases.session import SessionLocal
from app.models.interview import Interview
from app.services.session_service import resolve_interview
from app.schemas.assignment import AssignmentType
from app.schemas.cv import CVFields
from app.schemas.plan import InterviewConfig, PlanRequest
from app.services import (
    activity_log_service,
    assignment_agent,
    clickhouse_log_service,
    inspector_agent,
    livekit_service,
    planning_agent,
)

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


def _plan_config(interview: Interview) -> InterviewConfig | None:
    """The row's HR checklist (issue 4A) for a plan / refine request.

    A stored config that no longer validates (schema drift) is dropped with a
    warning rather than failing planning — the plan is just unconstrained."""
    if not interview.config:
        return None
    try:
        return InterviewConfig.model_validate(interview.config)
    except ValueError:
        logger.warning(
            "interview %s: stored config no longer validates — ignored",
            interview.id,
        )
        return None


async def _plan_background(interview_id: UUID) -> None:
    """Planning + Assignment agents run here; called via asyncio.create_task
    from ``POST /interviews/draft`` (review-before-link).

    The row is already persisted as DRAFT with the extracted CV; this task
    fills in ``plan`` + ``assignment`` (both LLM calls run concurrently),
    then notifies SSE subscribers with ``plan_ready``. On failure the row
    simply stays DRAFT with no plan — HR retries via refine/regenerate. Lost
    on a restart (in-flight task gone) — acceptable, same tradeoff as
    evaluation.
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
                config=_plan_config(interview),
                language=interview.language or "en",
            )
            # Transient carrier: the Assignment Agent reads JD/CV straight
            # off the Interview model; it never touches the persisted row.
            # language / level / coding_mode MUST be copied by hand: column
            # defaults only apply on INSERT, so a transient row would send
            # language=None and the agent fell back to an English, one-problem
            # assignment for a vi junior session (issue #1, B1/B9).
            assignment_input = Interview(
                id=interview.id,
                position=interview.position,
                jd_text=interview.jd_text,
                special_requirements=interview.special_requirements,
                cv_text=interview.cv_text,
                language=interview.language,
                level=interview.level,
                coding_mode=interview.coding_mode,
                config=interview.config,
            )
            if assignment_agent.test_enabled(interview):
                plan, assignment = await asyncio.gather(
                    planning_agent.generate_plan(plan_req, cv_fields),
                    assignment_agent.generate_assignment(assignment_input),
                )
            else:
                # HR switched the test part off on the create form: no test.
                plan, assignment = await planning_agent.generate_plan(plan_req, cv_fields), None
            interview.plan = plan.model_dump()
            interview.assignment = assignment.model_dump(mode="json") if assignment else None
            interview.coding_assistant_enabled = (
                assignment.coding.ai_assistant_enabled
                if assignment and assignment.type == AssignmentType.coding and assignment.coding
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


# Strong references to in-flight background evaluation tasks (same GC reason
# as _plan_tasks; _end_session schedules them).
_evaluate_tasks: set[asyncio.Task] = set()


async def _evaluate_background(
    interview_id: UUID, proctor_events: list[dict]
) -> None:
    """Inspector Agent runs here; called via asyncio.create_task from /end."""
    try:
        async with SessionLocal() as session:
            interview = await resolve_interview(session, interview_id)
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


_ENDED = (InterviewStatus.EVALUATING, InterviewStatus.COMPLETED, InterviewStatus.CANCELED)


async def _end_session(
    session: AsyncSession,
    interview: Interview,
    *,
    actor_type: str,
    actor_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Shared end flow (P12): candidate ``/end`` and HR ``hr/control end``.

    Marks the interview EVALUATING, logs the end (with the acting side),
    kicks off the background Inspector run, and broadcasts ``control:end`` so
    the worker leaves and the candidate browser finalizes its recording.

    Applied once (SOW-08): a session already ended — evaluating, completed,
    or canceled by HR — is left as it is, so a resent or second end (the
    worker after an HR cancel, the candidate after HR's end) never scores it
    again.
    """
    if interview.status in _ENDED:
        return
    proctor_logs = await activity_log_service.get_by_type(
        session, interview.id, "proctor_violation"
    )
    proctor_events = [log.event_data for log in proctor_logs if log.event_data]

    interview.status = InterviewStatus.EVALUATING

    await activity_log_service.log(
        session,
        "interview_ended",
        interview_id=interview.id,
        actor_type=actor_type,
        actor_id=actor_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    await session.commit()

    # Fire Inspector Agent in background — the caller returns immediately.
    # Frontend subscribes to /{interview_id}/events for the report_ready signal.
    # Strong ref (same reason as _plan_tasks): the loop only holds weak refs,
    # so an unreferenced task can be garbage-collected mid-flight.
    # the session that ended (= interview.id for the first session)
    task = asyncio.create_task(_evaluate_background(interview.active_session.id, proctor_events))
    _evaluate_tasks.add(task)
    task.add_done_callback(_evaluate_tasks.discard)

    # Tell the room the interview is over. Best-effort.
    if interview.room_name:
        try:
            await livekit_service.send_room_data(
                interview.room_name, {"type": "control:end"}
            )
        except Exception:  # noqa: BLE001
            pass

    duration_ms = 0
    if interview.created_at:
        duration_ms = int(
            (datetime.now(timezone.utc) - interview.created_at).total_seconds() * 1000
        )
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(
        None,
        lambda: clickhouse_log_service.log_system_event(
            "interview_ended",
            "Interview ended, evaluation started in background",
            interview_id=interview.id,
            duration_ms=duration_ms,
            event_data={"status": str(interview.status), "actor_type": actor_type},
        ),
    )


async def _get_or_404(session: AsyncSession, interview_id: UUID) -> Interview:
    """The case for an interview id or a session id (live fields bound to that session)."""
    interview = await resolve_interview(session, interview_id)
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Interview not found"
        )
    return interview
