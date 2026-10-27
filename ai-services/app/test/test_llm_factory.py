"""The LLM provider factory: registry, model-id resolution, options, args.

Resolution precedence (the P2 env seam):
  LLM_<PURPOSE>_MODEL env > legacy settings chain (verbatim from the
  pre-factory sites, i.e. configs/ai-services.yml) > LLM_MODEL env >
  fail-fast for non-mock providers.

All construction is offline — no network happens in these tests.
"""

import pytest
from agent_framework.openai import OpenAIChatCompletionClient
from livekit.agents.types import NOT_GIVEN
from openai import AsyncOpenAI
from pydantic import ValidationError

from app.config import Settings
from app.infra.llm import (
    LLMProviderError,
    get_chat_client,
    get_chat_options,
    get_model_id,
    get_provider,
    get_raw_async_client,
    postprocess_response,
)
from app.infra.llm.providers import PROVIDER_REGISTRY
from app.infra.llm.providers import vllm as vllm_module
from app.infra.llm.providers.base import PURPOSES, ProviderSpec
from app.infra.llm.providers.vllm import VLLMProviderSpec


def _settings(**over) -> Settings:
    """Init kwargs are the highest-priority source — the suite's only safe
    per-test config pattern (no env, no .env file)."""
    base = dict(
        _env_file=None,
        llm_provider="vllm",
        openai_api_key="k",
        openai_base_url="http://test:8100/v1",
        planning_model="plan-model",
        planning_analyst_model="",
        assignment_model="assign-model",
        coding_assistant_model="",
        inspector_model="",
        openai_model="voice-model",
    )
    base.update(over)
    return Settings(**base)


def _clear_llm_env(monkeypatch):
    """Host env must not leak into resolution/args assertions."""
    monkeypatch.delenv("LLM_MODEL", raising=False)
    for purpose in PURPOSES:
        monkeypatch.delenv(f"LLM_{purpose.upper()}_MODEL", raising=False)
    # the SDK layer under agent-framework reads these directly
    for var in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"):
        monkeypatch.delenv(var, raising=False)


# ── provider registry ────────────────────────────────────────────────────────

def test_default_provider_is_vllm():
    provider = get_provider(_settings())
    assert isinstance(provider, VLLMProviderSpec)
    assert provider.provider_id == "vllm"
    # glm-api lands in P3, mock in P4 — the P2 registry holds only vllm
    assert set(PROVIDER_REGISTRY) == {"vllm"}


def test_unknown_provider_id_rejected_by_settings():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider="openai")


@pytest.mark.parametrize("pid", ["vllm", "glm-api", "mock"])
def test_known_provider_ids_pass_the_validator(pid):
    assert Settings(_env_file=None, llm_provider=pid).llm_provider == pid


@pytest.mark.parametrize("pid", ["glm-api", "mock"])
def test_unimplemented_known_ids_fail_fast(pid):
    # The validator accepts them, but the P2 registry has only vllm — the
    # registry is the second fail-fast layer until P3/P4 land their specs.
    s = Settings(_env_file=None, llm_provider=pid)
    with pytest.raises(LLMProviderError, match="not implemented yet"):
        get_provider(s)


def test_unknown_purpose_rejected():
    s = _settings()
    with pytest.raises(LLMProviderError, match="bogus"):
        get_model_id("bogus", s)
    with pytest.raises(LLMProviderError, match="bogus"):
        get_chat_options("bogus", s)


# ── per-purpose model resolution (legacy chains, verbatim) ───────────────────

@pytest.mark.parametrize(
    "purpose, expected",
    [
        ("planning", "plan-model"),
        ("analyst", "plan-model"),  # empty analyst field falls back
        ("assignment", "assign-model"),
        ("coding_assistant", "plan-model"),  # empty -> planning_model
        ("inspector", "plan-model"),  # empty -> planning_model
        ("code_review", "voice-model"),  # openai_model first
    ],
)
def test_legacy_model_chains(purpose, expected, monkeypatch):
    _clear_llm_env(monkeypatch)
    assert get_model_id(purpose, _settings()) == expected


def test_analyst_override_field(monkeypatch):
    # The exact shape test_planning_fallback exercises: a stronger analyst
    # model with the planning model as fallback.
    _clear_llm_env(monkeypatch)
    over = {"planning_analyst_model": "strong"}
    assert get_model_id("analyst", _settings(**over)) == "strong"


# ── env-override precedence ──────────────────────────────────────────────────

def test_env_override_beats_settings(monkeypatch):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_PLANNING_MODEL", "env-m")
    assert get_model_id("planning", _settings()) == "env-m"


def test_llm_model_default_when_fields_empty(monkeypatch):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "global-m")
    s = _settings(planning_model="", openai_model="", assignment_model="")
    assert get_model_id("planning", s) == "global-m"
    assert get_model_id("code_review", s) == "global-m"


def test_settings_field_beats_llm_model(monkeypatch):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "global")
    assert get_model_id("planning", _settings(planning_model="plan-model")) == (
        "plan-model"
    )


def test_per_purpose_env_beats_llm_model(monkeypatch):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "global")
    monkeypatch.setenv("LLM_ANALYST_MODEL", "strong-env")
    assert get_model_id("analyst", _settings()) == "strong-env"


# ── fail-fast rule ───────────────────────────────────────────────────────────

def test_fail_fast_missing_model_id(monkeypatch):
    # No purpose field, no env: refuse BEFORE any network I/O (construction
    # is offline) — a misconfigured deploy fails loudly at the first call.
    _clear_llm_env(monkeypatch)
    s = _settings(planning_model="", openai_model="", assignment_model="")
    with pytest.raises(LLMProviderError, match=r"LLM_PLANNING_MODEL"):
        get_model_id("planning", s)
    with pytest.raises(LLMProviderError, match="planning"):
        get_chat_client("planning", s)


