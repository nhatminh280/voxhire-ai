"""Provider specs — one class per LLM provider, selected by settings.

The registry is the second fail-fast layer: the Settings validator accepts
the known provider ids (vllm | glm-api | mock), and this registry rejects
valid-but-unimplemented ones until their phase lands (mock in P4).
"""

from app.config import Settings
from app.infra.llm.providers.base import LLMProviderError, ProviderSpec
from app.infra.llm.providers.glm_api import GLMApiProviderSpec
from app.infra.llm.providers.vllm import VLLMProviderSpec

PROVIDER_REGISTRY: dict[str, type[ProviderSpec]] = {
    "vllm": VLLMProviderSpec,
    "glm-api": GLMApiProviderSpec,
    # P4: "mock": MockProviderSpec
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
