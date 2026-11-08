"""ProviderSpec — the base recipe every LLM provider implements.

Model-id resolution is THE env seam of the refactor (plan decision D1):
per-purpose env overrides first, then today's settings chain (verbatim, so
main keeps reading model ids from configs/ai-services.yml), then the
LLM_MODEL default, then fail-fast for non-mock providers.
"""

import os
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

from agent_framework.openai import OpenAIChatCompletionClient
from livekit.plugins import openai
from openai import AsyncOpenAI

from app.config import Settings

PURPOSES = (
    "planning",
    "analyst",
    "assignment",
    "coding_assistant",
    "inspector",
    "code_review",
    "hr_assist",
)


class LLMProviderError(ValueError):
    """Unknown provider/purpose, or a non-mock provider with no model id
    or endpoint."""


# purpose -> TODAY's model expression, verbatim (legacy chain preserved)
_LEGACY_MODEL_CHAINS: dict[str, Callable[[Settings], str]] = {
    "planning": lambda s: s.planning_model,
    "analyst": lambda s: s.planning_analyst_model or s.planning_model,
    "assignment": lambda s: s.assignment_model,
    "coding_assistant": lambda s: s.coding_assistant_model or s.planning_model,
    "inspector": lambda s: s.inspector_model or s.planning_model,
    "code_review": lambda s: s.openai_model or s.assignment_model,
    # HR live-question polishing: short, latency-sensitive, same model as the
    # in-editor assistant.
    "hr_assist": lambda s: s.coding_assistant_model or s.planning_model,
}

# purpose -> TODAY's run options, verbatim values (2 literals preserved:
# analyst temperature 0.1, code_review 0.3/512 — hardcoded today, no settings
# knobs)
_CHAT_OPTIONS: dict[str, Callable[[Settings], dict[str, Any]]] = {
    "planning": lambda s: {
        "temperature": s.planning_temperature,
        "max_tokens": s.planning_max_tokens,
    },
    "analyst": lambda s: {
        "temperature": 0.1,
        "max_tokens": s.planning_analyst_max_tokens,
    },
    "assignment": lambda s: {
        "temperature": s.assignment_temperature,
        "max_tokens": s.assignment_max_tokens,
    },
    "coding_assistant": lambda s: {
        "temperature": s.coding_assistant_temperature,
        "max_tokens": s.coding_assistant_max_tokens,
    },
    "inspector": lambda s: {
        "temperature": s.inspector_temperature,
        "max_tokens": s.inspector_max_tokens,
    },
    "code_review": lambda s: {"temperature": 0.3, "max_tokens": 512},
    # one rewritten question as JSON; room for a gateway's forced thinking
    "hr_assist": lambda s: {"temperature": 0.2, "max_tokens": 1024},
}


