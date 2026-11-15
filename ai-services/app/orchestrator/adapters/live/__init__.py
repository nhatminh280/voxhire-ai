"""Live adapters: the real Interview Agent wired for scenarios (no network)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.agents.interview_core.agent import LiveInterview
from app.agents.interview_core.moves import moves_for
from app.agents.interview_core.scripted_llm import scripted_client, scripted_settings
from app.orchestrator.adapters.live.followup import LlmFollowup
from app.orchestrator.adapters.mock import mock_ports
from app.llm.budget import Budget
from app.llm.calllog import CallLogger
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.config import InterviewRules
from app.orchestrator.ports import NotifierPort, Ports

if TYPE_CHECKING:
    from app.orchestrator.scenario import LiveInterviewSpec


def scripted_live_interview(spec: LiveInterviewSpec) -> LiveInterview:
    """The real LiveInterview over a scripted fake LLM; a fixed clock keeps runs deterministic."""
    allowed = set(moves_for(spec.prompt_version, "qa")) | set(moves_for(spec.prompt_version, "code"))
    for turn in spec.turns:  # a typo must fail here, not be retried by the runner
        if "error" not in turn and turn.get("move") not in allowed:
            raise ValueError(f"scripted move {turn.get('move')!r} is not valid for prompt "
                             f"{spec.prompt_version}; allowed: {sorted(allowed)}")
    client = scripted_client(scripted_settings(), spec.turns, spec.guards)
    return LiveInterview(client, InterviewRules(prompt_version=spec.prompt_version), clock=lambda: 0.0)


def live_ports(notifier: NotifierPort | None = None, rules: InterviewRules | None = None) -> Ports:
    """Mock ports with the real LLM Interview Agent (settings and key from ``configs/llm.toml`` / env)."""
    settings = load_settings()
    client = LlmClient(settings, Budget(settings.budget_usd),
                       CallLogger(settings.log_path, log_content=settings.log_content))
    ports = mock_ports(notifier)
    ports.interview = LiveInterview(client, rules)
    ports.followup = LlmFollowup(client)  # SOW-13 P5: only used when the snapshot asks for it
    return ports
