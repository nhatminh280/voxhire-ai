"""The demo-database seed (scripts/seed_db.py) against a REAL Postgres.

P4's seed contract: idempotent (run twice → identical counts), schema from
the real init_db (Alembic migrations — not a bare create_all), rows
in every demo-relevant status, content from the mock fixtures, and the
completed row's report stored exactly as the live mock flow would store it
(compat keys, is_mock True, NO PDF).

Requires TEST_DATABASE_URL (same gate as every DB-bound backend test); skips
otherwise.
"""

import importlib.util
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")
if not TEST_DB_URL:
    pytest.skip(
        "TEST_DATABASE_URL not set — seed tests need a real Postgres",
        allow_module_level=True,
    )


def _load_seed_module():
    spec = importlib.util.spec_from_file_location(
        "seed_db", REPO_ROOT / "scripts" / "seed_db.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _ensure_scratch_database() -> bool:
    admin_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    db_name = TEST_DB_URL.rsplit("/", 1)[1]
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"),
                {"n": db_name},
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        return True
    except Exception:
        return False
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def seeded():
    """Fresh schema (via the seed's own real init_db) + one seed run."""
    if not await _ensure_scratch_database():
        pytest.skip("PostgreSQL not reachable for seed tests")

    seed_db = _load_seed_module()
    from app.databases.session import Base, engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        # init_db is Alembic-driven: without this the stale version row makes
        # it skip the (now dropped) tables.
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))

    counts = await seed_db.seed()
    try:
        yield seed_db, counts
    finally:
        # The seed runs on the app's module-level engine; its pooled
        # connections are bound to THIS test's event loop. Drop them here
        # so the next test's loop never checks one out ("Future attached
        # to a different loop").
        from app.databases.session import engine

        await engine.dispose()


EXPECTED_COUNTS = {
    "users": 1,
    "interviews": 5,
    "bank_items": 3,
    "draft": 1,
    "completed": 1,
    "scheduled": 1,
    "evaluating": 1,
    "canceled": 1,
}


async def test_seed_run_twice_converges(seeded):
    seed_db, first = seeded
    assert first == EXPECTED_COUNTS

    second = await seed_db.seed()
    assert second == EXPECTED_COUNTS  # idempotent: no duplicates, no drift


async def test_seeded_rows_shape(seeded):
    seed_db, _ = seeded
    from app.common.enums import InterviewStatus
    from app.databases.session import SessionLocal
    from app.models.interview import Interview
    from app.models.user import User
    from app.services.auth_service import verify_password

    async with SessionLocal() as session:
        hr = await session.get(User, seed_db.HR_USER_ID)
        assert hr is not None
        assert hr.email == seed_db.DEMO_HR_EMAIL
        assert hr.role == "hr"
        # the demo password (env override or fixed default) actually logs in
        demo_password = os.environ.get("SEED_HR_PASSWORD") or (
            seed_db._DEFAULT_PASSWORD
        )
        assert verify_password(demo_password, hr.password_hash)

        completed = await session.get(
            Interview, seed_db.INTERVIEW_COMPLETED_ID
        )
        assert completed.status == InterviewStatus.COMPLETED
        assert completed.created_by == seed_db.HR_USER_ID
        assert completed.plan["source"] == "mock"
        # v2: the seeded plan row carries the question set straight from the
        # upgraded mock fixture (raw file read — no mirror strips it).
        assert completed.plan["phases"]
        assert completed.assignment["source"] == "mock"
        assert completed.assignment_finished
        assert completed.conversation_history
        # the stored report = live mock-flow shape: compat keys for the
        # frontend, mock marker preserved, NO PDF path
        report = completed.report
        assert report["is_mock"] is True
        assert report["competency_scores"][0]["competency"] == "LLM app engineering"
        assert report["interview_summary"]
        assert report["max_score"] == 5.0
        assert report["report_markdown"] == ""
        assert completed.report_path is None

        scheduled = await session.get(
            Interview, seed_db.INTERVIEW_SCHEDULED_ID
        )
        assert scheduled.status == InterviewStatus.SCHEDULED
        # a FUTURE slot — the list-endpoint sweep must not auto-cancel it
        assert scheduled.scheduled_at > datetime.now(timezone.utc)

        evaluating = await session.get(
            Interview, seed_db.INTERVIEW_EVALUATING_ID
        )
        assert evaluating.status == InterviewStatus.EVALUATING
        assert evaluating.report is None  # pending inspector
        assert evaluating.assignment["type"] == "cognitive"

        canceled = await session.get(
            Interview, seed_db.INTERVIEW_CANCELED_ID
        )
        assert canceled.status == InterviewStatus.CANCELED

        # review-before-link: plan + assignment landed (review-ready) but no
        # room/URL — the link is only minted at approval
        draft = await session.get(Interview, seed_db.INTERVIEW_DRAFT_ID)
        assert draft.status == InterviewStatus.DRAFT
        assert draft.plan["phases"]
        assert draft.assignment["source"] == "mock"
        assert draft.room_name is None
        assert draft.meeting_url is None
        assert draft.scheduled_at > datetime.now(timezone.utc)
