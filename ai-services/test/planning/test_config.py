"""Settings source order for ai-services."""

import pytest
from pydantic import ValidationError

from app.config import Settings, _load_yaml_config


def test_non_secret_defaults_from_yaml():
    s = Settings(_env_file=None)
    yaml_defaults = _load_yaml_config()

    assert s.backend_url == "http://localhost:8000"
    # The LLM endpoint and model ids are branch-specific (main carries the
    # self-hosted Qwen defaults, glm-api empties them to env-required), so
    # assert they track the yml config rather than a literal.
    assert s.openai_base_url == yaml_defaults["openai_base_url"]
    assert s.planning_model == yaml_defaults["planning_model"]
    assert s.mcp_port == 8001


def test_dotenv_only_loads_openai_api_key(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=secret\n"
        "OPENAI_BASE_URL=http://stale.local/v1\n"
        "PLANNING_MODEL=stale-model\n",
        encoding="utf-8",
    )

    s = Settings(_env_file=env_file)
    yaml_defaults = _load_yaml_config()

    assert s.openai_api_key == "secret"
    # The stale endpoint/model in the file must NOT leak: the dotenv source
    # only feeds the secret fields, and these two stay at their yml values
    # (branch-specific literals — see test_non_secret_defaults_from_yaml).
    assert s.openai_base_url == yaml_defaults["openai_base_url"]
    assert s.planning_model == yaml_defaults["planning_model"]


def test_process_env_can_override_runtime_config(monkeypatch):
    monkeypatch.setenv("BACKEND_URL", "http://host.docker.internal:8000")

    s = Settings(_env_file=None)

    assert s.backend_url == "http://host.docker.internal:8000"


def test_llm_provider_defaults(monkeypatch):
    # The env source outranks field defaults — clear the seam's own keys so
    # a host export (e.g. trying glm-api) cannot flip these assertions.
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_REQUEST_EXTRAS", raising=False)

    s = Settings(_env_file=None)
    yaml_defaults = _load_yaml_config()

    # The default provider (and its request extras) are branch-specific —
    # main defaults to the self-hosted vllm stack, glm-api to the GLM API
    # provider with thinking extras — so they track the yml, not a literal.
    assert s.llm_provider == yaml_defaults["llm_provider"]
    assert s.llm_request_extras == yaml_defaults.get("llm_request_extras", {})


def test_llm_provider_validator():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider="bogus")

    for pid in ("vllm", "glm-api", "mock"):
        assert Settings(_env_file=None, llm_provider=pid).llm_provider == pid


def test_llm_provider_env_override(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")

    assert Settings(_env_file=None).llm_provider == "mock"


def test_planning_token_budgets_leave_room_for_qwen3_thinking(monkeypatch):
    # Qwen3 spends reasoning tokens from the same cap; 1536/1100 cut the JSON (live run 07/11).
    monkeypatch.delenv("PLANNING_MAX_TOKENS", raising=False)
    monkeypatch.delenv("PLANNING_ANALYST_MAX_TOKENS", raising=False)
    yaml_defaults = _load_yaml_config()
    assert yaml_defaults["planning_max_tokens"] == 4096
    assert yaml_defaults["planning_analyst_max_tokens"] == 3072
    s = Settings(_env_file=None)
    assert (s.planning_max_tokens, s.planning_analyst_max_tokens) == (4096, 3072)
