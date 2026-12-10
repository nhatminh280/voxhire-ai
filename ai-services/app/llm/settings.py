"""Per-agent LLM settings, loaded from a TOML file (default configs/llm.toml)."""

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.llm.errors import LlmConfigError

# Gốc repo VoxHire (cạnh `configs/ai-services.yml`); trong image là `VOXHIRE_REPO_ROOT=/app`.
_REPO_ROOT = Path(os.environ.get("VOXHIRE_REPO_ROOT", Path(__file__).resolve().parents[3]))
DEFAULT_CONFIG_PATH = _REPO_ROOT / "configs" / "llm.toml"
CONFIG_ENV_VAR = "LLM_CONFIG"


class Price(BaseModel):
    """Upper-bound price of a model, USD per 1M tokens."""

    model_config = ConfigDict(extra="forbid")

    input_per_m: float = Field(ge=0)
    output_per_m: float = Field(ge=0)


class AgentLlmSettings(BaseModel):
    """Everything needed to call the model of one agent."""

    model_config = ConfigDict(extra="forbid")

    base_url: str
    api_key_env: str  # name of the env var holding the key, never the key
    model: str
    temperature: float = 0.3
    max_tokens: int = 512
    timeout_s: float = 30.0
    # No content token this long after sending -> LlmTimeout ("first token").
    first_token_timeout_s: float | None = Field(default=None, gt=0)
    json_mode: Literal["schema", "object"] = "schema"
    extra_body: dict[str, Any] = Field(default_factory=dict)


class LlmSettings(BaseModel):
    """All agents' settings plus run-wide price table, budget and logging."""

    model_config = ConfigDict(extra="forbid")

    agents: dict[str, AgentLlmSettings]
    prices: dict[str, Price]
    budget_usd: float = 5.0
    log_path: str = "logs/llm-calls.jsonl"
    # Prompts and answers carry candidate CVs and answers: off unless a local
    # LLM_CONFIG turns it on.
    log_content: bool = False
    log_max_bytes: int = 20_000_000  # rotate the call log past this size
    log_backups: int = 2

    def for_agent(self, agent: str) -> AgentLlmSettings:
        """Return the settings of `agent`; unknown agent is a config error."""
        try:
            return self.agents[agent]
        except KeyError:
            known = ", ".join(sorted(self.agents)) or "(none)"
            raise LlmConfigError(
                f"Unknown agent {agent!r}; configured agents: {known}"
            ) from None


_TOP_SECTIONS = {"defaults", "agents", "prices", "run"}


def _check_keys(
    where: str, given: Mapping[str, Any], allowed: set[str], path: Path
) -> None:
    """Raise LlmConfigError naming every key of `given` not in `allowed`."""
    bad = sorted(set(given) - allowed)
    if bad:
        raise LlmConfigError(
            f"Unknown key(s) {', '.join(map(repr, bad))} in {where} of "
            f"{path}; allowed: {', '.join(sorted(allowed))}"
        )


def _reject_unknown_keys(raw: Mapping[str, Any], path: Path) -> None:
    """A typo must fail loudly instead of silently using a default."""
    _check_keys("top level", raw, _TOP_SECTIONS, path)
    agent_keys = set(AgentLlmSettings.model_fields)
    _check_keys("[defaults]", raw.get("defaults", {}), agent_keys, path)
    for name, section in raw.get("agents", {}).items():
        _check_keys(f"[agents.{name}]", section, agent_keys, path)
    run_keys = set(LlmSettings.model_fields) - {"agents", "prices"}
    _check_keys("[run]", raw.get("run", {}), run_keys, path)
    for model, section in raw.get("prices", {}).items():
        _check_keys(
            f"[prices.{model!r}]", section, set(Price.model_fields), path
        )


def load_settings(path: str | Path | None = None) -> LlmSettings:
    """Load and validate settings.

    Path order: argument, then env var LLM_CONFIG, then configs/llm.toml.
    Every agent's model must have a price, otherwise LlmConfigError.
    """
    resolved = Path(
        path or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH
    )
    try:
        with resolved.open("rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise LlmConfigError(f"LLM config file not found: {resolved}") from None
    except tomllib.TOMLDecodeError as e:
        raise LlmConfigError(f"Invalid TOML in {resolved}: {e}") from e

    _reject_unknown_keys(raw, resolved)
    defaults = raw.get("defaults", {})
    agents_raw = raw.get("agents", {})
    try:
        settings = LlmSettings(
            # Agent section overrides [defaults] key by key.
            agents={
                name: {**defaults, **section}
                for name, section in agents_raw.items()
            },
            prices=raw.get("prices", {}),
            **raw.get("run", {}),
        )
    except ValidationError as e:
        raise LlmConfigError(f"Invalid LLM config {resolved}: {e}") from e

    for name, agent in settings.agents.items():
        if agent.model not in settings.prices:
            raise LlmConfigError(
                f"No price for model {agent.model!r} (agent {name!r}); "
                f"add [prices.\"{agent.model}\"] to {resolved}"
            )
    return settings
