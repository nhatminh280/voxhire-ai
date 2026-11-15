"""Per-session live ports for the HTTP server: own budget per session, one shared call log."""

from __future__ import annotations

import logging
import threading

from app.agents.interview_core.agent import LiveInterview
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.adapters.live.followup import LlmFollowup
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import InterviewRules
from app.orchestrator.ports import Ports

logger = logging.getLogger(__name__)

_shared_logger: CallLogger | None = None
_shared_logger_lock = threading.Lock()


class LoggingNotifier:
    """Notifier that writes each effect to the log (R17)."""

    def emit(self, interview_id: str, effect) -> None:
        logger.info(
            "Orchestrator effect: %s", effect.model_dump_json(),
            extra={"interview_id": interview_id},
        )


def shared_call_logger() -> CallLogger:
    """One CallLogger per process, created on first use, so sessions share one file lock."""
    global _shared_logger
    with _shared_logger_lock:
        if _shared_logger is None:
            settings = load_settings()
            _shared_logger = CallLogger(settings.log_path, log_content=settings.log_content)
        return _shared_logger


def live_session_ports() -> Ports:
    """Fresh ports for one session: own LiveInterview, client and Budget; prompt v7 (R1).

    The follow-up port (SOW-13 P5) shares the session's client and budget; it is only
    called when the snapshot turned follow-ups on. Needs no API key until the first LLM
    call. Wrap ``ports.assignment`` after calling this if a different assignment is wanted.
    """
    settings = load_settings()
    client = LlmClient(settings, Budget(settings.budget_usd), shared_call_logger())
    ports = mock_ports(LoggingNotifier())
    ports.interview = LiveInterview(client, InterviewRules(prompt_version="v7"))
    ports.followup = LlmFollowup(client)
    return ports
