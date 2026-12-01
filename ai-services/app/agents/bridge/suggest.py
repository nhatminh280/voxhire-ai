"""Bridge "suggest questions": the Planning Agent's suggestion for the backend's P2 editor, with its own LLM client."""

from __future__ import annotations

import logging

from app.agents.planning.suggest import SuggestedQuestion, SuggestRequest, suggest_questions
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.settings import load_settings

logger = logging.getLogger(__name__)

_ID_PREFIX = "suggest-"  # prefix of the call-log interview id; the session id follows
MAX_ID_CHARS = 64


def _client() -> LlmClient:
    """A client with its own per-call budget (the cap of one run, not of the process) and the shared call log."""
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    llm = load_settings()
    return LlmClient(llm, Budget(llm.budget_usd), shared_call_logger())


def suggest_for_session(session_id: str, req: SuggestRequest) -> list[SuggestedQuestion] | None:
    """Questions for ``req``, or ``None`` on any failure (never raises; the log carries the error type only)."""
    try:
        return suggest_questions(req, _client(), interview_id=_ID_PREFIX + session_id[:MAX_ID_CHARS])
    except Exception as exc:  # noqa: BLE001 - the backend answers 503 and HR types by hand
        logger.warning("bridge suggest: not run session=%s error=%s", session_id[:MAX_ID_CHARS], type(exc).__name__)
        return None
