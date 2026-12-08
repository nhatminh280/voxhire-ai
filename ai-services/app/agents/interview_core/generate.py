"""Generation inside a per-turn budget (I29.5).

One Interview turn may spend at most `max_generation_calls` generation calls
(shared by retries, the fallback model and regeneration after a guard block),
at most `max_guard_calls` guard calls, and `turn_deadline_s` seconds in all.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from app.contracts import LlmCallLog
from app.llm.client import LlmClient
from app.llm.errors import (
    LlmError,
    LlmOutputError,
    LlmTimeout,
    LlmTransportError,
)
from app.orchestrator.config import InterviewRules


class TurnBudget:
    """Counters and a deadline shared by everything done in one turn."""

    def __init__(
        self,
        rules: InterviewRules,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._rules = rules
        self._clock = clock
        self._start = clock()
        self._generation = rules.max_generation_calls
        self._guard = rules.max_guard_calls

    def generation_left(self) -> int:
        """Generation calls still allowed in this turn."""
        return self._generation

    def generation_spent(self) -> int:
        """Generation calls already made in this turn."""
        return self._rules.max_generation_calls - self._generation

    def guard_left(self) -> int:
        """Guard calls still allowed in this turn."""
        return self._guard

    def time_left(self) -> float:
        """Seconds left before the turn deadline (may be negative)."""
        return self._rules.turn_deadline_s - (self._clock() - self._start)

    def spend_generation(self) -> None:
        """Count one generation call."""
        self._generation = max(0, self._generation - 1)

    def spend_guard(self) -> None:
        """Count one guard call."""
        self._guard = max(0, self._guard - 1)


class GenResult(BaseModel):
    """A validated answer plus how it was reached."""

    answer: Any
    record: LlmCallLog
    errors: list[str]
    call_ids: list[str]
    latency_s: float


class GenerationFailed(Exception):
    """No answer within the turn budget."""

    def __init__(
        self,
        errors: list[str],
        call_ids: list[str],
        latency_s: float = 0.0,
    ):
        super().__init__("; ".join(errors) or "generation budget exhausted")
        self.errors = errors
        self.call_ids = call_ids
        self.latency_s = latency_s  # sum of the failed calls' total_s


# Claude chọn: = hạn chót chữ đầu
MIN_CALL_WINDOW_S = 4.0

_RETRYABLE = (LlmTimeout, LlmTransportError, LlmOutputError)
# The provider may be at fault: the next call of that agent goes elsewhere.
_STALLS = (LlmTimeout, LlmTransportError)


def generate(
    client: LlmClient,
    agents: tuple[str, ...],
    messages: list[dict[str, Any]],
    result_type: type[BaseModel],
    interview_id: str,
    budget: TurnBudget,
) -> GenResult:
    """Ask the model until one answer validates or the budget runs out.

    Call k uses `agents[min(spent, len(agents) - 1)]`, `spent` counting every
    generation call already made this turn. After a timeout or transport
    error, the next call of the same agent rotates its pinned provider order
    by one and ignores the provider that failed, when its name is known; an
    invalid answer changes nothing. Config and budget errors from the LLM
    layer propagate at once.
    """
    errors: list[str] = []
    call_ids: list[str] = []
    latency = 0.0
    steer: dict[str, tuple[int, tuple[str, ...]]] = {}  # agent -> rotate, ignore
    while (
        budget.generation_left() > 0
        and budget.time_left() >= MIN_CALL_WINDOW_S
    ):
        spent = budget.generation_spent()
        agent = agents[min(spent, len(agents) - 1)]
        budget.spend_generation()
        rotate, ignore = steer.get(agent, (0, ()))
        try:
            answer, record = client.call_with_record(
                agent, messages, result_type, interview_id=interview_id,
                provider_rotate=rotate, provider_ignore=ignore,
                timeout_s=budget.time_left(),
            )
        except _RETRYABLE as exc:
            _note(exc, errors, call_ids)
            if exc.record is not None:
                latency += exc.record.total_s
            if isinstance(exc, _STALLS):
                failed = exc.record.provider if exc.record else None
                steer[agent] = (rotate + 1, ignore + ((failed,) if failed else ()))
            continue
        call_ids.append(record.call_id)
        latency += record.total_s
        return GenResult(
            answer=answer,
            record=record,
            errors=errors,
            call_ids=call_ids,
            latency_s=latency,
        )
    raise GenerationFailed(errors, call_ids, latency)


def _note(exc: LlmError, errors: list[str], call_ids: list[str]) -> None:
    """Record a failed attempt's error text and call id."""
    errors.append(f"{type(exc).__name__}: {exc}")
    if exc.record is not None:
        call_ids.append(exc.record.call_id)
