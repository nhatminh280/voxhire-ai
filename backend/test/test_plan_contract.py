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
# The pre-v2 golden sample (no phases key) — the legacy-shape proof: old rows
# and producers without a question set must keep validating on this mirror.
V1_FIXTURE = REPO_ROOT / "data" / "fixtures" / "interview_plan.v1.sample.json"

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


def test_golden_fixture_carries_a_v2_question_set():
    plan = InterviewPlan.model_validate(_payload())

    assert plan.phases
    assert len(plan.phases) <= 4
    assert all(p.questions for p in plan.phases)
    assert "coding" in plan.assignment_brief.split("\n", 1)[0]
    kinds = [p.kind for p in plan.phases]
    assert "coding" in kinds
    assert "quiz" not in kinds
    for n, phase in enumerate(plan.phases, 1):
        assert phase.id == f"phase-{n}"
        for m, question in enumerate(phase.questions, 1):
            assert question.id == f"{phase.kind}-{m}"


def test_v1_fixture_without_phases_still_validates():
    # v1 compat: the legacy shape (no phases key) loads unchanged and reads
    # back as phases=None — every stored pre-v2 row keeps flowing.
    payload = json.loads(V1_FIXTURE.read_text(encoding="utf-8"))
    assert "phases" not in payload

    plan = InterviewPlan.model_validate(payload)

    assert plan.phases is None
    assert plan.interview_brief.strip()


def test_golden_fixture_keys_match_schema_fields():
    # Catches drift in both directions: a mirror gaining or losing a field,
    # and the fixture rotting (stale or missing keys).
    assert set(InterviewPlan.model_fields) == set(_payload())
