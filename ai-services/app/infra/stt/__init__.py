import dataclasses
import logging
import time
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from livekit.agents import NOT_GIVEN, stt
from livekit.plugins import openai

from app.config import Settings

logger = logging.getLogger("interview-agent")

# The primary (a local GPU Whisper) answers a segment in well under a second; a request that takes longer than this is
# treated as failed and the same audio goes to the fallback. After a failure the primary is skipped for a while, so a
# dead or hung server costs one timeout, not one per segment.
PRIMARY_TIMEOUT_S = 8.0
PRIMARY_COOLDOWN_S = 30.0


class SttEndpoint(NamedTuple):
    """Where a session's STT requests go, and their language."""

    language: str
    base_url: str
    api_key: str
    model: str


def stt_endpoint(settings: Settings, language: str | None = None) -> SttEndpoint:
    """The STT endpoint for the session language (falls back to settings).

    Vietnamese sessions use a dedicated model/endpoint (stt_vi_*); all other
    languages use the default English STT config (stt_*).
    """
    lang = (language or settings.language or "en").lower()
    if lang == "vi":
        return SttEndpoint(lang, settings.stt_vi_base_url, settings.stt_vi_api_key or "local", settings.stt_vi_model)
    return SttEndpoint(lang, settings.stt_base_url, settings.stt_api_key or "local", settings.stt_model)


def stt_fallback_endpoint(settings: Settings, language: str | None = None) -> SttEndpoint | None:
    """The failover endpoint for the session language (stt_vi_fallback_* / stt_fallback_*), or None when not set."""
    lang = (language or settings.language or "en").lower()
    if lang == "vi":
        url, key, model = settings.stt_vi_fallback_base_url, settings.stt_vi_fallback_api_key, settings.stt_vi_fallback_model
    else:
        url, key, model = settings.stt_fallback_base_url, settings.stt_fallback_api_key, settings.stt_fallback_model
    if not url:
        return None
    return SttEndpoint(lang, url, key or "local", model)


def endpoint_label(endpoint: SttEndpoint) -> str:
    """``host/model`` for logs and /health: never the key, never the path."""
    return f"{urlsplit(endpoint.base_url).netloc or endpoint.base_url}/{endpoint.model}"


def _plugin(endpoint: SttEndpoint) -> openai.STT:
    return openai.STT(
        language=endpoint.language,
        model=endpoint.model,
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
    )


class FailoverSTT(stt.STT):
    """Primary STT first; when a request fails, the same audio goes to the fallback.

    A non-streaming STT like the plugin it wraps, so every caller keeps wrapping it the same way (StreamAdapter, the
    session's VAD, ProbedSTT). Errors of the primary are absorbed here and logged; only a failure of the fallback reaches
    the caller. Anything not defined here (e.g. ``update_options``) is the primary's.
    """

    def __init__(self, primary: stt.STT, fallback: stt.STT, *, primary_name: str, fallback_name: str) -> None:
        super().__init__(capabilities=primary.capabilities)
        self._primary = primary
        self._fallback = fallback
        self._primary_name = primary_name
        self._fallback_name = fallback_name
        self._skip_primary_until = 0.0
        self.failovers = 0  # segments the fallback answered
        self._label = primary.label
        self._recognize_metrics_needed = False  # the inner STTs emit their own metrics
        primary.on("metrics_collected", self._forward_metrics)
        fallback.on("metrics_collected", self._forward_metrics)

    @property
    def model(self) -> str:
        return self._primary.model

    @property
    def provider(self) -> str:
        return self._primary.provider

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name in ("_primary", "_fallback"):
            raise AttributeError(name)
        return getattr(self._primary, name)

    def _forward_metrics(self, *args: Any, **kwargs: Any) -> None:
        self.emit("metrics_collected", *args, **kwargs)

    async def _recognize_impl(self, buffer, *, language=NOT_GIVEN, conn_options):
        if time.monotonic() >= self._skip_primary_until:
            fast = dataclasses.replace(conn_options, max_retry=0, timeout=min(conn_options.timeout, PRIMARY_TIMEOUT_S))
            try:
                return await self._primary.recognize(buffer, language=language, conn_options=fast)
            except Exception as exc:  # noqa: BLE001 - any failure of the primary means: try the fallback
                self._skip_primary_until = time.monotonic() + PRIMARY_COOLDOWN_S
                logger.warning(
                    "STT failover: %s failed (%s), using %s for the next %.0f s",
                    self._primary_name, type(exc).__name__, self._fallback_name, PRIMARY_COOLDOWN_S,
                )
        self.failovers += 1
        return await self._fallback.recognize(buffer, language=language, conn_options=conn_options)

    async def aclose(self) -> None:
        await self._primary.aclose()
        await self._fallback.aclose()


def build_stt(settings: Settings, language: str | None = None) -> stt.STT:
    """Build the STT plugin for the session language (see ``stt_endpoint``).

    With a failover endpoint set (``stt_fallback_*`` / ``stt_vi_fallback_*``) the result is a ``FailoverSTT``: the
    primary first, the failover when it fails. Logs which engine the session uses (issue #81), once per build.
    """
    endpoint = stt_endpoint(settings, language)
    primary = _plugin(endpoint)
    fallback_endpoint = stt_fallback_endpoint(settings, language)
    if fallback_endpoint is None:
        logger.info("STT (%s session): %s", endpoint.language, endpoint_label(endpoint))
        return primary
    logger.info(
        "STT (%s session): %s, failover %s",
        endpoint.language, endpoint_label(endpoint), endpoint_label(fallback_endpoint),
    )
    return FailoverSTT(
        primary,
        _plugin(fallback_endpoint),
        primary_name=endpoint_label(endpoint),
        fallback_name=endpoint_label(fallback_endpoint),
    )


def describe_stt(settings: Settings) -> dict[str, dict[str, str | None]]:
    """The configured STT engines per language (worker /health, issue #81)."""
    out: dict[str, dict[str, str | None]] = {}
    for lang in ("en", "vi"):
        fb = stt_fallback_endpoint(settings, lang)
        out[lang] = {"primary": endpoint_label(stt_endpoint(settings, lang)), "failover": endpoint_label(fb) if fb else None}
    return out
