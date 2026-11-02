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
# The pre-v2 golden sample (no phases key) — the legacy-shape proof: old rows
# and producers without a question set must keep validating on every mirror.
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


def test_golden_fixture_validates_against_both_mirrors():
    for model in (ApiInterviewPlan, DomainInterviewPlan):
        plan = model.model_validate(_payload())

        assert plan.interview_brief.strip()
        assert plan.evaluation_brief.strip()
        assert plan.assignment_brief.strip()
        assert plan.duration_minutes == 15


def test_golden_fixture_carries_a_v2_question_set():
    # The golden sample is v2: non-empty phases, code-assigned ids, kinds the
    # repair step guarantees (coding iff the directive says coding).
    for model in (ApiInterviewPlan, DomainInterviewPlan):
        plan = model.model_validate(_payload())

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
    # v1 compat: the legacy shape (no phases key) loads unchanged on every
    # mirror and reads back as phases=None (brief-driven behavior).
    payload = json.loads(V1_FIXTURE.read_text(encoding="utf-8"))
    assert "phases" not in payload

    for model in (ApiInterviewPlan, DomainInterviewPlan):
        plan = model.model_validate(payload)

        assert plan.phases is None
        assert plan.interview_brief.strip()


def test_golden_fixture_keys_match_schema_fields():
    keys = set(_payload())
    assert set(ApiInterviewPlan.model_fields) == keys
    assert set(DomainInterviewPlan.model_fields) == keys
