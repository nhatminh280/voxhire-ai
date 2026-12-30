"""``InterviewConfig`` (the HR create-form checklist) validation: blank and duplicate list entries are dropped, out-of-range
values are refused. The code that used to enforce the checklist on a plan (``hr_config``) was removed with the Planning Agent."""

import pytest
from pydantic import ValidationError

from app.schemas.plan import InterviewConfig


def test_config_drops_blank_and_duplicate_list_entries():
    config = InterviewConfig(
        focus_areas=[" System design ", "", "system design", "Kafka"],
        must_ask=["  Why us?  ", "   ", "why us?"],
    )

    assert config.focus_areas == ["System design", "Kafka"]
    assert config.must_ask == ["Why us?"]


@pytest.mark.parametrize(
    "bad",
    [
        {"qa_questions": 0},
        {"qa_questions": 7},
        {"duration_minutes": 10},
        {"must_ask": [f"Question {i}?" for i in range(6)]},
        {"focus_areas": ["x" * 81]},
    ],
)
def test_config_rejects_out_of_range_values(bad):
    with pytest.raises(ValidationError):
        InterviewConfig(**bad)
