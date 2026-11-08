import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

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
    """Async HTTP client bound to the app with a fresh schema per test.

    Auth is stubbed to a per-test HR user row (the endpoints' real auth stays
    covered by the auth-service unit tests), and the outbound agent calls
    (planning/assignment) are stubbed so the API tests never depend on a
    running ai-services or LLM endpoint.
    """
    if not _db_ready:
        pytest.skip("PostgreSQL not reachable for integration tests")

    # Import here so DATABASE_URL override is already in place.
    from app.api.deps import get_current_user, require_hr_or_service
    from app.config import settings
    from app.databases.session import Base, get_session
    from app.databases.session import engine as app_engine
    from app.main import app
    # Register the two orphan models (nothing in app.main's import chain
    # pulls them in): the shared scratch DB carries their tables — the
    # seeder's full model registration creates them — and drop_all only
    # drops what this process's metadata knows.
    from app.models import coding_assignment, qa_record  # noqa: F401
    from app.models.user import User
    from app.schemas.assignment import Assignment
    from app.schemas.plan import InterviewPlan
    from app.services.auth_service import create_access_token, hash_password

    settings.storage_dir = str(tmp_path_factory.mktemp("storage"))
    # The suite drives the one-shot /generate-link alias (no HR review step).
    settings.allow_unreviewed_links = True

    engine = create_async_engine(TEST_DB_URL)
    sessionmaker = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    # The stub HR user the endpoints act as: every row the tests create gets
    # created_by = this user, so the ownership filters see it.
    stub_user = User(
        id=uuid4(),
        username="Test HR",
        email=f"hr.test.{uuid4().hex[:8]}@test.local",
        password_hash=hash_password("test-password"),
        role="hr",
    )
    async with sessionmaker() as session:
        session.add(stub_user)
        await session.commit()

    async def override_get_session():
        async with sessionmaker() as session:
            yield session

    async def override_get_current_user():
        return stub_user

    async def override_require_hr_or_service():
        # require_hr_or_service re-implements the JWT decode inline, so it
        # needs its own override (patching get_current_user is not enough).
        return stub_user

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_current_user] = override_get_current_user
    app.dependency_overrides[
        require_hr_or_service
    ] = override_require_hr_or_service
    # Interview route guards (candidate link / owning HR / service key): act
    # as the owning HR user. The hr join-token path still runs the real JWT
    # decode (get_current_user_optional is not overridden).
    from app.api.deps import CANDIDATE_OR_STAFF, STAFF_ONLY, Principal

    async def override_interview_guard():
        return Principal("hr", stub_user)

    app.dependency_overrides[CANDIDATE_OR_STAFF.dependency] = override_interview_guard
    app.dependency_overrides[STAFF_ONLY.dependency] = override_interview_guard

    stub_plan = InterviewPlan(
        interview_brief=(
            "# Interview Brief — Backend Engineer\n\n"
            "Probe API design and Python depth."
        ),
        evaluation_brief=(
            "# Evaluation Brief\n\n- Technical depth (high)\n- Communication (medium)"
        ),
        assignment_brief=(
            "ASSIGNMENT DIRECTIVE → type: coding · mode: dsa · "
            "ai_assistant: disabled · difficulty: medium\n\nTwo Sum."
        ),
        duration_minutes=15,
        source="planning-agent",
    )
    stub_assignment = Assignment.model_validate(
        {
            "type": "coding",
            "summary": "Two-sum problem — easy DSA warm-up.",
            "coding": {
                "mode": "dsa",
                "title": "Two Sum",
                "difficulty": "easy",
                "statement": (
                    "Return indices of the two numbers that add up to target."
                ),
                "function_name": "two_sum",
                "starter_code": "def two_sum(nums, target):\n    pass\n",
                "test_cases": [
                    {
                        "label": "Basic",
                        "inputs": [[2, 7, 11, 15], 9],
                        "expected": [0, 1],
                    }
                ],
                "ai_assistant_enabled": False,
            },
            "cognitive": None,
            "source": "assignment-agent",
        }
    )

    with (
        patch(
            "app.services.planning_agent.generate_plan",
            new=AsyncMock(return_value=stub_plan),
        ),
        patch(
            "app.services.assignment_agent.generate_assignment",
            new=AsyncMock(return_value=stub_assignment),
        ),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            # P12: a REAL JWT for the stub owner, minted with the same secret
            # the app decodes with. Routes whose auth is NOT dependency-
            # overridden (get_current_user_optional on the hr join-token path)
            # run the real decode — tests send this as a Bearer header to act
            # as the owning HR user.
            client.hr_token = create_access_token(str(stub_user.id))
            yield client

    app.dependency_overrides.clear()
    await engine.dispose()

    # No test may end with a fire-and-forget background planning task still
    # in flight: each test gets its OWN event loop
    # (asyncio_default_fixture_loop_scope=function), so an abandoned task
    # strands its DB connection mid-transaction and the NEXT test's drop_all
    # deadlocks forever on the held ACCESS SHARE lock. Drain before the app
    # engine is disposed (a drained task has returned its connection to the
    # pool, which dispose() then closes).
    from app.api.interviews._shared import _plan_tasks

    for _ in range(100):  # ~10s ceiling
        if not _plan_tasks:
            break
        await asyncio.sleep(0.1)

    # The app's module-level engine is used directly by background tasks
    # (_evaluate_background bypasses the get_session override). Its pooled
    # connections are bound to THIS test's event loop, and pytest-asyncio
    # gives every test its own loop — drop the pool here so the next test
    # never checks out a connection from a dead loop ("Future attached to
    # a different loop").
    await app_engine.dispose()
