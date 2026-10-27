"""Plan-contract guard: the golden fixture must validate on every mirror.

The InterviewPlan schema is hand-synced across services (ai-services carries
two mirrors: the REST schema and the interview worker's domain model), so one
golden sample in ``data/fixtures/`` is validated by each service against its
own mirrors. If any mirror or the fixture drifts, these tests fail.
"""

import json
import os
from pathlib import Path

import pytest

from app.agents.interview.domain.plan_models import (
    InterviewPlan as DomainInterviewPlan,
)
from app.schemas.plan import InterviewPlan as ApiInterviewPlan

# Same env-first pattern as app.config, resolved from this file's depth
# (app/test/x.py -> parents[3] = repo root).
REPO_ROOT = Path(
    os.environ.get("VOXHIRE_REPO_ROOT", Path(__file__).resolve().parents[3])
)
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


def test_golden_fixture_validates_against_both_mirrors():
    for model in (ApiInterviewPlan, DomainInterviewPlan):
        plan = model.model_validate(_payload())

        assert plan.interview_brief.strip()
        assert plan.evaluation_brief.strip()
        assert plan.assignment_brief.strip()
        assert plan.duration_minutes == 15


def test_golden_fixture_keys_match_schema_fields():
    keys = set(_payload())
    assert set(ApiInterviewPlan.model_fields) == keys
    assert set(DomainInterviewPlan.model_fields) == keys
