"""Module-level factory accessors — the ONLY import surface for call sites.

All accessors build a fresh, stateless provider spec per call and delegate;
client lifetimes are therefore exactly what they were pre-factory
(per request / per attempt / per tool call / per room — never cached).
"""

from collections.abc import Awaitable, Callable
from typing import Any

from agent_framework.openai import OpenAIChatCompletionClient
from openai import AsyncOpenAI

from app.config import Settings
from app.config import settings as _default_settings
from app.infra.llm.providers import build_provider_spec
from app.infra.llm.providers.base import ProviderSpec


def get_provider(settings: Settings | None = None) -> ProviderSpec:
    return build_provider_spec(settings or _default_settings)


def get_model_id(purpose: str, settings: Settings | None = None) -> str:
    return get_provider(settings).resolve_model_id(purpose)


def get_chat_client(
    purpose: str, settings: Settings | None = None
) -> OpenAIChatCompletionClient:
    return get_provider(settings).chat_client(purpose)


def get_chat_options(purpose: str, settings: Settings | None = None) -> dict[str, Any]:
    return get_provider(settings).chat_options(purpose)


def get_raw_async_client(
    purpose: str, settings: Settings | None = None
) -> AsyncOpenAI:
    return get_provider(settings).raw_async_client(purpose)


def get_agent_runner(
    agent: str, settings: Settings | None = None
) -> Callable[[Any], Awaitable[Any]] | None:
    """Canned agent runner from the ACTIVE provider, or None = real agent.

    The single mock dispatch point (P4): the REST routers ask this before
    calling the real agent, so mock mode rides the same registry as every
    LLM client. Real providers answer None for every agent.
    """
    return get_provider(settings).agent_runner(agent)


def postprocess_response(
    purpose: str, response: Any, settings: Settings | None = None
) -> Any:
    return get_provider(settings).postprocess_response(purpose, response)
