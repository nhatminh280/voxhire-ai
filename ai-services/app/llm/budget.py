"""Per-run spending cap and cost estimates, safe under threads."""

import math
import threading
from typing import Any

from app.llm.errors import LlmBudgetExceeded
from app.llm.settings import Price


def _require_finite_non_negative(name: str, value: float) -> None:
    if math.isnan(value) or value < 0:
        raise ValueError(f"{name} must be a non-negative number, got {value}")


class Budget:
    """Tracks USD spent against a cap; shared by all agents of a run.

    A call first `reserve`s its worst-case cost (atomic check + hold), then
    `settle`s with the actual cost, so parallel calls cannot cross the cap.
    """

    def __init__(self, cap_usd: float):
        _require_finite_non_negative("cap_usd", cap_usd)
        self._cap = cap_usd
        self._spent = 0.0
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    def reserve(self, worst_usd: float) -> None:
        """Hold `worst_usd`; raise if that could cross the cap."""
        _require_finite_non_negative("worst_usd", worst_usd)
        with self._lock:
            spent = self._spent
            if spent + worst_usd > self._cap:
                raise LlmBudgetExceeded(
                    f"spent ${spent:.4f} + worst case ${worst_usd:.4f} "
                    f"would exceed the cap of ${self._cap:.2f}"
                )
            self._spent = spent + worst_usd

    def settle(self, reserved_usd: float, actual_usd: float) -> None:
        """Replace a reservation by the actual cost of the call."""
        _require_finite_non_negative("reserved_usd", reserved_usd)
        _require_finite_non_negative("actual_usd", actual_usd)
        with self._lock:
            self._spent += actual_usd - reserved_usd


def worst_case_usd(price: Price, input_tokens: int, max_tokens: int) -> float:
    """Upper bound of a call: all input tokens plus a full-length answer."""
    return (
        input_tokens * price.input_per_m + max_tokens * price.output_per_m
    ) / 1_000_000


def estimate_input_tokens(messages: list[dict[str, Any]]) -> int:
    """Rough token count: characters / 3, rounded up (conservative for Vietnamese)."""
    chars = sum(len(str(m.get("content", ""))) for m in messages)
    return math.ceil(chars / 3)
