"""LLM adapter — the agent's "brain" over an OpenAI-compatible endpoint.

Swappable: changing provider/model is a config change, not a domain change.
Since P2 the REST agents, the raw code-review client, and this voice-worker
LLM all come from ONE provider definition (app/infra/llm/providers/).
"""

from livekit.plugins import openai

from app.config import Settings
from app.infra.llm.chat import (
    get_agent_runner,
    get_chat_client,
    get_chat_options,
    get_model_id,
    get_provider,
    get_raw_async_client,
    postprocess_response,
)
from app.infra.llm.providers.base import LLMProviderError


def build_llm(settings: Settings) -> openai.LLM:
    """Voice-worker LLM — delegates to the ONE provider spec (P2)."""
    return get_provider(settings).livekit_llm()
