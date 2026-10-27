"""vLLM provider — pass-through of today's construction args, no extras.

Every asymmetry of the pre-factory sites is preserved verbatim: the REST
chat clients pass ``api_key=... or None`` (None → SDK env fallback), the
raw AsyncOpenAI site passes the key raw, and the LiveKit LLM takes the key
raw plus the NOT_GIVEN base_url sentinel.
"""

from agent_framework.openai import OpenAIChatCompletionClient
from livekit.agents.types import NOT_GIVEN
from livekit.plugins import openai
from openai import AsyncOpenAI

from app.infra.llm.providers.base import ProviderSpec


class VLLMProviderSpec(ProviderSpec):
    provider_id = "vllm"

    def chat_client(self, purpose: str) -> OpenAIChatCompletionClient:
        return OpenAIChatCompletionClient(
            model=self.resolve_model_id(purpose),
            api_key=self.settings.openai_api_key or None,
            base_url=self.settings.openai_base_url or None,
        )

    def raw_async_client(self, purpose: str) -> AsyncOpenAI:
        # purpose is unused here — the uniform ProviderSpec signature keeps
        # specs free to vary construction per purpose (glm-api currently
        # keeps vllm's shape).
        return AsyncOpenAI(
            api_key=self.settings.openai_api_key,
            base_url=self.settings.openai_base_url or None,
        )

    def livekit_llm(self) -> openai.LLM:
        # temperature + max_completion_tokens keep each spoken turn short and
        # paced (a hard ceiling against the model monologuing). Brevity is
        # also enforced in the system prompt; this is the safety cap.
        return openai.LLM(
            model=self.settings.openai_model,
            api_key=self.settings.openai_api_key,
            base_url=self.settings.openai_base_url or NOT_GIVEN,
            temperature=self.settings.interview_temperature,
            max_completion_tokens=self.settings.interview_max_tokens,
        )
