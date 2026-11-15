"""Call the reports-v2 evaluator in ai-services (SOW-13 §5.5).

``POST {ai_service_url}/api/v1/reports/session`` scores one session and
``.../reports/rollup`` summarises a case. ai-services never answers 5xx for
an LLM failure (it returns a deterministic fallback); a transport failure,
an HTTP error or an answer that does not validate raises here, and the
caller falls back on its own. The one network seam: tests patch
``session_report`` / ``rollup_report``.
"""

import logging

import httpx

from app.config import settings
from app.schemas.reports_v2 import RollupEvaluation, SessionEvaluation

logger = logging.getLogger(__name__)

SESSION_PATH = "/api/v1/reports/session"
ROLLUP_PATH = "/api/v1/reports/rollup"


async def _post(path: str, body: dict) -> dict:
    url = f"{settings.ai_service_url.rstrip('/')}{path}"
    headers = (
        {"X-Service-Key": settings.internal_service_key}
        if settings.internal_service_key else None
    )
    # The evaluator waits for an LLM: the Inspector's wide budget, longer than the
    # bound ai-services puts on that call, so its fallback still arrives.
    async with httpx.AsyncClient(timeout=settings.inspector_request_timeout) as client:
        resp = await client.post(url, json=body, headers=headers)
        if resp.status_code >= 400:
            logger.warning("ai-services %s answered %s: %s",
                           path, resp.status_code, resp.text[:500])
        resp.raise_for_status()
        return resp.json()


async def session_report(payload: dict) -> dict:
    """The validated evaluation of one session (raises when ai-services cannot answer)."""
    data = await _post(SESSION_PATH, payload)
    return SessionEvaluation.model_validate(data).model_dump()


async def rollup_report(payload: dict) -> dict:
    """The validated roll-up of a case (raises when ai-services cannot answer)."""
    data = await _post(ROLLUP_PATH, payload)
    return RollupEvaluation.model_validate(data).model_dump()
