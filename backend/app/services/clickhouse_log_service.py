import json
import logging
from uuid import UUID

from app.databases.clickhouse import get_client

logger = logging.getLogger(__name__)


def log_system_event(
    event_type: str,
    message: str = "",
    *,
    level: str = "info",
    service: str = "backend",
    interview_id: UUID | str | None = None,
    event_data: dict | None = None,
    duration_ms: int = 0,
    request_id: str = "",
    user_id: str = "",
) -> None:
    """Insert one row into system_event_logs. Never raises — logging must not
    break the request flow if ClickHouse is down."""
    try:
        client = get_client()
        client.insert(
            "system_event_logs",
            [[
                str(interview_id) if interview_id else None,
                service,
                level,
                event_type,
                message,
                json.dumps(event_data or {}, ensure_ascii=False),
                user_id,
                request_id,
                int(duration_ms),
            ]],
            column_names=[
                "interview_id", "service", "level", "event_type", "message",
                "event_data", "user_id", "request_id", "duration_ms",
            ],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ClickHouse system_event_logs insert skipped: %s", exc)


def log_testcase_execution(
    interview_id: UUID | str,
    submission_id: UUID | str,
    *,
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
    """Insert one row into testcase_execution_logs. Never raises."""
    try:
        client = get_client()
        client.insert(
            "testcase_execution_logs",
            [[
                str(interview_id),
                str(submission_id),
                testcase_id,
                language,
                input,
                expected_output,
                actual_output,
                status,
                int(execution_time_ms),
                int(memory_bytes),
                error_message,
            ]],
            column_names=[
                "interview_id", "submission_id", "testcase_id", "language",
                "input", "expected_output", "actual_output", "status",
                "execution_time_ms", "memory_bytes", "error_message",
            ],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ClickHouse testcase_execution_logs insert skipped: %s", exc)
