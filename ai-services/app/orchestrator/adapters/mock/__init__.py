"""Mock adapters: deterministic stand-ins for the five agents (no LLM, no network)."""

from __future__ import annotations

from app.orchestrator.adapters.mock.assignment import MockAssignment
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.adapters.mock.interview import MockInterview
from app.orchestrator.adapters.mock.planning import MockPlanning
from app.orchestrator.adapters.mock.proctor import MockProctor
from app.orchestrator.adapters.mock.rooms import MockRooms
from app.orchestrator.config import TimingRules
from app.orchestrator.ports import ListNotifier, NotifierPort, Ports


def mock_ports(notifier: NotifierPort | None = None, gap_s: float | None = None) -> Ports:
    """All seven ports backed by mocks; ``gap_s`` is the episode gap (#25)."""
    return Ports(
        planning=MockPlanning(), assignment=MockAssignment(), interview=MockInterview(),
        inspector=MockInspector(), rooms=MockRooms(),
        proctor=MockProctor(TimingRules().episode_gap_s if gap_s is None else gap_s),
        notifier=notifier or ListNotifier(),
    )