class ProviderSpec(ABC):
    """One provider's client recipes. Holds only a Settings reference —
    stateless, cheap, constructed on demand (no client caching, no disposal)."""

    provider_id: str = ""  # set by each subclass

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ── model-id resolution (concrete in base; THE env seam) ──────────────
    def resolve_model_id(self, purpose: str) -> str:
        """LLM_<PURPOSE>_MODEL env > legacy settings chain > LLM_MODEL env
        > fail-fast (mock exempt). The legacy chain layer is what keeps main
        byte-identical: model ids come from configs/ai-services.yml today."""
        if purpose not in _LEGACY_MODEL_CHAINS:
            raise LLMProviderError(
                f"unknown LLM purpose {purpose!r}; expected one of {PURPOSES}"
            )
        override = os.environ.get(f"LLM_{purpose.upper()}_MODEL", "")
        if override:
            return override
        legacy = _LEGACY_MODEL_CHAINS[purpose](self.settings)
        if legacy:
            return legacy
        default = os.environ.get("LLM_MODEL", "")
        if default:
            return default
        if self.provider_id == "mock":
            return ""
        raise LLMProviderError(
            f"llm_provider {self.provider_id!r} has no model id for purpose "
            f"{purpose!r}: set LLM_{purpose.upper()}_MODEL, LLM_MODEL, or the "
            f"purpose's settings field (configs/ai-services.yml)"
        )

    def resolve_endpoint(self) -> str:
        """The OpenAI-compatible endpoint: the settings field, then a live
        OPENAI_BASE_URL env read, > fail-fast (mock exempt).

        The live env read mirrors resolve_model_id's seam semantics (D1):
        env pins must work at call time, even against a settings object
        constructed earlier — e.g. a test monkeypatching env after import,
        against the module-level singleton.

        Without this guard a misconfigured non-mock provider falls through
        to the SDK's default https://api.openai.com/v1 — an opaque 401 that
        also ships the gateway key and the CV/JD payload to the wrong host.
        """
        url = (self.settings.openai_base_url or "").strip()
        if not url:
            url = os.environ.get("OPENAI_BASE_URL", "").strip()
        if url:
            return url
        if self.provider_id == "mock":
            return ""
        raise LLMProviderError(
            f"llm_provider {self.provider_id!r} has no endpoint: set "
            f"OPENAI_BASE_URL in the environment or openai_base_url in "
            f"configs/ai-services.yml"
        )

    def resolve_voice_model_id(self) -> str:
        """The voice worker's model id — the livekit path bypasses the
        purpose chain, so it gets its own resolution: the settings field,
        then live OPENAI_MODEL env > LLM_MODEL env > fail-fast (mock
        exempt), mirroring resolve_model_id's tail (v0's compose pinned
        OPENAI_MODEL from LLM_MODEL, hence that fallback; the live env
        reads match the D1 seam semantics)."""
        model = (self.settings.openai_model or "").strip()
        if not model:
            model = os.environ.get("OPENAI_MODEL", "").strip()
        if model:
            return model
        default = os.environ.get("LLM_MODEL", "")
        if default:
            return default
        if self.provider_id == "mock":
            return ""
        raise LLMProviderError(
            f"llm_provider {self.provider_id!r} has no model id for the "
            f"voice worker: set OPENAI_MODEL (or LLM_MODEL) in the "
            f"environment or openai_model in configs/ai-services.yml"
        )

    # ── per-purpose run options (concrete in base; providers may override) ─
    def chat_options(self, purpose: str) -> dict[str, Any]:
        if purpose not in _CHAT_OPTIONS:
            raise LLMProviderError(
                f"unknown LLM purpose {purpose!r}; expected one of {PURPOSES}"
            )
        return _CHAT_OPTIONS[purpose](self.settings)

    # ── extras + response post-process (seam surface; vllm no-ops both) ───
    def request_extras(self) -> dict[str, Any]:
        return dict(self.settings.llm_request_extras)

    def postprocess_response(self, purpose: str, response: Any) -> Any:
        return response  # identity in P2; glm-api (P3) overrides (e.g. strip reasoning)

    # ── canned agent runners (concrete in base; mock overrides in P4) ──────
    def agent_runner(
        self, agent: str
    ) -> Callable[[Any], Awaitable[Any]] | None:
        """Canned agent-output substitute; ``None`` = run the real agent.

        Only the mock provider serves runners: its REST routers ask the
        ACTIVE provider spec for a runner first and fall through to the real
        agent when the answer is ``None``. That keeps one dispatch mechanism
        through the same registry as every LLM client (no per-router mock
        branches); real providers answer ``None`` for every agent.
        """
        return None

    # ── client factories (abstract; per provider) ──────────────────────────
    @abstractmethod
    def chat_client(self, purpose: str) -> OpenAIChatCompletionClient: ...

    @abstractmethod
    def raw_async_client(self, purpose: str) -> AsyncOpenAI: ...

    @abstractmethod
    def livekit_llm(self) -> openai.LLM: ...
