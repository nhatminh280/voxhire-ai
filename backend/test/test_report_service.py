import json
from uuid import uuid4

from app.config import settings
from app.models.interview import Interview
from app.services import report_service


def _interview() -> Interview:
    return Interview(
        id=uuid4(),
        candidate_name="Nguyen Van A",
        position="Backend Engineer",
        jd_text="jd",
        plan={
            "summary": "s",
            "competencies": [
                {"name": "Technical depth", "weight": 0.6},
                {"name": "Communication", "weight": 0.4},
            ],
            "coding_assignment": {"title": "task", "statement": "do it"},
        },
    )


def test_generate_mock_report_structure(tmp_path):
    settings.storage_dir = str(tmp_path)
    interview = _interview()

    report, path = report_service.generate_mock_report(interview)

    assert report["is_mock"] is True
    assert report["candidate_name"] == "Nguyen Van A"
    assert report["position"] == "Backend Engineer"
    assert len(report["competency_scores"]) == 2
    assert report["max_score"] == 5.0
    assert report["coding_assignment"]["title"] == "task"


def test_generate_mock_report_writes_file(tmp_path):
    settings.storage_dir = str(tmp_path)
    interview = _interview()

    report, path = report_service.generate_mock_report(interview)

    assert path.endswith(f"{interview.id}.json")
    on_disk = json.loads(open(path, encoding="utf-8").read())
    assert on_disk["interview_id"] == str(interview.id)


def test_overall_score_is_weighted(tmp_path):
    settings.storage_dir = str(tmp_path)
    interview = _interview()

    report, _ = report_service.generate_mock_report(interview)

    # All placeholder scores are 3.5, weights sum to 1.0 -> overall 3.5.
    assert report["overall_score"] == 3.5


def test_report_with_no_competencies(tmp_path):
    settings.storage_dir = str(tmp_path)
    interview = _interview()
    interview.plan = {"summary": "s", "competencies": []}

    report, _ = report_service.generate_mock_report(interview)
    assert report["overall_score"] == 0.0
    assert report["competency_scores"] == []
