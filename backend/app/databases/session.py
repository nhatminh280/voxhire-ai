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


_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _alembic_config(connection: Connection) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_DIR))
    cfg.attributes["connection"] = connection  # env.py runs on this connection
    return cfg


def _migrate(connection: Connection) -> None:
    """Upgrade to head; refuse a database built before Alembic."""
    inspector = sa.inspect(connection)
    if not inspector.has_table("alembic_version") and inspector.has_table("interviews"):
        raise RuntimeError(
            "this database was created before Alembic migrations; its data is "
            "disposable — drop it (e.g. `DROP SCHEMA public CASCADE; CREATE SCHEMA "
            "public;` or remove the postgres volume) and restart"
        )
    command.upgrade(_alembic_config(connection), "head")


async def init_db() -> None:
    """Bring the database schema to the latest Alembic revision on startup.

    One transaction: a failure leaves the schema untouched.
    """
    async with engine.begin() as conn:
        await conn.run_sync(_migrate)
