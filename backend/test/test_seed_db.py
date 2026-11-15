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
import json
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


def _bank_file(name: str) -> list[dict]:
    path = REPO_ROOT / "data" / "bank" / name
    return json.loads(path.read_text(encoding="utf-8"))["items"]


# The fixture-based rubric + 2 problems, then the OA banks (SOW-13 oa).
BANK_ITEMS = 3 + sum(len(_bank_file(n)) for n in ("quiz.json", "coding.json", "screening.json"))

EXPECTED_COUNTS = {
    "users": 1,
    "interviews": 5,
    "bank_items": BANK_ITEMS,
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


async def test_seeded_banks_are_approved_and_typed(seeded):
    """The OA banks (data/bank/*.json): approved v1 items HR can pick."""
    seed_db, _ = seeded
    from sqlalchemy import select

    from app.databases.session import SessionLocal
    from app.models.bank import Problem, QuestionSet

    async with SessionLocal() as session:
        quiz = (await session.scalars(select(Problem).where(Problem.kind == "quiz"))).all()
        coding = (await session.scalars(
            select(Problem).where(Problem.kind == "dsa", Problem.tags.is_not(None))
        )).all()
        sets = (await session.scalars(select(QuestionSet))).all()

    assert len(quiz) == len(_bank_file("quiz.json"))
    assert all((q.status, q.version, q.created_by) == ("approved", 1, seed_db.HR_USER_ID)
               for q in quiz)
    assert sum(1 for q in quiz if q.content["language"] == "vi") >= 6
    assert all(0 <= q.content["answer"] < len(q.content["options"]) for q in quiz)
    oa_coding = [c for c in coding if "oa" in (c.tags or [])]
    assert len(oa_coding) == len(_bank_file("coding.json"))
    assert all(any(t.get("hidden") for t in c.content["test_cases"]) for c in oa_coding)
    assert sorted(s.language for s in sets) == ["en", "en", "vi"]
    assert {s.type for s in sets} == {"qa"}


async def test_a_changed_seed_item_becomes_a_new_version(seeded, monkeypatch):
    """Re-seeding on a live database never rewrites a version a session may
    reference: the changed item gets version 2, version 1 stays resolvable."""
    seed_db, _ = seeded
    from app.databases.session import SessionLocal
    from app.models.bank import Problem
    from app.services import bank_service

    real = seed_db.load_bank
    first = _bank_file("quiz.json")[0]

    def edited(name: str) -> list[dict]:
        items = real(name)
        if name == "quiz.json":
            items = [{**items[0], "title": "Edited title"}, *items[1:]]
        return items

    monkeypatch.setattr(seed_db, "load_bank", edited)
    result = await seed_db.seed_bank_only()
    assert result == {"created": 0, "updated": 1, "unchanged": BANK_ITEMS - 1}

    async with SessionLocal() as session:
        row = await session.get(Problem, seed_db.uuid.UUID(first["id"]))
        old = await bank_service.resolve_ref(session, "problems", f"{first['id']}@1")
    assert (row.version, row.title, row.status) == (2, "Edited title", "approved")
    assert old["title"] == first["title"]

    again = await seed_db.seed_bank_only()  # converged: nothing changes a second time
    assert again == {"created": 0, "updated": 0, "unchanged": BANK_ITEMS}


async def test_bank_only_leaves_the_demo_rows_alone(seeded):
    seed_db, _ = seeded
    from app.common.enums import InterviewStatus
    from app.databases.session import SessionLocal
    from app.models.interview import Interview

    async with SessionLocal() as session:
        row = await session.get(Interview, seed_db.INTERVIEW_SCHEDULED_ID)
        row.status = InterviewStatus.IN_PROGRESS  # a live database moved on
        await session.commit()

    result = await seed_db.seed_bank_only()

    assert result == {"created": 0, "updated": 0, "unchanged": BANK_ITEMS}
    async with SessionLocal() as session:
        row = await session.get(Interview, seed_db.INTERVIEW_SCHEDULED_ID)
        assert row.status == InterviewStatus.IN_PROGRESS
