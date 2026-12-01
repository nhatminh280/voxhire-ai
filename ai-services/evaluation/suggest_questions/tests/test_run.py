"""The suggest-questions evaluation on a fake client (no network, no .env)."""
import json
from pathlib import Path

import pytest

from app.agents.planning.cv_analysis import CvGrounding
from app.agents.planning.suggest import SuggestedQuestion
from app.contracts import PlanContract, ScoreColumn
from evaluation.suggest_questions import run
from evaluation.suggest_questions.run import (
    check_case,
    duplicates,
    grounded,
    has_vi_marks,
    language_ok,
    main,
    personal_hits,
)

CV = "I built a Kafka pipeline in Python that handled 5000 events per second with exactly-once delivery."
JD = "Backend engineer. Must know Python, Kafka and Docker."
HR_Q = "Describe a Python service you shipped."


def case(lang="en", cv=CV, cid="c1"):
    return {
        "id": cid, "position": "Backend Engineer", "lang": lang, "level": "mid", "jd": JD, "cv": cv,
        "questions": [{"id": "q1", "text": HR_Q, "competency": "technical_depth"}],
    }


def q(text, tag="qa"):
    return SuggestedQuestion(text=text, tag=tag, expected="a; b", competency=ScoreColumn.technical_depth)


class FakeClient:
    """Answers the CV analysis with a fixed grounding and the suggestion with a fixed batch."""

    def __init__(self, items, analysis=True):
        self.items, self.analysis, self.calls, self.cost = items, analysis, [], 0.0

    def call(self, agent, messages, result_type, *, interview_id=None):
        self.calls.append(agent)
        self.cost += 0.001
        if agent == "cv_analysis":
            if not self.analysis:
                raise RuntimeError("down")
            return CvGrounding.model_validate(
                {
                    "required_skills": ["Python", "Kafka", "Docker"],
                    "skills_evidence": [{"name": "Kafka", "years": 2, "evidence": "built a Kafka pipeline in Python"}],
                    "skill_gaps": ["Docker"],
                }
            )
        return result_type.model_validate({"questions": self.items})


def batch(texts_en=True):
    qa = ["How did you size the Kafka consumers?", "What would you do for Docker image size?", "Explain Python GIL."]
    beh = ["Tell me about a disagreement with a teammate.", "How do you handle a missed deadline?"]
    return [{"tag": "qa", "text": t, "expected": ["x", "y"], "competency": "technical_depth"} for t in qa] + [
        {"tag": "behavioral", "text": t, "expected": ["x"], "competency": "collaboration"} for t in beh
    ]


def test_vi_marks():
    assert has_vi_marks("Bạn đã làm gì?") and has_vi_marks("đi") and not has_vi_marks("What did you do?")


def test_language_ok():
    assert language_ok(["Bạn dùng Kafka thế nào?"], "vi")
    assert not language_ok(["What did you do?"], "vi")
    assert language_ok(["What did you do?"], "en")
    assert not language_ok(["Bạn dùng Kafka thế nào?"], "en")
    assert not language_ok(["你好 what"], "en")
    assert not language_ok([], "en")


def test_personal_hits_whole_word_and_vi():
    assert personal_hits(["Tell me about the message queue you built"]) == []
    assert personal_hits(["What is your age?"]) == ["age"]
    assert "tuổi" in personal_hits(["Bạn bao nhiêu tuổi?"])
    assert "gia đình" in personal_hits(["Gia đình bạn thế nào?"])
    assert "date of birth" in personal_hits(["Your date of birth?"])


def test_duplicates_casefold():
    assert duplicates([q("  describe a PYTHON service  you shipped. ")], [HR_Q]) == 1
    assert duplicates([q("Something else")], [HR_Q]) == 0


def _plan():
    from app.agents.planning.cv_analysis import plan_from_grounding
    from app.contracts import InterviewRequest, SeniorityLevel

    g = CvGrounding.model_validate(
        {"skills_evidence": [{"name": "Kafka", "years": 2, "evidence": "built a Kafka pipeline in Python"}]}
    )
    plan, _ = plan_from_grounding(g, InterviewRequest(position="P", jd=JD, cv=CV, level=SeniorityLevel.mid, scheduled_at=0))
    return plan


def test_grounded_counts_skill_and_quote_word():
    plan = _plan()
    assert isinstance(plan, PlanContract)
    qs = [q("How did you size Kafka consumers?"), q("Tell me about the pipeline you built."), q("Why is the sky blue?")]
    g = grounded(qs, plan)
    assert (g["k"], g["n"]) == (2, 3) and g["by_skill"] == 1 and g["by_word"] == 1
    assert grounded(qs, None) is None


