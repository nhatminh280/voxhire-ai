"""Alembic migrations against a REAL Postgres (task 1.2).

- A fresh database is built by the revisions and matches the models (no drift).
- A database at the baseline is upgraded in place to the latest revision.
- A pre-Alembic database (tables, no alembic_version) is refused untouched:
  its data is disposable, it is dropped and re-created instead.

Requires TEST_DATABASE_URL (same gate as every DB-bound backend test); runs in
its own scratch database ``<name>_migrations`` so it never touches the shared
test schema.
"""

import os

import pytest
import pytest_asyncio
from alembic import command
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

import app.models  # noqa: F401  (register every table)
from app.databases.session import Base, _alembic_config, _migrate

HEAD = "0002"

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
        assert await conn.run_sync(_version) == HEAD
        assert await conn.run_sync(_drift) == []


async def test_second_boot_is_a_no_op(engine):
    for _ in range(2):
        async with engine.begin() as conn:
            await conn.run_sync(_migrate)
    async with engine.connect() as conn:
        assert await conn.run_sync(_version) == HEAD


async def test_a_baseline_database_is_upgraded_in_place(engine):
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: command.upgrade(_alembic_config(c), "0001"))
    async with engine.connect() as conn:
        assert not await conn.run_sync(lambda c: inspect(c).has_table("answers"))
    async with engine.begin() as conn:
        await conn.run_sync(_migrate)
    async with engine.connect() as conn:
        assert await conn.run_sync(_version) == HEAD
        assert await conn.run_sync(_drift) == []


async def test_pre_alembic_database_is_refused_untouched(engine):
    # Built by the old create_all boot: tables, no alembic_version.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    with pytest.raises(RuntimeError, match="before Alembic"):
        async with engine.begin() as conn:
            await conn.run_sync(_migrate)

    async with engine.connect() as conn:
        assert not await conn.run_sync(lambda c: inspect(c).has_table("alembic_version"))


async def test_database_refuses_a_disallowed_type_mode_pair(engine):
    async with engine.begin() as conn:
        await conn.run_sync(_migrate)
        await conn.execute(text(
            "INSERT INTO interviews (id, jd_text, language, coding_assistant_enabled) "
            "VALUES ('00000000-0000-0000-0000-000000000001', 'JD', 'en', false)"
        ))
    insert = (
        "INSERT INTO interview_sessions (id, interview_id, \"order\", type, mode, status) "
        "VALUES (gen_random_uuid(), '00000000-0000-0000-0000-000000000001', :o, :t, :m, 'CREATED')"
    )
    async with engine.begin() as conn:
        await conn.execute(text(insert), {"o": 1, "t": "screening", "m": "ai_led"})
    with pytest.raises(SQLAlchemyError, match="ck_interview_sessions_type_mode"):
        async with engine.begin() as conn:
            await conn.execute(text(insert), {"o": 2, "t": "technical", "m": "ai_led"})
