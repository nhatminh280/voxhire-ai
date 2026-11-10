"""ClickHouse log service.

Two write paths (both fire-and-forget — never raise into callers):
  - log_system_event()        → system_event_logs
  - log_testcase_execution()  → testcase_execution_logs
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from app.databases.clickhouse import get_client

logger = logging.getLogger(__name__)


def _now_utc() -> datetime:
    return datetime.now(tz=timezone.utc)


def _to_json(value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"


# ── System event logs ──────────────────────────────────────────────────────


def log_system_event(
    *,
    event_type: str,
    message: str,
    service: str = "backend",
    level: str = "info",
    interview_id: str | uuid.UUID | None = None,
    event_data: dict[str, Any] | None = None,
    user_id: str = "",
    request_id: str = "",
    duration_ms: int = 0,
) -> None:
    """Append a system event to ClickHouse.

    service: 'backend' | 'ai-services' | 'frontend'
    level:   'debug' | 'info' | 'warning' | 'error' | 'critical'
    """
    try:
        client = get_client()
        client.insert(
            "system_event_logs",
            [[
                str(interview_id) if interview_id else "00000000-0000-0000-0000-000000000000",
                _now_utc(),
                service,
                level,
                event_type,
                message,
                _to_json(event_data),
                user_id,
                request_id,
                duration_ms,
            ]],
            column_names=[
                "interview_id", "timestamp", "service", "level", "event_type",
                "message", "event_data", "user_id", "request_id", "duration_ms",
            ],
        )
    except Exception as exc:
        logger.warning("log_system_event failed: %s", exc)


# ── Test-case execution logs ───────────────────────────────────────────────


def log_testcase_execution(
    *,
    interview_id: str | uuid.UUID,
    submission_id: str | uuid.UUID,
    testcase_id: str,
    language: str,
    input: str,
    expected_output: str,
    actual_output: str,
    status: str,
    execution_time_ms: int = 0,
    memory_bytes: int = 0,
    error_message: str = "",
) -> None:
    """Append one test-case run result to ClickHouse.

    status: 'passed' | 'failed' | 'error' | 'timeout'
    """
    try:
        client = get_client()
        client.insert(
            "testcase_execution_logs",
            [[
                str(interview_id),
                str(submission_id),
                testcase_id,
                _now_utc(),
                language,
                input,
                expected_output,
                actual_output,
                status,
                execution_time_ms,
                memory_bytes,
                error_message,
            ]],
            column_names=[
                "interview_id", "submission_id", "testcase_id", "timestamp",
                "language", "input", "expected_output", "actual_output",
                "status", "execution_time_ms", "memory_bytes", "error_message",
            ],
        )
    except Exception as exc:
        logger.warning("log_testcase_execution failed: %s", exc)
