"""vLLM provider — pass-through of today's construction args, no extras.

Every asymmetry of the pre-factory sites is preserved verbatim: the REST
chat clients pass ``api_key=... or None`` (None → SDK env fallback), the
raw AsyncOpenAI site passes the key raw, and the LiveKit LLM takes the key
raw. Model ids and the endpoint go through the base fail-fast resolvers
(mock exempt) — on main the yml defaults always satisfy them, so the
guards only fire on a deliberately blanked config.
"""

from agent_framework.openai import OpenAIChatCompletionClient
from livekit.plugins import openai
from openai import AsyncOpenAI

from app.infra.llm.providers.base import ProviderSpec


class VLLMProviderSpec(ProviderSpec):
    provider_id = "vllm"

    def chat_client(self, purpose: str) -> OpenAIChatCompletionClient:
        return OpenAIChatCompletionClient(
            model=self.resolve_model_id(purpose),
            api_key=self.settings.openai_api_key or None,
            base_url=self.resolve_endpoint(),
        )

    def raw_async_client(self, purpose: str) -> AsyncOpenAI:
        # purpose is unused here — the uniform ProviderSpec signature keeps
        # specs free to vary construction per purpose (glm-api currently
        # keeps vllm's shape).
        return AsyncOpenAI(
            api_key=self.settings.openai_api_key,
            base_url=self.resolve_endpoint(),
        )

    def livekit_llm(self) -> openai.LLM:
        # temperature + max_completion_tokens keep each spoken turn short and
        # paced (a hard ceiling against the model monologuing). Brevity is
        # also enforced in the system prompt; this is the safety cap.
        return openai.LLM(
            model=self.resolve_voice_model_id(),
            api_key=self.settings.openai_api_key,
            base_url=self.resolve_endpoint(),
            temperature=self.settings.interview_temperature,
            max_completion_tokens=self.settings.interview_max_tokens,
        )
