"""The LLM provider factory: registry, model-id resolution, options, args.

Resolution precedence (the P2 env seam):
  LLM_<PURPOSE>_MODEL env > legacy settings chain (verbatim from the
  pre-factory sites, i.e. configs/ai-services.yml) > LLM_MODEL env >
  fail-fast for non-mock providers.

The endpoint and the voice worker's model id get the same tail: settings
field > (voice only) LLM_MODEL env > fail-fast (mock exempt) — a blank
endpoint must never fall through to the SDK's api.openai.com default.

All construction is offline — no network happens in these tests.
"""

import pytest
from agent_framework import Content, Message
from agent_framework.openai import OpenAIChatCompletionClient
from livekit.agents.types import NOT_GIVEN
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion_chunk import ChoiceDelta
from pydantic import ValidationError

from app.config import Settings
from app.infra.llm import (
    LLMProviderError,
    get_agent_runner,
    get_chat_client,
    get_chat_options,
    get_model_id,
    get_provider,
    get_raw_async_client,
    postprocess_response,
)
from app.infra.llm.providers import PROVIDER_REGISTRY
from app.infra.llm.providers import glm_api as glm_module
from app.infra.llm.providers import vllm as vllm_module
from app.infra.llm.providers.base import PURPOSES, ProviderSpec
from app.infra.llm.providers.glm_api import (
    GLMApiProviderSpec,
    _glm_reasoning_fallback,
)
from app.infra.llm.providers.mock import MockProviderSpec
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
    # the glm extras merge reads this (pydantic-settings parses dict env
    # fields as JSON), so an exported deploy override would break every
    # exact-dict extras assertion below
    monkeypatch.delenv("LLM_REQUEST_EXTRAS", raising=False)
    # the SDK layer under agent-framework reads these directly
    for var in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"):
        monkeypatch.delenv(var, raising=False)


# ── provider registry ────────────────────────────────────────────────────────

def test_default_provider_is_vllm():
    provider = get_provider(_settings())
    assert isinstance(provider, VLLMProviderSpec)
    assert provider.provider_id == "vllm"
    # P4 landed mock — every id the Settings validator accepts is registered.
    assert set(PROVIDER_REGISTRY) == {"vllm", "glm-api", "mock"}


def test_unknown_provider_id_rejected_by_settings():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider="openai")


@pytest.mark.parametrize("pid", ["vllm", "glm-api", "mock"])
def test_known_provider_ids_pass_the_validator(pid):
    assert Settings(_env_file=None, llm_provider=pid).llm_provider == pid


def test_mock_provider_serves_runners_not_clients():
    # P4: mock is implemented — the spec builds canned agent runners for the
    # three REST agents and raises on every client factory (voice sessions,
    # coding-assistant chat, and MCP code review are out of mock scope).
    s = Settings(_env_file=None, llm_provider="mock")
    provider = get_provider(s)
    assert isinstance(provider, MockProviderSpec)
    for agent in ("planning", "assignment", "inspector"):
        assert callable(get_agent_runner(agent, s))
    assert get_agent_runner("coding_assistant", s) is None
    with pytest.raises(LLMProviderError, match="no LLM clients"):
        provider.chat_client("planning")
    with pytest.raises(LLMProviderError, match="no LLM clients"):
        provider.raw_async_client("code_review")
    with pytest.raises(LLMProviderError, match="no LLM clients"):
        provider.livekit_llm()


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
    # the endpoint and voice-model resolvers honor the same exemption
    s2 = _settings(openai_base_url="", openai_model="")
    assert _MockSpec(s2).resolve_endpoint() == ""
    assert _MockSpec(s2).resolve_voice_model_id() == ""


# ── endpoint + voice-model fail-fast (review: no silent api.openai.com) ──────

@pytest.mark.parametrize("provider", ["vllm", "glm-api"])
def test_fail_fast_missing_endpoint(provider, monkeypatch):
    # A blank endpoint must raise BEFORE any client exists — the old
    # ``or None``/``or NOT_GIVEN`` pass-through let the SDK silently target
    # its api.openai.com default (an opaque 401 that also ships the gateway
    # key and the CV/JD payload to the wrong host).
    _clear_llm_env(monkeypatch)
    s = _settings(llm_provider=provider, openai_base_url="")
    spec = get_provider(s)
    with pytest.raises(LLMProviderError, match="OPENAI_BASE_URL"):
        spec.chat_client("planning")
    with pytest.raises(LLMProviderError, match="OPENAI_BASE_URL"):
        spec.raw_async_client("code_review")
    with pytest.raises(LLMProviderError, match="OPENAI_BASE_URL"):
        spec.livekit_llm()


