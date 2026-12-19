"""Bridge "rank / compare candidates": the ranking service under one deadline, with its own per-request budget.

The route counts the deadline from the request's arrival. ``_Guard`` hands a model call to the client only while time is
left, so a request the route has already given up on stops spending. Under ``LLM_PROVIDER=mock`` no call is made (like
``/evaluate``), and any failure answers ``None`` (the route says 503; the backend keeps its score-based list). Logs carry
ids, counts and the error type only.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from app.agents.ranking.models import CompareRequest, CompareResponse, RankRequest, RankResponse
from app.agents.ranking.service import RankingUnavailable, compare_candidates, rank_candidates
from app.infra.llm import get_agent_runner
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.errors import LlmTimeout
from app.llm.settings import load_settings

logger = logging.getLogger(__name__)

MIN_CALL_S = 3.0  # a model call is not started with less time than this
_ID_PREFIX = "rank"


class _Guard:
    """``call(...)`` like ``LlmClient``; every call is bounded by the time left (total and first token), and one that
    cannot get ``MIN_CALL_S`` raises ``LlmTimeout`` without any request, so a request the route already gave up on ends
    within seconds instead of spending to the end of its batch."""

    def __init__(self, inner: Any, deadline: float, clock: Callable[[], float] = time.monotonic):
        self._inner, self._deadline, self._clock = inner, deadline, clock

    def call(self, agent: str, messages: list[dict[str, Any]], result_type: type, *, interview_id: str | None = None):
        left = self._deadline - self._clock()
        if left < MIN_CALL_S:
            raise LlmTimeout(f"{agent}: the request deadline is too close")
        return self._inner.call_with_record(agent, messages, result_type, interview_id=interview_id, timeout_s=left)[0]


def _client(deadline: float) -> tuple[_Guard, Callable[[], float]]:
    """A client with its own budget (the cap of one request), the shared call log and the deadline."""
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    llm = load_settings()
    budget = Budget(llm.budget_usd)
    return _Guard(LlmClient(llm, budget, shared_call_logger()), deadline), lambda: budget.spent_usd


def _mock() -> bool:
    return get_agent_runner("planning") is not None


def rank_for_request(req: RankRequest, deadline: float, request_id: str = "") -> RankResponse | None:
    """The ranking, or ``None`` on any failure (never raises)."""
    try:
        if _mock():
            return None  # LLM_PROVIDER=mock: no paid call from a mock stack
        client, cost = _client(deadline)
        return rank_candidates(req, client, run_id=f"{_ID_PREFIX}-{request_id}"[:40], cost=cost)
    except RankingUnavailable:
        return None
    except Exception as exc:  # noqa: BLE001 - the backend keeps its score-based list
        logger.warning("bridge rank: not run error=%s", type(exc).__name__)
        return None


def compare_for_request(req: CompareRequest, deadline: float, request_id: str = "") -> CompareResponse | None:
    """The comparison, or ``None`` on any failure (never raises)."""
    try:
        # Both candidates carry their stored readings: no model is called, so none is built (and the mock provider is fine)
        if req.a.stored is not None and req.b.stored is not None:
            return compare_candidates(req, None, run_id=f"cmp-{request_id}"[:40])
        if _mock():
            return None
        client, _cost = _client(deadline)
        return compare_candidates(req, client, run_id=f"cmp-{request_id}"[:40])
    except RankingUnavailable:
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("bridge compare: not run error=%s", type(exc).__name__)
        return None
