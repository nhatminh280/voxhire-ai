"""HR interview checklist (issue 4A): form parsing + plan-request wiring.

No database: the form-field parser and the row → ``InterviewConfig`` helper
are pure; the route round trip lives in the DB-gated test_interviews_api.
"""

import json
import uuid

import pytest
from fastapi import HTTPException

from app.api.interviews._shared import _plan_config
from app.api.interviews.generation import _parse_config
from app.models.interview import Interview
from app.schemas.plan import InterviewConfig, PlanRefineRequest, PlanRequest


@pytest.mark.parametrize(
    "raw", [None, "", "   ", "{}", '{"include_intro": true, "must_ask": [" "]}']
)
def test_blank_config_means_no_checklist(raw):
    assert _parse_config(raw) is None


def test_config_is_parsed_and_normalized():
    raw = json.dumps(
        {
            "include_intro": False,
            "qa_questions": 3,
            "duration_minutes": 40,
            "focus_areas": ["System design", " ", "system design"],
            "must_ask": ["  Why us?  "],
        }
    )

    assert _parse_config(raw) == {
        "include_intro": False,
        "include_wrapup": True,
        "qa_questions": 3,
        "duration_minutes": 40,
        "focus_areas": ["System design"],
        "must_ask": ["Why us?"],
        "sections": None,  # structure v2 not used by this (v1) checklist
    }


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",
        json.dumps({"qa_questions": 9}),
        json.dumps({"must_ask": [f"Q{i}?" for i in range(6)]}),
        json.dumps({"duration_minutes": 5}),
    ],
)
def test_bad_config_is_a_422(raw):
    with pytest.raises(HTTPException) as exc:
        _parse_config(raw)

    assert exc.value.status_code == 422
    assert "Invalid config" in exc.value.detail


def test_row_config_feeds_the_plan_request():
    row = Interview(id=uuid.uuid4(), config={"must_ask": ["Why us?"]})

    config = _plan_config(row)

    assert config == InterviewConfig(must_ask=["Why us?"])
    req = PlanRequest(jd_text="JD", cv_markdown="CV", config=config)
    assert req.model_dump()["config"]["must_ask"] == ["Why us?"]


def test_no_row_config_sends_none():
    assert _plan_config(Interview(id=uuid.uuid4(), config=None)) is None


def test_a_drifted_row_config_is_ignored_not_fatal():
    row = Interview(id=uuid.uuid4(), config={"qa_questions": 99})

    assert _plan_config(row) is None


def test_refine_request_carries_the_config():
    req = PlanRefineRequest.model_validate(
        {
            "message": "Harder.",
            "plan": {
                "interview_brief": "i",
                "evaluation_brief": "e",
                "assignment_brief": "a",
                "phases": [
                    {
                        "id": "phase-1",
                        "kind": "qa",
                        "title": "Q&A",
                        "questions": [
                            {"id": "qa-1", "text": "Why us?", "required": True}
                        ],
                    }
                ],
            },
            "jd_text": "JD",
            "cv_markdown": "CV",
            "config": {"must_ask": ["Why us?"]},
        }
    )

    dumped = req.model_dump()
    assert dumped["config"]["must_ask"] == ["Why us?"]
    assert dumped["plan"]["phases"][0]["questions"][0]["required"] is True
