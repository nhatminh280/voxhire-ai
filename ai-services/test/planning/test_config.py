"""Settings source order for ai-services."""

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_non_secret_defaults_from_yaml():
    s = Settings(_env_file=None)

    assert s.backend_url == "http://localhost:8000"
    assert s.openai_base_url == "http://localhost:8100/v1"
    assert s.planning_model == "Qwen/Qwen3-8B-AWQ"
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

    assert s.openai_api_key == "secret"
    assert s.openai_base_url == "http://localhost:8100/v1"
    assert s.planning_model == "Qwen/Qwen3-8B-AWQ"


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

    assert s.llm_provider == "vllm"
    assert s.llm_request_extras == {}


def test_llm_provider_validator():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider="bogus")

    for pid in ("vllm", "glm-api", "mock"):
        assert Settings(_env_file=None, llm_provider=pid).llm_provider == pid


def test_llm_provider_env_override(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")

    assert Settings(_env_file=None).llm_provider == "mock"
