import os
from pathlib import Path

import pytest
import pytest_asyncio
from dotenv import load_dotenv, find_dotenv

load_dotenv(find_dotenv())  # Load .env from repo root, if present.

# Everything comes from the environment — nothing hardcoded. Secrets
# (DATABASE_URL, LIVEKIT_API_KEY/SECRET) are read by app.config from the env or
# the repo-root .env. The integration DB target is TEST_DATABASE_URL; if it is
# set it overrides DATABASE_URL for the test run, otherwise the DB tests skip.
TEST_DB_URL = os.getenv("TEST_DATABASE_URL")
if TEST_DB_URL:
    os.environ["DATABASE_URL"] = TEST_DB_URL

from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def _admin_url() -> str:
    # Connect to the default 'postgres' db to (re)create the test database.
    return TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"


def _db_name() -> str:
    return TEST_DB_URL.rsplit("/", 1)[1]


async def _ensure_test_database() -> bool:
    """Create the test database if missing. Return False if unavailable."""
    if not TEST_DB_URL:
        return False
    engine = create_async_engine(_admin_url(), isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"),
                {"n": _db_name()},
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{_db_name()}"'))
        return True
    except Exception:
        return False
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def _db_ready() -> bool:
    return await _ensure_test_database()


@pytest_asyncio.fixture
async def app_client(_db_ready, tmp_path_factory):
    """Async HTTP client bound to the app with a fresh schema per test."""
    # if not _db_ready:
    #     pytest.skip("PostgreSQL not reachable for integration tests")

    # Import here so DATABASE_URL override is already in place.
    from app.config import settings
    from app.databases.session import Base, get_session
    from app.main import app

    settings.storage_dir = str(tmp_path_factory.mktemp("storage"))

    engine = create_async_engine(TEST_DB_URL)
    sessionmaker = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    async def override_get_session():
        async with sessionmaker() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()
