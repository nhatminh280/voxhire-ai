"""Shared fixtures for the Inspector tests (no LLM, no network)."""

import pytest

from app.agents.inspector.domain.tools import make_inspector_tools
from app.contracts import ScoreColumn
from app.schemas.evaluation import EvaluationRequest, IntegritySummary


def _integrity() -> IntegritySummary:
    return IntegritySummary()


@pytest.fixture
def http_request() -> EvaluationRequest:
    """Minimal request as the HTTP route builds it: no score_columns."""
    return EvaluationRequest(interview_id="iv-1")


@pytest.fixture
def tools_for_five_columns():
    """(tools, result) where scoring is restricted to the 5 fixed columns."""
    req = EvaluationRequest(
        interview_id="iv-1", score_columns=list(ScoreColumn)
    )
    tools, result = make_inspector_tools(req, _integrity(), None)
    return _by_name(tools), result


def _by_name(tools: list):
    """Expose tools as attributes (tools.score_competency(...))."""

    class _Tools:
        pass

    holder = _Tools()
    for t in tools:
        setattr(holder, t.name, t.func)
    return holder
