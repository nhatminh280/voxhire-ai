"""Provider specs — one class per LLM provider, selected by settings.

The registry is the second fail-fast layer: the Settings validator accepts
the known provider ids (vllm | glm-api | mock) and every id is registered —
a mismatch between the two lists is a bug, not a pending phase.
"""

from app.config import Settings
from app.infra.llm.providers.base import LLMProviderError, ProviderSpec
from app.infra.llm.providers.glm_api import GLMApiProviderSpec
from app.infra.llm.providers.mock import MockProviderSpec
from app.infra.llm.providers.vllm import VLLMProviderSpec

PROVIDER_REGISTRY: dict[str, type[ProviderSpec]] = {
    "vllm": VLLMProviderSpec,
    "glm-api": GLMApiProviderSpec,
    "mock": MockProviderSpec,
}


def build_provider_spec(settings: Settings) -> ProviderSpec:
    try:
        spec_cls = PROVIDER_REGISTRY[settings.llm_provider]
    except KeyError:
        raise LLMProviderError(
            f"llm_provider {settings.llm_provider!r} is not implemented yet; "
            f"available: {sorted(PROVIDER_REGISTRY)}"
        ) from None
    return spec_cls(settings)
