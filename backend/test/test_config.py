"""Config consolidation tests — the single repo-root .env (refactor P6).

The backend used to layer ``.env.{DEPLOY_ENV}`` (``.env.dev``/``.env.prod``,
selected by the ``DEPLOY_ENV`` environment variable) over the yaml defaults.
It now reads exactly one repo-root ``.env``, same as ai-services; secrets
still beat the yaml source, and there is no deploy-env indirection left.
"""

from app.config import REPO_ROOT, Settings


def test_env_file_is_the_single_repo_root_dotenv():
    """The dotenv source is the repo-root .env, with no DEPLOY_ENV layering."""
    env_file = Settings.model_config["env_file"]
    assert env_file == str(REPO_ROOT / ".env")
    # The DEPLOY_ENV indirection is gone entirely.
    assert "DEPLOY_ENV" not in Settings.model_fields
    assert "deploy_env" not in Settings.model_fields


def test_settings_reads_dotenv_over_field_defaults(tmp_path, monkeypatch):
    """The dotenv source still loads: a scratch env file flips a field that
    would otherwise fall back to its yaml/field default."""
    scratch = tmp_path / ".env"
    scratch.write_text("CLICKHOUSE_DB=scratch_logs\n", encoding="utf-8")
    monkeypatch.delenv("CLICKHOUSE_DB", raising=False)
    s = Settings(_env_file=scratch)
    assert s.clickhouse_db == "scratch_logs"