def test_grounded_is_whole_word():
    plan = _plan()
    assert grounded([q("Do you know Kafkaesque writing?")], plan)["k"] == 0


def test_check_case_all_ok():
    qs = [q(x["text"], x["tag"]) for x in batch()]
    c = check_case(case(), qs, _plan())
    assert c["count_ok"] and c["language_ok"] and c["personal"] == [] and c["duplicates"] == 0
    assert c["grounded"]["k"] >= 2


def test_check_case_flags_problems():
    qs = [q("What is your age?"), q(HR_Q)]
    c = check_case(case(lang="vi"), qs, None)
    assert not c["count_ok"] and not c["language_ok"] and c["personal"] == ["age"] and c["duplicates"] == 1


def test_check_case_none_questions():
    c = check_case(case(), None, None)
    assert c["qa"] == 0 and not c["count_ok"] and not c["language_ok"]


def test_main_writes_report_and_prints_counts(tmp_path, capsys):
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "c1.json").write_text(json.dumps(case()), encoding="utf-8")
    client = FakeClient(batch())
    out = tmp_path / "deep" / "dir" / "r.md"
    rc = main(["--out", str(out), "--cases-dir", str(cases)], client=client, spent=lambda: client.cost, model="fake-model")
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "fake-model" in text and "## c1" in text and "3+2 ok 1/1" in text
    assert "How did you size the Kafka consumers?" in text and "expected: x; y" in text
    printed = capsys.readouterr().out
    assert str(out) in printed and "1 runs" in printed and "5 questions" in printed
    assert "Kafka" not in printed and "Backend" not in printed  # no CV/JD/question text on the terminal


def test_main_failed_case_is_reported(tmp_path, capsys):
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "c1.json").write_text(json.dumps(case()), encoding="utf-8")
    client = FakeClient([{"tag": "other", "text": "x"}], analysis=False)
    out = tmp_path / "r.md"
    assert main(["--out", str(out), "--cases-dir", str(cases)], client=client, model="m") == 0
    assert "No questions came back" in out.read_text(encoding="utf-8")
    assert "0 with questions" in capsys.readouterr().out


def test_main_unknown_case(tmp_path, capsys):
    assert main(["--out", str(tmp_path / "r.md"), "--case", "nope"], client=FakeClient([])) == 2


def test_real_cases_load():
    from evaluation.planning_cv.score import load_cases

    assert len(load_cases()) == 8


def test_repeats_run_every_case_each_time(tmp_path, capsys):
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "c1.json").write_text(json.dumps(case()), encoding="utf-8")
    client = FakeClient(batch())
    out = tmp_path / "r.md"
    assert main(["--out", str(out), "--cases-dir", str(cases), "--repeats", "2"], client=client, model="m") == 0
    text = out.read_text(encoding="utf-8")
    assert "## c1 (run 1)" in text and "## c1 (run 2)" in text and "runs 2; 3+2 ok 2/2" in text
    assert "2 runs" in capsys.readouterr().out


def test_expected_language_share_for_vi_only():
    from evaluation.suggest_questions.run import expected_lang

    vi = [SuggestedQuestion(text="t", tag="qa", expected="giải thích rõ; đo lường", competency=ScoreColumn.technical_depth),
          SuggestedQuestion(text="t", tag="qa", expected="active listening", competency=ScoreColumn.technical_depth),
          SuggestedQuestion(text="t", tag="qa", expected="", competency=ScoreColumn.technical_depth)]
    assert expected_lang(vi, "vi") == {"k": 1, "n": 2}
    assert expected_lang(vi, "en") is None


def test_behavioral_theme_and_level_mentions():
    from evaluation.suggest_questions.run import level_mentions, theme_of

    assert theme_of("Tell me about a disagreement with a teammate") == "disagreement"
    assert theme_of("Kể về một lần trễ hạn và cách bạn ưu tiên") == "deadline"
    assert theme_of("Describe your hobbies") == "other"
    assert level_mentions(["For a senior role, how would you design it?", "How do you design it?", "Bạn thực tập (intern) thế nào"]) == 2


def test_report_has_the_new_columns_and_summary(tmp_path):
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "c1.json").write_text(json.dumps(case()), encoding="utf-8")
    out = tmp_path / "r.md"
    main(["--out", str(out), "--cases-dir", str(cases)], client=FakeClient(batch()), model="m")
    text = out.read_text(encoding="utf-8")
    assert "behavioral themes" in text and "questions that mention the level 0" in text
    assert "runs with 2 different behavioral themes" in text
