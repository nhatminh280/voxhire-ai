"""Tracing of the AI layer to Langfuse over OTLP.

Two things are traced, both grouped under one trace per interview (the trace id is derived from ``interview_id``, so the
LLM calls of every agent and the events the Orchestrator applies land in the same Langfuse session):

- every LLM call (`record_llm_call`, fed by `CallLogger.write`): agent, model, tokens, cost, TTFT, errors;
- every event the Orchestrator applies (`record_event`, fed by `SessionStore.send`): the event type and its sender, the
  state after it, the kind of the actions it produced, and the job id when an agent's result comes back as an event.

Nothing here carries candidate text: events are recorded by type only, and an LLM call carries its prompt and answer
only when the LLM call log keeps them too (``log_content``). Off unless ``TRACING_ENABLED``; every function is a no-op
then, and none can raise into the caller.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.contracts import LlmCallLog

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_tracer: Any = None
_provider: Any = None
_tried = False


def _ids(interview_id: str) -> tuple[int, int]:
    """Stable (trace id, parent span id) of an interview: its calls and events share one trace."""
    digest = hashlib.sha256(interview_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:16], "big") or 1, int.from_bytes(digest[16:24], "big") or 1


def configure(exporter: Any = None) -> bool:
    """Build the tracer once. ``exporter`` replaces the Langfuse one (tests). Returns whether tracing is on."""
    global _tracer, _provider, _tried
    with _lock:
        if _tried:
            return _tracer is not None
        _tried = True
        from app.config import settings

        if exporter is None and not settings.tracing_enabled:
            return False
        try:
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

            if exporter is None:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                token = base64.b64encode(
                    f"{settings.tracing_public_key}:{settings.tracing_secret_key}".encode()
                ).decode()
                exporter = OTLPSpanExporter(
                    endpoint=settings.tracing_endpoint, headers={"Authorization": f"Basic {token}", "x-langfuse-ingestion-version": "4"}
                )
                processor = BatchSpanProcessor(exporter)
            else:
                processor = SimpleSpanProcessor(exporter)
            # Own provider: it must not replace the global one other instrumentation (agent_framework) may use.
            _provider = TracerProvider(resource=Resource.create({"service.name": "voxhire-ai-services"}))
            _provider.add_span_processor(processor)
            _tracer = _provider.get_tracer("voxhire.ai")
        except Exception as exc:  # noqa: BLE001 - tracing must never stop the service
            logger.warning("tracing disabled, setup failed: %s", type(exc).__name__)
            _tracer = None
        return _tracer is not None


def reset() -> None:
    """Forget the tracer (tests)."""
    global _tracer, _provider, _tried
    with _lock:
        if _provider is not None:
            try:
                _provider.shutdown()
            except Exception:  # noqa: BLE001
                pass
        _tracer = _provider = None
        _tried = False


def flush() -> None:
    """Send what is buffered (tests, shutdown)."""
    if _provider is not None:
        try:
            _provider.force_flush()
        except Exception:  # noqa: BLE001
            pass


def _enabled() -> bool:
    return _tracer is not None if _tried else configure()


def _span(name: str, interview_id: str, start_s: float, end_s: float, attrs: dict[str, Any], *, error: str | None = None) -> None:
    from opentelemetry import trace
    from opentelemetry.trace import NonRecordingSpan, SpanContext, Status, StatusCode, TraceFlags

    trace_id, parent_id = _ids(interview_id)
    parent = NonRecordingSpan(SpanContext(trace_id, parent_id, is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED)))
    ctx = trace.set_span_in_context(parent)
    base = {"langfuse.session.id": interview_id, "langfuse.trace.name": f"interview {interview_id}"}
    span = _tracer.start_span(name, context=ctx, start_time=int(start_s * 1e9), attributes={**base, **attrs})
    if error is not None:
        span.set_status(Status(StatusCode.ERROR, error))
    span.end(end_time=int(end_s * 1e9))


def _meta(prefix: str, values: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in values.items():
        if value is None:
            continue
        out[f"{prefix}{key}"] = value if isinstance(value, (str, int, float, bool)) else json.dumps(value, ensure_ascii=False)
    return out


def record_llm_call(entry: "LlmCallLog") -> None:
    """One LLM call as a Langfuse generation. Prompt and answer are present only if `entry` still carries them."""
    if not entry.interview_id or not _enabled():
        return
    try:
        end = entry.ts
        attrs: dict[str, Any] = {
            "langfuse.observation.type": "generation",
            "langfuse.observation.model.name": entry.model,
        }
        usage = {k: v for k, v in (("input", entry.input_tokens), ("output", entry.output_tokens)) if v is not None}
        if usage:
            attrs["langfuse.observation.usage_details"] = json.dumps(usage)
        if entry.cost_usd is not None:
            attrs["langfuse.observation.cost_details"] = json.dumps({"total": entry.cost_usd})
        if entry.ttft_s is not None:
            attrs["langfuse.observation.completion_start_time"] = datetime.fromtimestamp(
                end - entry.total_s + entry.ttft_s, tz=timezone.utc
            ).isoformat()
        if entry.request_messages is not None:
            attrs["langfuse.observation.input"] = json.dumps(entry.request_messages, ensure_ascii=False)
        if entry.response_text is not None:
            attrs["langfuse.observation.output"] = entry.response_text
        if not entry.ok:
            attrs["langfuse.observation.level"] = "ERROR"
            attrs["langfuse.observation.status_message"] = entry.error_type or "error"
        attrs.update(_meta("langfuse.observation.metadata.", {
            "agent": entry.agent, "result_type": entry.result_type, "provider": entry.provider,
            "call_id": entry.call_id, "ttft_s": entry.ttft_s, "total_s": entry.total_s,
            "cost_source": entry.cost_source, "ok": entry.ok, "error_type": entry.error_type,
        }))
        _span(entry.agent, entry.interview_id, end - entry.total_s, end, attrs,
              error=None if entry.ok else (entry.error_type or "error"))
    except Exception as exc:  # noqa: BLE001
        logger.debug("tracing: LLM call not recorded: %s", type(exc).__name__)


def record_event(interview_id: str, event: dict, caller: str | None, start_s: float, end_s: float, *,
                 view: Any = None, error: str | None = None) -> None:
    """One event applied by the Orchestrator. By type only: no candidate text, code or transcript."""
    if not _enabled():
        return
    try:
        etype = str(event.get("type", "?"))
        actions = [next(iter(a)) for a in (getattr(view, "actions", None) or []) if a]
        meta: dict[str, Any] = {
            "event": etype, "caller": caller or "backend", "job_id": event.get("job_id"),
            "event_id": event.get("event_id"),
        }
        if view is not None:
            meta.update({
                "state": view.state, "actions": actions or None, "rejected": list(view.rejected) or None,
                "duplicate": view.duplicate or None, "queued": view.queued or None,
            })
        attrs: dict[str, Any] = {"langfuse.observation.type": "span"}
        attrs.update(_meta("langfuse.observation.metadata.", meta))
        if error is None and view is not None and view.rejected:
            attrs["langfuse.observation.level"] = "WARNING"
            attrs["langfuse.observation.status_message"] = "; ".join(view.rejected)[:200]
        if error is not None:
            attrs["langfuse.observation.level"] = "ERROR"
            attrs["langfuse.observation.status_message"] = error
        _span(f"event:{etype}", interview_id, start_s, end_s, attrs, error=error)
    except Exception as exc:  # noqa: BLE001
        logger.debug("tracing: event not recorded: %s", type(exc).__name__)
