"""Per-session live ports for the HTTP server: own budget per session, one shared call log."""

from __future__ import annotations

import logging
import os
import threading

from app.agents.interview_core.agent import LiveInterview
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import InterviewRules, grader_settings
from app.orchestrator.ports import Ports

logger = logging.getLogger(__name__)

_shared_logger: CallLogger | None = None
_shared_logger_lock = threading.Lock()


_REGRADE_MARGIN_S = 60.0  # kept free under the grading attempt watchdog for evidence work and thread start


def _grading_deadline_s() -> float:
    """How long one ``evaluate_session`` may take in all: the grading loop's attempt watchdog
    (``GRADER_ATTEMPT_TIMEOUT_S``, already validated at start) less a margin."""
    return grader_settings(os.environ).attempt_timeout_s - _REGRADE_MARGIN_S


class LoggingNotifier:
    """Notifier that writes each effect to the log (R17)."""

    def emit(self, interview_id: str, effect) -> None:
        logger.info("%s %s", interview_id, effect.model_dump_json())


def shared_call_logger() -> CallLogger:
    """One CallLogger per process, created on first use, so sessions share one file lock."""
    global _shared_logger
    with _shared_logger_lock:
        if _shared_logger is None:
            settings = load_settings()
            _shared_logger = CallLogger(settings.log_path, log_content=settings.log_content,
                                       max_bytes=settings.log_max_bytes, backups=settings.log_backups)
        return _shared_logger


def live_session_ports() -> Ports:
    """Fresh ports for one session: own LiveInterview, client and Budget; the live prompt (v10).

    The inspector is a LiveInspector sharing this session's Budget and the shared call log.

    Needs no API key until the first LLM call. Wrap ``ports.assignment`` after calling
    this if a different assignment is wanted.
    """
    settings = load_settings()
    budget, call_log = Budget(settings.budget_usd), shared_call_logger()
    client = LlmClient(settings, budget, call_log)
    ports = mock_ports(LoggingNotifier())
    ports.interview = LiveInterview(client, InterviewRules(prompt_version="v10"))
    ports.inspector = LiveInspector(
        budget=budget, call_logger=call_log, settings=settings, regrade_deadline_s=_grading_deadline_s()
    )
    return ports
