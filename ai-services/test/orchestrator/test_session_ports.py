"""Per-session live ports: own budget per session, one shared call log, v7, no key needed."""

import logging

import pytest

from app.agents.interview_core.agent import LiveInterview
from app.orchestrator.adapters.live import session_ports
from app.orchestrator.adapters.live.inspector import LiveInspector
from app.orchestrator.adapters.live.session_ports import (
    LoggingNotifier, live_session_ports, shared_call_logger,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.ports import ListNotifier, Ports


@pytest.fixture(autouse=True)
def _fresh_shared_logger(monkeypatch):
    """Each test starts with no shared logger and no API key; restored afterwards."""
    monkeypatch.setattr(session_ports, "_shared_logger", None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_ports_use_live_interview_on_v10():
    ports = live_session_ports()
    assert isinstance(ports, Ports)
    assert isinstance(ports.interview, LiveInterview)
    assert ports.interview._rules.prompt_version == "v10"


def test_each_session_gets_own_budget_and_client_but_one_logger():
    a, b = live_session_ports(), live_session_ports()
    assert a.interview is not b.interview
    assert a.interview._client is not b.interview._client
    assert a.interview._client._budget is not b.interview._client._budget
    assert a.interview._client._logger is b.interview._client._logger
    assert a.interview._client._logger is shared_call_logger()


def test_live_inspector_shares_session_budget_and_logger():
    ports = live_session_ports()
    assert ports.inspector._budget is ports.interview._client._budget
    assert ports.inspector._logger is shared_call_logger()


def test_shared_logger_is_created_once():
    assert shared_call_logger() is shared_call_logger()


def test_notifier_logs_effect_json(caplog):
    ports = live_session_ports()
    assert isinstance(ports.notifier, LoggingNotifier)

    class _Effect:
        def model_dump_json(self):
            return '{"kind": "x"}'

    with caplog.at_level(logging.INFO, logger=session_ports.logger.name):
        ports.notifier.emit("iv-1", _Effect())
    assert 'iv-1 {"kind": "x"}' in caplog.text


def test_live_session_ports_uses_live_inspector():
    ports = live_session_ports()
    assert isinstance(ports.inspector, LiveInspector)


def test_mock_ports_still_use_mock_inspector():
    assert isinstance(mock_ports(ListNotifier()).inspector, MockInspector)
