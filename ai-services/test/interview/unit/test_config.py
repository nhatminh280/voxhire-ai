"""Settings defaults for the interview-agent service.

Secrets come from the environment; non-secret defaults are asserted here.
"""

import pytest

from app.config import Settings, _load_yaml_config


def test_non_secret_defaults():
    s = Settings(_env_file=None)
    yaml_defaults = _load_yaml_config()

    assert s.agent_name == "interview-agent"
    assert s.mcp_sse_url == "http://localhost:8001/mcp/sse"
    # The LLM endpoint and voice model id are branch-specific (main carries
    # the self-hosted Qwen defaults, glm-api empties them to env-required),
    # so they track the yml config rather than a literal.
    assert s.openai_base_url == yaml_defaults["openai_base_url"]
    assert s.openai_model == yaml_defaults["openai_model"]
    assert s.interview_max_tokens == 1000
    assert s.language == "en"

    # OpenAI-compatible speech endpoints live in configs/ai-services.yml.
    assert s.stt_base_url == yaml_defaults["stt_base_url"]
    assert s.stt_model == yaml_defaults["stt_model"]
    assert s.stt_vi_base_url == yaml_defaults["stt_vi_base_url"]
    assert s.stt_vi_model == yaml_defaults["stt_vi_model"]
    # Speech endpoints are deployment-specific, so assert they track the yml
    # config rather than a literal.
    assert s.tts_base_url == yaml_defaults["tts_base_url"]
    assert s.tts_model == yaml_defaults["tts_model"]
    assert s.tts_voice == "af_bella"
    assert s.tts_response_format == "wav"
    assert s.tts_vi_base_url == yaml_defaults["tts_vi_base_url"]
    assert s.tts_vi_model == yaml_defaults["tts_vi_model"]
    assert s.tts_vi_voice == yaml_defaults["tts_vi_voice"]
    assert s.barge_in is False
    assert s.proctoring_allow_interruptions is False
    # Question engine (design doc F4) — kill switch off by default everywhere.
    assert s.question_engine_enabled is False
    assert s.per_question_silence_sec == 7
    assert s.question_reprompt_max == 1
    assert s.question_babble_min_words == 2


def test_question_engine_env_overrides(monkeypatch):
    """Env outranks the yml for the engine knobs (the kill-switch flip)."""
    monkeypatch.setenv("QUESTION_ENGINE_ENABLED", "true")
    monkeypatch.setenv("PER_QUESTION_SILENCE_SEC", "9")

    s = Settings(_env_file=None)

    assert s.question_engine_enabled is True
    assert s.per_question_silence_sec == 9
    assert s.question_reprompt_max == 1      # untouched -> yml default
    assert s.question_babble_min_words == 2  # untouched -> yml default


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "qwen2.5")
    monkeypatch.setenv("MCP_SSE_URL", "http://ai-services:8001/mcp/sse")

    s = Settings(_env_file=None)

    assert s.openai_model == "qwen2.5"
    assert s.mcp_sse_url == "http://ai-services:8001/mcp/sse"


def test_dotenv_only_loads_keys_and_secrets(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=secret\n"
        "OPENAI_MODEL=stale-from-env-file\n"
        "STT_BASE_URL=http://stale.local/v1\n",
        encoding="utf-8",
    )

    s = Settings(_env_file=env_file)
    yaml_defaults = _load_yaml_config()

    assert s.openai_api_key == "secret"
    # The stale model in the file must NOT leak: the dotenv source only
    # feeds the secret fields, and the model id stays at its yml value
    # (branch-specific literal — see test_non_secret_defaults).
    assert s.openai_model == yaml_defaults["openai_model"]
    assert s.stt_base_url == yaml_defaults["stt_base_url"]


def test_orchestrator_languages_accepts_en(monkeypatch):
    """R2: the Orchestrator speaks English too, so an "en" tag may be configured; the default stays ["vi"] (the v1
    dispatch glue carries no session language)."""
    monkeypatch.delenv("ORCHESTRATOR_LANGUAGES", raising=False)
    assert Settings.model_fields["orchestrator_languages"].default == ["vi"]
    assert Settings(_env_file=None).orchestrator_languages == ["vi"]  # the yml default too
    assert Settings(_env_file=None, orchestrator_languages=["vi", "en"]).orchestrator_languages == ["vi", "en"]
    assert Settings(_env_file=None, orchestrator_languages=["vi", "en-US"]).orchestrator_languages == ["vi", "en-US"]


def test_orchestrator_languages_still_rejects_other_languages():
    with pytest.raises(ValueError, match="orchestrator_languages"):
        Settings(_env_file=None, orchestrator_languages=["vi", "fr"])
