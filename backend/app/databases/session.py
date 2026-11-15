from collections.abc import AsyncGenerator
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


engine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields a database session."""
    async with SessionLocal() as session:
        yield session


# Pre-Alembic databases were built by create_all + these additive ALTERs on
# every boot. They are replayed (all idempotent) on a database that has the
# tables but no alembic_version yet, so it matches revision 0001 before it is
# stamped. Frozen: new schema changes go in Alembic revisions only.
_LEGACY_ALTERS = [
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS conversation_history JSONB",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS current_code TEXT",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS last_run_result JSONB",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS coding_assistant_enabled BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS assignment JSONB",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS assignment_result JSONB",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS cognitive_answers JSONB",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS assignment_finished BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS assistant_enabled BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS recording_url VARCHAR(1024)",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id) ON DELETE SET NULL",
    "CREATE INDEX IF NOT EXISTS ix_interviews_created_by ON interviews (created_by)",
    # B1 / F7 (issues #1, #8): seniority + HR coding-type override.
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS level VARCHAR(16)",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS coding_mode VARCHAR(16)",
    # D2 multi-problem state (issue #2: B3b / B5).
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS current_problem_index INTEGER",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS problem_deadline DOUBLE PRECISION",
    # Issue 4A: HR's structured interview checklist.
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS config JSONB",
    # One candidate session at a time (candidate_session lease).
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS candidate_session_id VARCHAR(64)",
    "ALTER TABLE interviews ADD COLUMN IF NOT EXISTS candidate_session_seen_at TIMESTAMPTZ",
]

# Tables revision 0001 creates; a pre-Alembic database must already have all.
_BASELINE_TABLES = ("users", "interviews", "conversation_logs", "user_activity_logs")
_BASELINE_REVISION = "0001"
_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _alembic_config(connection: Connection) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_DIR))
    cfg.attributes["connection"] = connection  # env.py runs on this connection
    return cfg


def _migrate(connection: Connection) -> None:
    """Adopt a pre-Alembic database once, then upgrade to head."""
    inspector = sa.inspect(connection)
    cfg = _alembic_config(connection)
    if not inspector.has_table("alembic_version") and inspector.has_table("interviews"):
        missing = [t for t in _BASELINE_TABLES if not inspector.has_table(t)]
        if missing:
            raise RuntimeError(
                f"pre-Alembic database is missing tables {missing}; boot the last "
                "pre-Alembic release once, or restore it, before upgrading"
            )
        for stmt in _LEGACY_ALTERS:
            connection.execute(sa.text(stmt))
        command.stamp(cfg, _BASELINE_REVISION)
    command.upgrade(cfg, "head")


async def init_db() -> None:
    """Bring the database schema to the latest Alembic revision on startup.

    Fresh database: every revision runs. Pre-Alembic database (tables, no
    ``alembic_version``): the legacy ALTERs bring it to revision 0001, it is
    stamped there, then later revisions run. One transaction: a failure
    leaves the schema untouched.
    """
    async with engine.begin() as conn:
        await conn.run_sync(_migrate)
