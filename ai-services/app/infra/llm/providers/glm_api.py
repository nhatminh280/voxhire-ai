"""glm-api provider — the company GLM gateway's quirks as one spec.

Profile: .local/docs/llm-provider-profile.md (private). Two quirks drive
everything here:

1. glm-5.3 is FORCED-thinking: ``thinking: {"type": "disabled"}`` hard-fails
   upstream (400/1210). The official mitigation — ``thinking: {"type":
   "enabled"}`` + ``reasoning_effort: "low"`` — is this spec's default
   extras: reasoning stays shallow and ``content`` stays populated.
2. The answer can land in ``reasoning_content`` while ``content`` comes back
   empty (tool-call turns, budget exhaustion). Both response hooks surface
   it: the agent-framework ``response_parser`` (chat path) and
   ``postprocess_response`` (the raw code-review path). The voice path has
   NO hook — the LiveKit plugin parses only ``content``/tool calls and drops
   a reasoning-only delta silently — so quirk 2 is prevention-only there:
   the low reasoning effort keeps ``content`` populated. The tail case
   (thinking eats the whole ``max_tokens`` budget) degrades to silent dead
   air on the voice path; the spike's streaming probe must check for
   exactly that.

Extras ride on EVERY request through ``extra_body`` — a named kwarg of the
SDK ``create()`` on the chat and raw paths, and a constructor param on the
LiveKit LLM on the voice path — so no call site changes and no httpx wrapper
is needed. ``max_tokens`` is additionally re-ridden inside ``extra_body``
because the official GLM API has no ``max_completion_tokens`` field:
agent-framework translates the ``max_tokens`` option to exactly that, and
the LiveKit plugin only ever sends ``max_completion_tokens`` — without this
the output cap would silently vanish against a z.ai-compatible gateway.
"""

from typing import Any, ClassVar

from agent_framework import Content
from agent_framework.openai import OpenAIChatCompletionClient
from livekit.agents.types import NOT_GIVEN
from livekit.plugins import openai
from openai import AsyncOpenAI
from openai.types.chat.chat_completion_chunk import ChoiceDelta

from app.infra.llm.providers.base import LLMProviderError, ProviderSpec


def _glm_reasoning_fallback(message: Any, contents: list[Content]) -> list[Content]:
    """``response_parser`` hook: surface ``reasoning_content`` when the model
    returned no speakable content.

    Streaming deltas opt out (a reasoning fragment would read as turn text);
    all five agent-framework purposes run non-streaming, so nothing is lost.
    Any default-parsed content (text, refusal, tool calls) passes through
    untouched.
    """
    if isinstance(message, ChoiceDelta):
        return contents
    if contents:
        return contents
    reasoning = (getattr(message, "reasoning_content", None) or "").strip()
    if not reasoning:
        return contents
    return [Content.from_text(text=reasoning, raw_representation=message)]


class GLMApiProviderSpec(ProviderSpec):
    """glm-api — vllm's chat/raw construction shape plus the GLM quirks."""

    provider_id = "glm-api"

    # Spec-level defaults, NOT Settings defaults (settings.llm_request_extras
    # stays {} so the vllm path and main stay inert). Deploy overrides win per
    # top-level key; a default can be replaced but not removed.
    _DEFAULT_EXTRAS: ClassVar[dict[str, Any]] = {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
    }

    def request_extras(self) -> dict[str, Any]:
        return {**self._DEFAULT_EXTRAS, **self.settings.llm_request_extras}

    def chat_options(self, purpose: str) -> dict[str, Any]:
        opts = super().chat_options(purpose)  # keeps the unknown-purpose check
        # max_tokens re-ridden in extra_body: agent-framework translates the
        # top-level max_tokens option to max_completion_tokens, which the
        # official GLM API does not know — extra_body keys land at the body
        # top level and win, so the cap survives either way.
        opts["extra_body"] = {
            **self.request_extras(),
            "max_tokens": opts["max_tokens"],
        }
        return opts

    def postprocess_response(self, purpose: str, response: Any) -> Any:
        # Raw code-review path: the consumer re-reads
        # choices[0].message.content right after this call, so an in-place
        # rewrite is enough. Both fields empty = a broken turn (budget
        # exhaustion, gateway hiccup) — fail fast instead of analyzing "".
        msg = response.choices[0].message
        content = (msg.content or "").strip()
        reasoning = (getattr(msg, "reasoning_content", None) or "").strip()
        if content:
            return response
        if reasoning:
            msg.content = reasoning
            return response
        raise LLMProviderError(
            f"glm-api: model returned neither content nor reasoning_content "
            f"(purpose {purpose!r}, finish_reason "
            f"{getattr(response.choices[0], 'finish_reason', None)!r})"
        )

    def chat_client(self, purpose: str) -> OpenAIChatCompletionClient:
        return OpenAIChatCompletionClient(
            model=self.resolve_model_id(purpose),
            api_key=self.settings.openai_api_key or None,
            base_url=self.resolve_endpoint(),
            response_parser=_glm_reasoning_fallback,
        )

    def raw_async_client(self, purpose: str) -> AsyncOpenAI:
        # Same shape as vllm — the extras ride via the call site's
        # **get_chat_options splat, which now carries extra_body.
        return AsyncOpenAI(
            api_key=self.settings.openai_api_key,
            base_url=self.resolve_endpoint(),
        )

    def livekit_llm(self) -> openai.LLM:
        # vllm's shape plus extras. Model id and endpoint go through the
        # base resolvers (fail-fast, mock exempt) — the voice path used to
        # pass them raw, so an unset OPENAI_MODEL built a worker that only
        # failed per dispatched job. api_key goes through the NOT_GIVEN
        # sentinel rather than raw "": the plugin raises on an explicitly
        # given falsy key, so the sentinel hands an empty key to the SDK's
        # env fallback instead. max_tokens rides in extra_body because the
        # plugin only sends max_completion_tokens, which the official GLM
        # API does not know.
        #
        # Accepted limitation: this path has no response hook (the plugin
        # drops reasoning-only deltas before any app code sees them), so
        # quirk 2's fallback is prevention-only — effort "low" keeps
        # content populated. A budget-exhausted turn (thinking eats
        # max_tokens, finish_reason "length") surfaces as silent dead air
        # instead of the fail-fast the other two paths give. See the module
        # docstring and the spike's streaming probe.
        return openai.LLM(
            model=self.resolve_voice_model_id(),
            api_key=self.settings.openai_api_key or NOT_GIVEN,
            base_url=self.resolve_endpoint(),
            temperature=self.settings.interview_temperature,
            max_completion_tokens=self.settings.interview_max_tokens,
            extra_body={
                **self.request_extras(),
                "max_tokens": self.settings.interview_max_tokens,
            },
        )
