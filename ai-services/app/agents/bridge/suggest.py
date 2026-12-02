"""Bridge "suggest questions": the Planning Agent's suggestion for the backend's P2 editor, under one deadline.

The route gives each request a deadline (counted from its arrival, queue time included). ``DeadlineClient`` hands every
model call only the time left: the call's timeout is cut to it and a first-token guard is added (``LlmClient`` always
streams, and without that guard the wait for response headers can last the full timeout again). The CV analysis is
skipped (the suggestion then runs on the JD alone) when it would leave the question call less than ``RESERVE_S``; the
question call runs with whatever is left, and no call starts with less than ``MIN_CALL_S``. A request that waited so long
in the queue that nothing is left makes no call at all. Under ``LLM_PROVIDER=mock`` no call is made either.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from app.agents.planning.suggest import SuggestedQuestion, SuggestRequest, suggest_questions
from app.infra.llm import get_agent_runner
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.errors import LlmTimeout
from app.llm.settings import LlmSettings, load_settings

logger = logging.getLogger(__name__)

_ID_PREFIX = "suggest-"  # prefix of the call-log interview id; the session id follows
MAX_ID_CHARS = 64
MIN_CALL_S = 4.0  # a model call is not started with less time than this
RESERVE_S = 8.0  # kept for the question call while the CV analysis runs
FIRST_TOKEN_SHARE = 0.75  # no first token within this share of a call's time -> timeout (cuts a hung connection)
_QUESTION_AGENT = "suggest_questions"


class DeadlineClient:
    """``call(agent, messages, result_type, *, interview_id)`` like ``LlmClient``, every call bounded by ``deadline``.

    ``deadline`` is a ``clock()`` reading. A call that cannot get ``MIN_CALL_S`` raises ``LlmTimeout`` without any request
    (the planning code turns that into the JD-only fallback or ``None``).
    """

    def __init__(
        self,
        settings: LlmSettings,
        budget: Budget,
        logger_: Any,
        deadline: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        make_client: Callable[[LlmSettings, Budget, Any], Any] = LlmClient,
    ):
        self._settings, self._budget, self._logger = settings, budget, logger_
        self._deadline, self._clock, self._make = deadline, clock, make_client

    def call(self, agent: str, messages: list[dict[str, Any]], result_type: type, *, interview_id: str | None = None):
        left = self._deadline - self._clock() - (0.0 if agent == _QUESTION_AGENT else RESERVE_S)
        if left < MIN_CALL_S:
            raise LlmTimeout(f"{agent}: only {max(left, 0.0):.1f}s left before the request deadline")
        cfg = self._settings.for_agent(agent)
        timeout = min(cfg.timeout_s, left)
        first = min(cfg.first_token_timeout_s or timeout, timeout * FIRST_TOKEN_SHARE)
        capped = cfg.model_copy(update={"timeout_s": timeout, "first_token_timeout_s": first})
        settings = self._settings.model_copy(update={"agents": {**self._settings.agents, agent: capped}})
        return self._make(settings, self._budget, self._logger).call(
            agent, messages, result_type, interview_id=interview_id
        )


def _client(deadline: float) -> DeadlineClient:
    """A client with its own per-call budget (the cap of one run, not of the process), the shared call log and the deadline."""
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    llm = load_settings()
    return DeadlineClient(llm, Budget(llm.budget_usd), shared_call_logger(), deadline)


def suggest_for_session(session_id: str, req: SuggestRequest, deadline: float) -> list[SuggestedQuestion] | None:
    """Questions for ``req`` within ``deadline`` (a ``time.monotonic()`` reading), or ``None`` on any failure.

    Never raises; the log carries the error type only."""
    try:
        if deadline - time.monotonic() < MIN_CALL_S:
            logger.warning("bridge suggest: deadline passed before start session=%s", session_id[:MAX_ID_CHARS])
            return None
        if get_agent_runner("planning") is not None:
            return None  # LLM_PROVIDER=mock: no paid call from a mock stack (like /evaluate); the backend answers 503
        return suggest_questions(req, _client(deadline), interview_id=_ID_PREFIX + session_id[:MAX_ID_CHARS])
    except Exception as exc:  # noqa: BLE001 - the backend answers 503 and HR types by hand
        logger.warning("bridge suggest: not run session=%s error=%s", session_id[:MAX_ID_CHARS], type(exc).__name__)
        return None
