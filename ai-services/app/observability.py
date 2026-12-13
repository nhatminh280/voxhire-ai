"""
Agent monitoring — OpenTelemetry export to the Arize Phoenix UI (local).

MAF (agent_framework) already instruments every LLM call, tool call and agent run
with OpenTelemetry. We only configure the providers + exporter so traces reach
Phoenix.

Usage:
  1. Run Phoenix locally (UI at http://localhost:6006):
       pip install arize-phoenix
       python -m phoenix.server.main serve
     or with docker:
       docker run -p 6006:6006 arizephoenix/phoenix:latest
  2. Set OTEL_ENABLED=true in .env, then start ai-services.
  3. Call POST /api/v1/bridge/suggest-questions → inspect the trace (LLM, tools, latency,
     tokens) in Phoenix.

Idempotent: calling it repeatedly configures only once.
"""

import logging

from app.config import settings

logger = logging.getLogger(__name__)

_CONFIGURED = False


def setup_observability() -> None:
    """Enable OpenTelemetry + ship traces to Phoenix when settings.otel_enabled.

    No-op when disabled or already configured — safe to call at startup.
    """
    global _CONFIGURED
    if _CONFIGURED or not settings.otel_enabled:
        return

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from agent_framework.observability import (
            configure_otel_providers,
            enable_instrumentation,
        )
    except ImportError as exc:  # missing dependency → warn, don't crash the app
        logger.warning("Observability deps missing, tracing disabled: %s", exc)
        return

    exporter = OTLPSpanExporter(endpoint=settings.otel_otlp_endpoint)
    configure_otel_providers(
        exporters=[exporter],
        enable_sensitive_data=settings.otel_sensitive,
        enable_console_exporters=settings.otel_console,
    )
    enable_instrumentation(enable_sensitive_data=settings.otel_sensitive)

    _CONFIGURED = True
    logger.info(
        "Observability ON → exporting traces to %s", settings.otel_otlp_endpoint
    )