def test_fail_fast_missing_voice_model_id(monkeypatch):
    # The voice path bypasses the purpose chain, so it needs its own guard:
    # an unset OPENAI_MODEL used to build a worker that only failed per
    # dispatched job (v0's compose derived it from LLM_MODEL — so that env
    # var stays a valid fallback).
    _clear_llm_env(monkeypatch)
    s = _settings(openai_model="")
    with pytest.raises(LLMProviderError, match="OPENAI_MODEL"):
        get_provider(s).livekit_llm()

    monkeypatch.setenv("LLM_MODEL", "global-m")
    assert get_provider(s).resolve_voice_model_id() == "global-m"


def test_endpoint_and_voice_model_env_reads_are_live(monkeypatch):
    # D1 seam semantics: the env is read at call time, so a pin works even
    # against a settings object constructed earlier — the planning tests
    # monkeypatch env after import, against the module-level singleton.
    _clear_llm_env(monkeypatch)
    s = _settings(openai_base_url="", openai_model="")
    spec = get_provider(s)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://live:8100/v1")
    monkeypatch.setenv("OPENAI_MODEL", "live-voice")
    assert spec.resolve_endpoint() == "http://live:8100/v1"
    assert spec.resolve_voice_model_id() == "live-voice"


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
    # the chat/raw rows above: api_key RAW (empty stays "", never None).
    # base_url now goes through resolve_endpoint (fail-fast on empty — see
    # test_fail_fast_missing_endpoint), so only the truthy pass-through is
    # pinnable here.
    _clear_llm_env(monkeypatch)
    captured: dict = {}

    class _CaptureLivekit:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(vllm_module.openai, "LLM", _CaptureLivekit)

    s = _settings(
        openai_api_key="",
        interview_temperature=0.5,
        interview_max_tokens=222,
    )
    get_provider(s).livekit_llm()

    assert captured["model"] == "voice-model"
    assert captured["api_key"] == ""  # raw — no `or None` on the voice row
    assert captured["base_url"] == "http://test:8100/v1"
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


def test_request_extras_passthrough(monkeypatch):
    _clear_llm_env(monkeypatch)
    assert get_provider(_settings()).request_extras() == {}
    extras = {"extra_body": {"x": 1}}
    provider = get_provider(_settings(llm_request_extras=extras))
    assert provider.request_extras() == extras
    # vllm still ignores extras in chat_options (they ride only on glm-api);
    # the accessor stays a pure passthrough for it.


# ── glm-api provider (P3) ────────────────────────────────────────────────────

def _glm_settings(**over) -> Settings:
    over.setdefault("llm_provider", "glm-api")
    return _settings(**over)


def test_glm_provider_registered():
    provider = get_provider(_glm_settings())
    assert isinstance(provider, GLMApiProviderSpec)
    assert provider.provider_id == "glm-api"


def test_glm_request_extras_default_and_override(monkeypatch):
    # Spec-level defaults, NOT Settings defaults (main stays inert). Deploy
    # overrides win per top-level key but cannot remove a default.
    _clear_llm_env(monkeypatch)
    assert get_provider(_glm_settings()).request_extras() == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
    }
    provider = get_provider(
        _glm_settings(llm_request_extras={"reasoning_effort": "medium"})
    )
    assert provider.request_extras() == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "medium",
    }


@pytest.mark.parametrize(
    "purpose, over, expected_max",
    [
        ("planning", {"planning_max_tokens": 1536}, 1536),
        ("analyst", {"planning_analyst_max_tokens": 1100}, 1100),
        ("assignment", {"assignment_max_tokens": 8192}, 8192),
        ("coding_assistant", {"coding_assistant_max_tokens": 2048}, 2048),
        ("inspector", {"inspector_max_tokens": 4096}, 4096),
        ("code_review", {}, 512),  # literal in base.py
    ],
)
def test_glm_chat_options_carry_extras(purpose, over, expected_max, monkeypatch):
    _clear_llm_env(monkeypatch)
    opts = get_chat_options(purpose, _glm_settings(**over))
    assert opts["extra_body"] == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
        # re-ridden: agent-framework translates the top-level option to
        # max_completion_tokens, which the official GLM API does not know
        "max_tokens": expected_max,
    }
    assert opts["max_tokens"] == expected_max  # the cap itself is unchanged


@pytest.mark.parametrize("purpose", list(PURPOSES))
def test_vllm_chat_options_gain_no_extras(purpose):
    # Regression: extras are the glm spec's override, never a factory-wide
    # behavior — vllm keeps the pre-P3 options dict shape.
    assert "extra_body" not in get_chat_options(purpose, _settings())


def test_glm_chat_client_wires_reasoning_parser(monkeypatch):
    _clear_llm_env(monkeypatch)
    c = get_chat_client("planning", _glm_settings())
    assert c.model == "plan-model"
    assert c.response_parser is _glm_reasoning_fallback


def _message(**over) -> ChatCompletionMessage:
    return ChatCompletionMessage.model_validate({"role": "assistant", **over})


