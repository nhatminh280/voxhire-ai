from collections.abc import AsyncGenerator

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


async def init_db() -> None:
    """Create tables on startup and add any missing columns."""
    import sqlalchemy as sa

    from app.models import (  # noqa: F401
        activity_log,
        conversation_log,
        interview,
        proctor_checkpoint,
        user,
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Safe ALTER TABLE for columns added after the initial deployment.
        for stmt in [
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
        ]:
            await conn.execute(sa.text(stmt))
