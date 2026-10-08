"""ClickHouse client and table initialisation.

ClickHouse holds operational/metric logs (high-volume, time-series). Structured
conversation data (candidate/AI turns, prompts, tokens) lives in Postgres
instead — see app/models/conversation_log.py.

Log tables:
- system_event_logs  : service-level events + timings (interview duration, …)
- testcase_execution_logs : per-test-case results / runtime for coding runs
"""

import logging

import clickhouse_connect
from clickhouse_connect.driver.client import Client

from app.config import settings

logger = logging.getLogger(__name__)

_client: Client | None = None

_DDL_STATEMENTS = [
    # ── System event logs ──────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS system_event_logs (
        log_id       UUID            DEFAULT generateUUIDv4(),
        interview_id UUID,
        timestamp    DateTime64(3, 'UTC') DEFAULT now64(3),
        service      LowCardinality(String),   -- 'backend' | 'ai-services' | 'frontend'
        level        LowCardinality(String),   -- 'debug' | 'info' | 'warning' | 'error' | 'critical'
        event_type   String,
        message      String,
        event_data   String          DEFAULT '{}',
        user_id      String          DEFAULT '',
        request_id   String          DEFAULT '',
        duration_ms  UInt32          DEFAULT 0
    )
    ENGINE = MergeTree()
    PARTITION BY toYYYYMM(timestamp)
    ORDER BY (timestamp, service, level)
    TTL toDateTime(timestamp) + INTERVAL 6 MONTH
    SETTINGS index_granularity = 8192
    """,

    # ── Test-case execution logs ───────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS testcase_execution_logs (
        log_id          UUID        DEFAULT generateUUIDv4(),
        interview_id    UUID        NOT NULL,
        submission_id   UUID        NOT NULL,
        testcase_id     String,
        timestamp       DateTime64(3, 'UTC') DEFAULT now64(3),
        language        LowCardinality(String),
        input           String,
        expected_output String,
        actual_output   String,
        status          LowCardinality(String),   -- 'passed' | 'failed' | 'error' | 'timeout'
        execution_time_ms UInt32    DEFAULT 0,
        memory_bytes    UInt64      DEFAULT 0,
        error_message   String      DEFAULT ''
    )
    ENGINE = MergeTree()
    PARTITION BY toYYYYMM(timestamp)
    ORDER BY (interview_id, submission_id, timestamp)
    TTL toDateTime(timestamp) + INTERVAL 1 YEAR
    SETTINGS index_granularity = 8192
    """,
]


def get_client() -> Client:
    """Return the singleton ClickHouse client (call init_clickhouse first)."""
    if _client is None:
        raise RuntimeError("ClickHouse client not initialised — call init_clickhouse()")
    return _client


def init_clickhouse() -> None:
    """Connect to ClickHouse and create all log tables if they do not exist."""
    global _client

    _client = clickhouse_connect.get_client(
        host=settings.clickhouse_host,
        port=settings.clickhouse_port,
        username=settings.clickhouse_user,
        password=settings.clickhouse_password,
        database=settings.clickhouse_db,
        secure=settings.clickhouse_secure,
        connect_timeout=10,
        send_receive_timeout=30,
    )

    # Ensure the target database exists before running DDL inside it.
    _client.command(
        f"CREATE DATABASE IF NOT EXISTS `{settings.clickhouse_db}`"
    )

    for ddl in _DDL_STATEMENTS:
        _client.command(ddl)

    logger.info(
        "ClickHouse connected: %s:%s / db=%s",
        settings.clickhouse_host,
        settings.clickhouse_port,
        settings.clickhouse_db,
    )


def close_clickhouse() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None