def test_mock_provider_exempt(monkeypatch):
    # Forward-looking: P4's mock provider may run keyless/model-less —
    # resolve returns "" instead of failing fast.
    _clear_llm_env(monkeypatch)

    class _MockSpec(ProviderSpec):
        provider_id = "mock"

        def chat_client(self, purpose): ...

        def raw_async_client(self, purpose): ...

        def livekit_llm(self): ...

    s = _settings(planning_model="", openai_model="", assignment_model="")
    assert _MockSpec(s).resolve_model_id("planning") == ""


# ── chat-client args ─────────────────────────────────────────────────────────

def test_chat_client_args(monkeypatch):
    _clear_llm_env(monkeypatch)
    c = get_chat_client("planning", _settings())
    assert isinstance(c, OpenAIChatCompletionClient)
    assert c.model == "plan-model"
    assert str(c.client.base_url).rstrip("/") == "http://test:8100/v1"
    assert c.client.api_key == "k"
    # the legacy chains resolve too, not just the direct field
    assert get_chat_client("analyst", _settings()).model == "plan-model"
    assert get_chat_client("code_review", _settings()).model == "voice-model"


def test_api_key_none_fallback(monkeypatch):
    # Pre-factory asymmetry, pinned at the ARGUMENT level (independent of
    # SDK-version credential enforcement): the chat path hands the SDK
    # ``or None`` when the key is empty (the SDK's env fallback), while the
    # raw path hands the value verbatim ("" stays "", no fallback).
    _clear_llm_env(monkeypatch)
    captured: list[tuple[str, dict]] = []

    class _CaptureChat:
        def __init__(self, **kwargs):
            captured.append(("chat", kwargs))

    class _CaptureRaw:
        def __init__(self, **kwargs):
            captured.append(("raw", kwargs))

    monkeypatch.setattr(vllm_module, "OpenAIChatCompletionClient", _CaptureChat)
    monkeypatch.setattr(vllm_module, "AsyncOpenAI", _CaptureRaw)

    s = _settings(openai_api_key="")
    get_chat_client("planning", s)
    get_raw_async_client("code_review", s)

    assert captured[0] == (
        "chat",
        {"model": "plan-model", "api_key": None, "base_url": "http://test:8100/v1"},
    )
    assert captured[1] == (
        "raw",
        {"api_key": "", "base_url": "http://test:8100/v1"},
    )


def test_livekit_llm_args_parity_row(monkeypatch):
    # The voice row of the parity contract, pinned argument-by-argument like
    # the chat/raw rows above: api_key RAW (empty stays "", never None) and
    # base_url `or NOT_GIVEN` (empty -> the sentinel, never None).
    _clear_llm_env(monkeypatch)
    captured: dict = {}

    class _CaptureLivekit:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(vllm_module.openai, "LLM", _CaptureLivekit)

    s = _settings(
        openai_api_key="",
        openai_base_url="",
        interview_temperature=0.5,
        interview_max_tokens=222,
    )
    get_provider(s).livekit_llm()

    assert captured["model"] == "voice-model"
    assert captured["api_key"] == ""  # raw — no `or None` on the voice row
    assert captured["base_url"] is NOT_GIVEN
    assert captured["temperature"] == 0.5
    assert captured["max_completion_tokens"] == 222

    # truthy values pass through unchanged (no sentinel, no fallback)
    s2 = _settings(openai_base_url="http://voice:8100/v1")
    get_provider(s2).livekit_llm()
    assert captured["api_key"] == "k"
    assert captured["base_url"] == "http://voice:8100/v1"


# ── per-purpose run options (exact dicts) ────────────────────────────────────

@pytest.mark.parametrize(
    "purpose, over, expected",
    [
        (
            "planning",
            {"planning_temperature": 0.4, "planning_max_tokens": 1536},
            {"temperature": 0.4, "max_tokens": 1536},
        ),
        (
            "analyst",
            {"planning_analyst_max_tokens": 1100},
            {"temperature": 0.1, "max_tokens": 1100},  # 0.1 is a LITERAL
        ),
        (
            "assignment",
            {"assignment_temperature": 0.4, "assignment_max_tokens": 8192},
            {"temperature": 0.4, "max_tokens": 8192},
        ),
        (
            "coding_assistant",
            {
                "coding_assistant_temperature": 0.3,
                "coding_assistant_max_tokens": 2048,
            },
            {"temperature": 0.3, "max_tokens": 2048},
        ),
        (
            "inspector",
            {"inspector_temperature": 0.3, "inspector_max_tokens": 4096},
            {"temperature": 0.3, "max_tokens": 4096},
        ),
        ("code_review", {}, {"temperature": 0.3, "max_tokens": 512}),  # literals
    ],
)
def test_chat_options_exact_values(purpose, over, expected):
    assert get_chat_options(purpose, _settings(**over)) == expected


# ── raw accessor + hooks ─────────────────────────────────────────────────────

def test_raw_async_client_args(monkeypatch):
    _clear_llm_env(monkeypatch)
    rc = get_raw_async_client("code_review", _settings())
    assert isinstance(rc, AsyncOpenAI)
    assert rc.api_key == "k"
    assert str(rc.base_url).rstrip("/") == "http://test:8100/v1"


def test_postprocess_identity_in_p2():
    obj = object()
    assert postprocess_response("code_review", obj, _settings()) is obj


def test_request_extras_passthrough():
    assert get_provider(_settings()).request_extras() == {}
    extras = {"extra_body": {"x": 1}}
    provider = get_provider(_settings(llm_request_extras=extras))
    assert provider.request_extras() == extras
    # vllm ignores extras in P2 — accessor contract only, nothing wired yet
