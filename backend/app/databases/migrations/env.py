"""Alembic environment.

Two ways in:
- From the app (``init_db``): a live sync connection is handed over in
  ``config.attributes["connection"]`` — migrations run on it, inside the
  caller's transaction.
- From the CLI (``alembic upgrade head`` in backend/): an async engine is built
  from ``settings.database_url``.
"""

import asyncio

from alembic import context
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.databases.session import Base
from app.models import (  # noqa: F401  (register tables)
    activity_log,
    bank,
    conversation_log,
    integrity,
    interview,
    recording,
    session,
    user,
)

target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = create_async_engine(settings.database_url)
    async with engine.connect() as conn:
        await conn.run_sync(_run)
        await conn.commit()
    await engine.dispose()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
    else:
        asyncio.run(_run_async())


if context.is_offline_mode():
    raise RuntimeError("offline (SQL script) mode is not supported; run against a database")
run_migrations_online()
