"""Reports v2 at case level (SOW-13 §5.5, B10): the AI roll-up over every phase.

``POST /interviews/{id}/rollup`` gathers the case's sessions (OA, screening,
technical) — each phase's AI report (v2, or a v1 report's overall score and
summary), HR's evaluation and decision, its integrity counts — asks
ai-services for one summary, stores it on ``interviews.rollup_report`` and
returns it. HR makes the final decision; the roll-up only recommends.
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import STAFF_ONLY
from app.api.interviews._shared import _get_or_404
from app.databases.session import get_session
from app.schemas.reports_v2 import RollupReport
from app.services import report_client, report_v2

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/interviews", tags=["interviews"])


@router.post(
    "/{interview_id}/rollup",
    response_model=RollupReport,
    dependencies=[STAFF_ONLY],
    summary="AI roll-up over every phase of the case (stored on the case, then returned)",
)
async def generate_rollup(
    interview_id: UUID, session: Annotated[AsyncSession, Depends(get_session)]
) -> RollupReport:
    """Summary, recommendation (hire | hold | reject), risks and the integrity overview.

    Regenerated on every call. ai-services unreachable → the stored roll-up is a
    fallback (``source: "fallback"``, summary "AI evaluation unavailable").
    """
    interview = await _get_or_404(session, interview_id)
    payload = await report_v2.rollup_input(session, interview)
    try:
        evaluation = await report_client.rollup_report(payload)
    except Exception as exc:  # noqa: BLE001 - ai-services down / bad answer: the fallback
        logger.warning("rollup of case %s unavailable (%s: %s); fallback stored",
                       interview.id, type(exc).__name__, str(exc)[:200])
        evaluation = report_v2.fallback_rollup(payload)
    stored = {**evaluation, "generated_at": report_v2.now_iso()}
    interview.rollup_report = stored
    await session.commit()
    return RollupReport.model_validate(stored)
