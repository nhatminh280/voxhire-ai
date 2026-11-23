import pytest

from app.llm.errors import LlmConfigError
from app.llm.settings import load_settings
from evaluation.provider_check import arms

ROUTE = {"order": ["friendli", "coreweave"], "allow_fallbacks": True}


def _settings(pinned=True):
    base = load_settings()
    if pinned:
        return base
    return arms.arm_settings(base, "default")


def test_default_arm_strips_provider_from_interview_and_guard_only():
    base = load_settings()
    default = arms.arm_settings(base, "default")
    for agent in arms.PINNED_AGENTS:
        assert "provider" not in default.agents[agent].extra_body
        assert default.agents[agent].extra_body.get("reasoning") == {"enabled": False}  # the rest is the same
    assert default.agents["inspector"] == base.agents["inspector"]
    assert default.agents["interview_fallback"] == base.agents["interview_fallback"]


def test_default_arm_does_not_mutate_the_loaded_settings():
    base = load_settings()
    before = base.model_dump()
    default = arms.arm_settings(base, "default")
    assert base.model_dump() == before
    assert base.agents["interview"].extra_body["provider"] == ROUTE
    assert default is not base and default.agents["interview"] is not base.agents["interview"]


def test_pinned_arm_is_the_config_as_loaded():
    base = load_settings()
    pinned = arms.arm_settings(base, "pinned")
    assert pinned.model_dump() == base.model_dump()
    for agent in arms.PINNED_AGENTS:
        assert pinned.agents[agent].extra_body["provider"] == ROUTE


def test_pinned_arm_refuses_a_config_without_the_pin():
    unpinned = arms.arm_settings(load_settings(), "default")
    with pytest.raises(LlmConfigError, match="provider"):
        arms.arm_settings(unpinned, "pinned")


def test_unknown_arm_is_an_error():
    with pytest.raises(ValueError):
        arms.arm_settings(load_settings(), "third")
