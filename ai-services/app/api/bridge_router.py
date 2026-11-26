"""Bridge for the team backend: follow-up questions and the screening evaluation on the AI services.

Every call carries ``X-Service-Key`` equal to ``AI_BRIDGE_KEY``. No key configured here: 503. Wrong or missing: 401.
A decision that cannot be made is still a 200 with ``kind="none"``; ``reason`` says why: ``decided`` (a real
decision, a move-on included), ``unavailable`` (timeout, LLM error) or ``unsupported_lang`` (not
Vietnamese). The backend runs its own code only when ``reason != "decided"``. Logs carry ids, kinds and counts only, never candidate words.
"""

import asyncio
import hmac
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from pydantic import BaseModel

from app.agents.bridge.evaluate import evaluate_team_ctx
from app.agents.bridge.followup import FollowupDecision, decide_followup
from app.config import settings

logger = logging.getLogger(__name__)

# The candidate waits for this answer; the backend's own timeout is 6 s
FOLLOWUP_TIMEOUT_S = 4.5
# The backend's own timeout for the screening grade is 180 s (a background job); a 503 before that lets it fall back
EVALUATE_TIMEOUT_S = 170.0
# Its own small pool: a grade of up to ~3 minutes must never queue a 4.5 s follow-up behind it on the default executor
_EVALUATE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bridge-evaluate")


def require_bridge_key(x_service_key: str | None = Header(None)) -> None:
    """503 when the bridge has no key here, 401 when the caller's key is missing or wrong."""
    expected = settings.ai_bridge_key
    if not expected:
        raise HTTPException(status_code=503, detail="bridge_not_configured")
    given = x_service_key or ""
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="bad_service_key")


router = APIRouter(prefix="/api/v1/bridge", tags=["bridge"], dependencies=[Depends(require_bridge_key)])


class BridgeQuestion(BaseModel):
    """The main question; the backend sends more keys (est_minutes, followup), which are ignored."""

    id: str
    text: str
    expected: str | None = None
    tag: str | None = None


class FollowupIn(BaseModel):
    question: BridgeQuestion
    answer: str
    lang: str  # required: a missing language must not pass as Vietnamese
    position: str | None = None  # the role being hired, for the model's context


@router.post("/followup", response_model=FollowupDecision)
async def followup(body: FollowupIn) -> FollowupDecision:
    """One follow-up decision for the answer; on any failure or timeout ``kind="none"`` with ``reason="unavailable"``
    (never 5xx). ``reason`` is ``decided`` for every real decision, ``unsupported_lang`` for a non-Vietnamese session."""
    question: dict[str, Any] = body.question.model_dump()
    try:
        decision = await asyncio.wait_for(
            asyncio.to_thread(decide_followup, question, body.answer, body.lang, position=body.position),
            FOLLOWUP_TIMEOUT_S)
        logger.info("bridge followup: question=%s kind=%s answer_words=%d", body.question.id, decision.kind,
                    len(body.answer.split()))
        return decision
    except asyncio.TimeoutError:
        logger.warning("bridge followup: timeout question=%s", body.question.id)
    except Exception as exc:  # noqa: BLE001 - the backend falls back on none
        logger.warning("bridge followup: failed question=%s error=%s", body.question.id, type(exc).__name__)
    return FollowupDecision(reason="unavailable")


@router.post("/evaluate", response_model=None)
async def evaluate(ctx: dict[str, Any] = Body(...)) -> Any:
    """The team-shaped screening report, graded by the Inspector. The body is the backend's evidence ctx.

    200 with the report; 204 when the backend should grade it itself (not a screening, no questions, nothing said, or the mock LLM provider);
    503 on any failure or timeout (the backend falls back). Logs carry the error type only, never candidate words."""
    try:
        report = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_EVALUATE_POOL, evaluate_team_ctx, ctx),
                                        EVALUATE_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("bridge evaluate: timeout")
        raise HTTPException(status_code=503, detail="inspector_unavailable") from None
    except Exception as exc:  # noqa: BLE001 - the backend falls back on 503
        logger.warning("bridge evaluate: failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="inspector_unavailable") from None
    if report is None:
        return Response(status_code=204)
    return report
