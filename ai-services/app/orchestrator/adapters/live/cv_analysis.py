"""Live CV analysis for the HTTP server: the Planning Agent's ``analyze_cv`` with its own LLM client per call."""

from __future__ import annotations

import logging

from app.agents.planning.cv_analysis import analyze_cv
from app.contracts import InterviewRequest, PlanContract
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.adapters.live.session_ports import shared_call_logger
from app.orchestrator.store.sessions import CvAnalyzer

logger = logging.getLogger(__name__)


def make_cv_analyzer() -> CvAnalyzer:
    """The analyzer ``SessionStore`` takes as ``cv_analyzer``: ``(interview_id, request) -> PlanContract | None``.

    Each call builds its own client and ``Budget`` (the shared call log only), so one analysis never spends another
    session's budget. Needs no API key until the LLM call, where ``analyze_cv`` turns a missing key into ``None``.
    Never raises; the log line carries the error type only.
    """

    def analyze(interview_id: str, request: InterviewRequest) -> PlanContract | None:
        try:
            settings = load_settings()
            client = LlmClient(settings, Budget(settings.budget_usd), shared_call_logger())
            return analyze_cv(request, client, interview_id=interview_id)
        except Exception as exc:  # noqa: BLE001 - a session must never break here
            logger.warning("session %s cv analysis not run: %s", interview_id, type(exc).__name__)
            return None

    return analyze