def test_glm_parser_surfaces_reasoning_when_content_empty():
    msg = _message(content="", reasoning_content="ANSWER")
    out = _glm_reasoning_fallback(msg, [])
    assert [c.text for c in out] == ["ANSWER"]
    assert all(c.type == "text" for c in out)


def test_glm_parser_keeps_existing_contents():
    # Covers text, refusal AND tool-call turns: agent-framework builds those
    # contents before the parser runs, so any non-empty list passes through.
    contents = [Content.from_text(text="real")]
    assert _glm_reasoning_fallback(
        _message(content="real", reasoning_content="R"), contents
    ) is contents


def test_glm_parser_opts_out_of_streaming_deltas():
    delta = ChoiceDelta.model_validate({"reasoning_content": "R"})
    contents: list[Content] = []
    assert _glm_reasoning_fallback(delta, contents) is contents


def test_glm_parser_noop_when_both_empty():
    assert _glm_reasoning_fallback(_message(content=""), []) == []


def _completion(content: str, reasoning: str | None = None) -> ChatCompletion:
    message = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return ChatCompletion.model_validate(
        {
            "id": "x",
            "object": "chat.completion",
            "created": 1,
            "model": "m",
            "choices": [
                {"index": 0, "finish_reason": "stop", "message": message}
            ],
        }
    )


def test_glm_postprocess_identity_when_content_present():
    response = _completion("solid answer")
    assert postprocess_response("code_review", response, _glm_settings()) is (
        response
    )
    assert response.choices[0].message.content == "solid answer"


def test_glm_postprocess_rewrites_empty_content_from_reasoning():
    response = _completion("", reasoning="the answer")
    assert postprocess_response("code_review", response, _glm_settings()) is (
        response
    )
    assert response.choices[0].message.content == "the answer"


def test_glm_postprocess_raises_when_both_empty():
    s = _glm_settings()
    response = _completion("")
    with pytest.raises(LLMProviderError, match="reasoning_content"):
        postprocess_response("code_review", response, s)


def test_glm_livekit_llm_args(monkeypatch):
    # The voice row for glm-api: vllm's argument shape plus extras, with the
    # api_key going through the NOT_GIVEN sentinel (the plugin raises on an
    # explicitly given falsy key, unlike the chat path's `or None`). The
    # model id and endpoint go through the fail-fast resolvers, so only the
    # satisfied-config shapes are pinnable here.
    _clear_llm_env(monkeypatch)
    captured: dict = {}

    class _CaptureLivekit:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(glm_module.openai, "LLM", _CaptureLivekit)

    s = _glm_settings(
        openai_api_key="",
        interview_temperature=0.5,
        interview_max_tokens=222,
    )
    get_provider(s).livekit_llm()

    assert captured["model"] == "voice-model"
    assert captured["api_key"] is NOT_GIVEN  # empty -> sentinel, not a raise
    assert captured["base_url"] == "http://test:8100/v1"
    assert captured["temperature"] == 0.5
    assert captured["max_completion_tokens"] == 222
    # re-ridden: the plugin only ever sends max_completion_tokens
    assert captured["extra_body"] == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
        "max_tokens": 222,
    }

    # truthy values pass through raw, extras still riding. interview_max_tokens
    # is pinned (init kwargs beat a host export even though it matches the yml
    # default).
    s2 = _glm_settings(
        openai_base_url="http://voice:8100/v1", interview_max_tokens=1000
    )
    get_provider(s2).livekit_llm()
    assert captured["api_key"] == "k"
    assert captured["base_url"] == "http://voice:8100/v1"
    # no top-level max_tokens ever — the cap rides only in extra_body
    assert "max_tokens" not in captured
    assert captured["extra_body"]["max_tokens"] == 1000  # matches the yml default


async def test_glm_chat_roundtrip_rides_extras_and_surfaces_reasoning(
    monkeypatch,
):
    # Full loop through the real agent-framework client, offline — create() is
    # stubbed at the SDK boundary: the options' extra_body rides into the
    # create call and the response parser surfaces a reasoning-only reply.
    _clear_llm_env(monkeypatch)
    # planning_temperature pinned: init kwargs beat a host export (the yml
    # default is 0.4, but the assert must not depend on that).
    s = _glm_settings(planning_temperature=0.4, planning_max_tokens=1536)
    client = get_chat_client("planning", s)
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _completion("", reasoning="ANSWER")

    monkeypatch.setattr(client.client.chat.completions, "create", fake_create)

    result = await client.get_response(
        [Message(role="user", contents=["Reply with exactly: OK"])],
        options=get_chat_options("planning", s),
    )

    assert captured["model"] == "plan-model"
    assert captured["temperature"] == 0.4
    # af's own translation — and the extra_body copy keeps the cap alive
    assert captured["max_completion_tokens"] == 1536
    assert captured["extra_body"] == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
        "max_tokens": 1536,
    }
    assert result.text == "ANSWER"  # the parser surfaced reasoning_content
