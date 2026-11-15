"""Alembic migrations against a REAL Postgres (task 1.2).

- A fresh database is built by the revisions and matches the models (no drift).
- A pre-Alembic database (tables, no alembic_version) is adopted: the legacy
  ALTERs fill missing columns, it is stamped at the baseline, nothing is lost.
- A pre-Alembic database missing a baseline table is refused.

Requires TEST_DATABASE_URL (same gate as every DB-bound backend test); runs in
its own scratch database ``<name>_migrations`` so it never touches the shared
test schema.
"""

import os

import pytest
import pytest_asyncio
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")
if not TEST_DB_URL:
    pytest.skip(
        "TEST_DATABASE_URL not set — migration tests need a real Postgres",
        allow_module_level=True,
    )

from app.databases.session import Base, _migrate
from app.models import activity_log, conversation_log, interview, user  # noqa: F401

_BASE, _NAME = TEST_DB_URL.rsplit("/", 1)
SCRATCH_URL = f"{_BASE}/{_NAME}_migrations"


@pytest_asyncio.fixture
async def engine():
    admin = create_async_engine(f"{_BASE}/postgres", isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{_NAME}_migrations" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{_NAME}_migrations"'))
    except (OSError, SQLAlchemyError):
        pytest.skip("PostgreSQL not reachable for migration tests")
    finally:
        await admin.dispose()
    eng = create_async_engine(SCRATCH_URL)
    try:
        yield eng
    finally:
        await eng.dispose()


def _drift(connection) -> list:
    return compare_metadata(MigrationContext.configure(connection), Base.metadata)


def _version(connection) -> str | None:
    return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()


async def test_fresh_database_is_built_by_the_revisions(engine):
    async with engine.begin() as conn:
        await conn.run_sync(_migrate)
    async with engine.connect() as conn:
        assert await conn.run_sync(_version) == "0001"
        assert await conn.run_sync(_drift) == []


async def test_second_boot_is_a_no_op(engine):
    for _ in range(2):
        async with engine.begin() as conn:
            await conn.run_sync(_migrate)
    async with engine.connect() as conn:
        assert await conn.run_sync(_version) == "0001"


async def test_pre_alembic_database_is_adopted_without_data_loss(engine):
    # A database last booted by an older release: create_all, then lacking
    # columns that later init_db ALTERs added, with a row in it.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text(
            "ALTER TABLE interviews DROP COLUMN level, DROP COLUMN config, "
            "DROP COLUMN candidate_session_id, DROP COLUMN candidate_session_seen_at"
        ))
        await conn.execute(text(
            "INSERT INTO interviews (id, jd_text, language, status, coding_assistant_enabled) "
            "VALUES (gen_random_uuid(), 'JD', 'vi', 'COMPLETED', false)"
        ))

    async with engine.begin() as conn:
        await conn.run_sync(_migrate)

    async with engine.connect() as conn:
        assert await conn.run_sync(_version) == "0001"
        assert await conn.run_sync(_drift) == []
        assert await conn.scalar(text("SELECT count(*) FROM interviews WHERE jd_text = 'JD'")) == 1


async def test_pre_alembic_database_missing_a_table_is_refused(engine):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("DROP TABLE conversation_logs"))

    with pytest.raises(RuntimeError, match="conversation_logs"):
        async with engine.begin() as conn:
            await conn.run_sync(_migrate)

    async with engine.connect() as conn:  # the failed boot changed nothing
        assert not await conn.run_sync(lambda c: inspect(c).has_table("alembic_version"))
