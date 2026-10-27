"""Plan-contract guard: the golden fixture must validate on every mirror.

The InterviewPlan schema is hand-synced across services (the backend never
imports ai-services models), so one golden sample in ``data/fixtures/`` is
validated by each service against its own mirror. If any mirror or the fixture
drifts, these tests fail.
"""

import json

import pytest

from app.config import REPO_ROOT
from app.schemas.plan import InterviewPlan

FIXTURE = REPO_ROOT / "data" / "fixtures" / "interview_plan.sample.json"

if not FIXTURE.exists():
    # Container images set VOXHIRE_REPO_ROOT=/app but do not ship the repo's
    # data/ directory — the contract guard only runs where a checkout exists.
    pytest.skip(
        f"golden plan fixture not found at {FIXTURE} (no repo checkout)",
        allow_module_level=True,
    )


def _payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_golden_fixture_validates_against_backend_mirror():
    plan = InterviewPlan.model_validate(_payload())

    assert plan.interview_brief.strip()
    assert plan.evaluation_brief.strip()
    assert plan.assignment_brief.strip()
    assert plan.duration_minutes == 15


def test_golden_fixture_keys_match_schema_fields():
    # Catches drift in both directions: a mirror gaining or losing a field,
    # and the fixture rotting (stale or missing keys).
    assert set(InterviewPlan.model_fields) == set(_payload())
