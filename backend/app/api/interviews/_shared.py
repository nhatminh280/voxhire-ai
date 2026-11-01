"""Shared helpers for the interviews API package.

Split out of the historical single-module ``app/api/interviews.py`` (pure
move, P5 of the refactor plan): the 404 lookup, the best-effort ClickHouse
loggers, the SSE subscriber registry (ONE module-level singleton shared by
the background evaluation task and the ``/events`` stream), and the
background Inspector Agent run kicked off by ``/end``.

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
from app.services import inspector_agent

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


async def _notify_report_ready(interview_id: str) -> None:
    for q in _sse_queues.get(interview_id, []):
        await q.put({"event": "report_ready", "interview_id": interview_id})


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

        await _notify_report_ready(str(interview_id))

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
