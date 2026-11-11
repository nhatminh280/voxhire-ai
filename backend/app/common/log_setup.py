"""VoxHire's single log format: one JSON object per line on stdout.

Every VoxHire service (backend, ai-services, orchestrator, interview-agent,
tts-vi) logs through this module, so a collector parses one shape:

    {"timestamp": "2026-11-11T08:44:07.123+07:00", "level": "INFO",
     "service": "backend", "name": "app.api.interviews.session",
     "message": "Candidate joined", "interview_id": "6f1c...", ...}

- timestamp  ISO 8601 with the container's offset (TZ env)
- level      DEBUG | INFO | WARNING | ERROR | CRITICAL
- service    which VoxHire service wrote it
- name       the Python logger (module) inside that service
- message    one human-readable sentence
- interview_id  when the line belongs to one interview (request path, or
                the interview the worker is running)
- exc_info   the traceback, when an exception was logged
- any `extra={...}` fields, flattened (e.g. http_method/http_path/
  http_status/client on access lines)

Access lines: uvicorn's access log becomes `"GET /api/v1/... 200"` with the
fields above, the query string is dropped (candidate links carry a token in
?t=), health probes are not logged, and 4xx/5xx raise the level to
WARNING/ERROR.

Copies of this file live in backend/app/common/, ai-services/app/ and
tts-vi/ (separate images) — keep them identical; a test compares them.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
from datetime import datetime
from typing import Any

SERVICE = os.getenv("SERVICE_NAME", "voxhire")

# The interview the current request / job belongs to (set by the middleware
# below, or by the interview worker for its job).
interview_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "interview_id", default=None
)

_HEALTH_PATHS = frozenset({"/health", "/api/v1/health", "/healthz"})
_ID_IN_PATH = re.compile(
    r"/(?:interviews|sessions|candidate)/([0-9a-fA-F]{8}-[0-9a-fA-F-]{27})"
)
_RESERVED = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None))
) | {"message", "asctime", "taskName", "service", "interview_id",
     "color_message"}  # uvicorn's ANSI-coloured duplicate of message
_RENAMED = {"uvicorn.error": "uvicorn"}  # its INFO lines are not errors


class JsonFormatter(logging.Formatter):
    """Render a LogRecord as one VoxHire JSON line."""

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        exc = None
        if record.exc_info:
            exc = self.formatException(record.exc_info)
        elif record.exc_text:
            exc = record.exc_text
            # a record forwarded from a worker sub-process arrives with the
            # traceback already appended to its message
            if message.endswith(exc):
                message = message[: -len(exc)].rstrip()
        out: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created)
            .astimezone()
            .isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": getattr(record, "service", None)
            or getattr(record, "_ctx_service", None)
            or SERVICE,
            "name": _RENAMED.get(record.name, record.name),
            "message": message,
        }
        interview_id = getattr(record, "interview_id", None) or getattr(
            record, "_ctx_interview_id", None
        )
        if interview_id:
            out["interview_id"] = str(interview_id)
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_") and key not in out:
                out[key] = value
        if exc:
            out["exc_info"] = exc
        if record.stack_info:
            out["stack_info"] = self.formatStack(record.stack_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def _install_record_factory() -> None:
    """Stamp service + interview_id on every record AT CREATION, so they
    survive a hop to another process (the LiveKit worker pickles records
    from its job processes to the main one). They go in private ``_ctx_*``
    attributes: a public one would make ``extra={"interview_id": ...}``
    raise (logging refuses to overwrite a record attribute)."""
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_voxhire", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        record._ctx_service = SERVICE
        record._ctx_interview_id = interview_id_var.get()
        return record

    factory._voxhire = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)


class _AccessLog(logging.Filter):
    """uvicorn.access → structured fields; health probes dropped."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            client, method, full_path, _version, status = record.args  # type: ignore[misc]
        except (TypeError, ValueError):
            return True
        path = str(full_path).split("?", 1)[0]
        if path in _HEALTH_PATHS:
            return False
        status = int(status)
        record.msg, record.args = "%s %s %s", (method, path, status)
        record.http_method, record.http_path, record.http_status = method, path, status
        record.client = client
        if not getattr(record, "_ctx_interview_id", None):
            match = _ID_IN_PATH.search(path)
            if match:
                record._ctx_interview_id = match.group(1)
        if status >= 500:
            record.levelno, record.levelname = logging.ERROR, "ERROR"
        elif status >= 400:
            record.levelno, record.levelname = logging.WARNING, "WARNING"
        return True


def set_service(service: str) -> None:
    """Name the service and stamp records, without touching handlers (for
    processes whose handler someone else installs, e.g. the LiveKit CLI)."""
    global SERVICE
    SERVICE = service
    _install_record_factory()


def configure_logging(service: str) -> None:
    """Route every logger of this process to stdout in the VoxHire format.

    Call once at import of the app (after uvicorn's own logging setup — the
    uvicorn CLI configures logging before it imports the app; when starting
    uvicorn from code, pass ``log_config=None``). Level: LOG_LEVEL (INFO).
    """
    set_service(service)
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
        lg.setLevel(level)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _AccessLog) for f in access.filters):
        access.addFilter(_AccessLog())
    if level != "DEBUG":
        for noisy in ("httpx", "httpcore", "urllib3", "botocore", "s3transfer",
                      "asyncio", "multipart", "watchfiles", "sse_starlette",
                      "openai", "hpack"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.captureWarnings(True)


class InterviewContextMiddleware:
    """ASGI middleware: a request on /interviews/{id}/... (or /sessions/{id})
    tags every log line it causes with that interview_id."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") in ("http", "websocket"):
            match = _ID_IN_PATH.search(scope.get("path", ""))
            if match:
                token = interview_id_var.set(match.group(1))
                try:
                    await self.app(scope, receive, send)
                finally:
                    interview_id_var.reset(token)
                return
        await self.app(scope, receive, send)
