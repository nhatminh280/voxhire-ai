"""Errors raised by the LLM call layer."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.contracts import LlmCallLog


class LlmError(Exception):
    """Base class for every error raised by the LLM layer.

    `record` is the log entry written for the failed call (None if none).
    """

    record: "LlmCallLog | None" = None


class LlmConfigError(LlmError):
    """Bad or missing configuration (file, price, agent, API key variable)."""


class LlmOutputError(LlmError):
    """The model answered, but not with a usable result of the expected type."""


class LlmTransportError(LlmError):
    """Network error, transport-level timeout, any HTTP error status, or a
    provider error sent in the middle of a stream.

    ``status_code`` is the HTTP status when the provider sent one (e.g. 429), else None.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LlmTimeout(LlmError):
    """The whole call exceeded its deadline."""


class LlmBudgetExceeded(LlmError):
    """The run's spending limit would be exceeded; the call was not made."""
