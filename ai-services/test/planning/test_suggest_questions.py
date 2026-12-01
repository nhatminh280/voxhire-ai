"""suggest_questions: CV + JD + HR's questions -> 3 technical + 2 behavioral questions (fake client, no network)."""

import logging

import pytest

from app.agents.planning import suggest as sg
from app.agents.planning.cv_analysis import CvEvidence, CvGrounding
from app.agents.planning.suggest import (
    MAX_TEXT_CHARS,
    SuggestRequest,
    suggest_messages,
    suggest_questions,
)
from app.contracts import ScoreColumn, SeniorityLevel

_CV = "Xây dựng pipeline RAG cho 2 triệu tài liệu, đo recall@5 hằng tuần.\nViết Python 3 năm."
_JD = "AI engineer: RAG, Python, Kubernetes"
_SECRET_CV = "SECRETCVWORD"
_SECRET_JD = "SECRETJDWORD"


def _grounding() -> CvGrounding:
    return CvGrounding(
        seniority_reason="two years of RAG",
        domain="ai",
        required_skills=["RAG", "Python", "Kubernetes"],
        evidenced_skills=["RAG"],
        skills_evidence=[
            CvEvidence(name="RAG", years=2, evidence="pipeline RAG cho 2 triệu tài liệu"),
            CvEvidence(name="Python", years=3, evidence="a quote that is not in the CV at all"),
        ],
        skill_gaps=["Kubernetes"],
    )


def _item(tag, text, **kw):
    return {"tag": tag, "text": text, "expected": ["ý một", "ý hai"], "competency": "technical_depth", **kw}


def _five():
    return [
        _item("qa", "Bạn đã đo chất lượng truy xuất của pipeline RAG thế nào?"),
        _item("qa", "Khi recall giảm, bạn xử lý ra sao?"),
        _item("qa", "Bạn sẽ triển khai dịch vụ lên Kubernetes theo cách nào?", competency="problem_solving"),
        _item("behavioral", "Kể về lần bạn bất đồng ý kiến với đồng đội.", competency="collaboration"),
        _item("behavioral", "Bạn xử lý thế nào khi trễ hạn?", competency="communication"),
    ]


class _Fake:
    """Stands in for LlmClient: one canned answer per agent; records the calls."""

    def __init__(self, questions=None, grounding=None, cv_error=None, suggest_error=None, raw=None):
        self.questions = _five() if questions is None else questions
        self.grounding = _grounding() if grounding is None else grounding
        self.cv_error = cv_error
        self.suggest_error = suggest_error
        self.raw = raw
        self.calls: list[tuple[str, list[dict[str, str]], str | None]] = []

    def call(self, agent, messages, result_type, *, interview_id=None):
        self.calls.append((agent, messages, interview_id))
        if agent == "cv_analysis":
            if self.cv_error:
                raise self.cv_error
            return self.grounding
        assert agent == "suggest_questions"
        if self.suggest_error:
            raise self.suggest_error
        if self.raw is not None:
            return self.raw
        return result_type.model_validate({"questions": self.questions})

    def agents(self):
        return [c[0] for c in self.calls]


def _req(**kw) -> SuggestRequest:
    base = dict(position="AI Engineer", jd=_JD, cv=_CV, language="vi", level="mid", existing=[])
    return SuggestRequest(**{**base, **kw})


def _run(fake=None, **kw):
    fake = fake or _Fake()
    return fake, suggest_questions(_req(**kw), fake, interview_id="suggest-s1")


def test_three_technical_and_two_behavioral_in_the_stored_shape():
    fake, got = _run()
    assert [q.tag for q in got] == ["qa"] * 3 + ["behavioral"] * 2
    assert [q.competency for q in got] == [
        ScoreColumn.technical_depth, ScoreColumn.technical_depth, ScoreColumn.problem_solving,
        ScoreColumn.collaboration, ScoreColumn.communication,
    ]
    dumped = got[0].model_dump(mode="json")
    assert dumped == {
        "text": "Bạn đã đo chất lượng truy xuất của pipeline RAG thế nào?", "tag": "qa", "expected": "ý một; ý hai",
        "competency": "technical_depth", "must_ask": False, "followup": "auto", "est_minutes": 3,
    }
    assert "id" not in dumped
    assert fake.agents() == ["cv_analysis", "suggest_questions"]  # one call each, no retry
    assert all(c[2] == "suggest-s1" for c in fake.calls)


def test_prompt_carries_role_language_skills_checked_evidence_gaps_and_existing_questions():
    fake, _ = _run(existing=["Giới thiệu về bản thân?"], language="en", level="senior")
    system, user = (m["content"] for m in fake.calls[1][1])
    assert "3 technical" in system and "2 behavioral" in system and "under 300 characters" in system
    assert "how they would approach it" in system and "Never say or imply" in system  # a gap is asked as approach
    assert "age, gender" in system and "Do not repeat" in system and "2 or 3 short points" in system
    assert "POSITION: AI Engineer" in user and "SESSION LANGUAGE: en" in user and "SENIORITY LEVEL: senior" in user
    assert "- RAG [verified]" in user and "- Kubernetes [gap]" in user and "- Python [core]" in user
    assert '- RAG, 2 years: "pipeline RAG cho 2 triệu tài liệu"' in user  # the checked quote
    assert "a quote that is not in the CV" not in user  # an unverified quote was dropped by analyze_cv
    assert "- Giới thiệu về bản thân?" in user
    assert _CV not in user  # the raw CV is not sent to the second call


def test_language_and_level_fall_back_to_vi_and_mid():
    req = _req(language="fr", level="wizard")
    assert req.lang() == "vi" and req.seniority() is SeniorityLevel.mid
    assert _req(language="EN-us").lang() == "en"
    assert _req(level=" Senior ").seniority() is SeniorityLevel.senior
    assert _req(level=None).seniority() is SeniorityLevel.mid


def test_duplicates_of_existing_questions_are_dropped_casefolded():
    existing = ["  bạn đã ĐO chất lượng truy xuất   của pipeline rag thế nào?  ", "Bạn xử lý thế nào khi trễ hạn?"]
    _, got = _run(existing=existing)
    assert [q.text for q in got] == [
        "Khi recall giảm, bạn xử lý ra sao?",
        "Bạn sẽ triển khai dịch vụ lên Kubernetes theo cách nào?",
        "Kể về lần bạn bất đồng ý kiến với đồng đội.",
    ]  # fewer than five come back; the model is not called again


def test_a_duplicate_inside_the_batch_is_dropped_once():
    qs = _five()
    qs[1] = _item("qa", "BẠN ĐÃ ĐO chất lượng truy xuất của pipeline RAG thế nào?")
    fake, got = _run(_Fake(questions=qs))
    assert len(got) == 4 and fake.agents().count("suggest_questions") == 1


def test_bad_competency_gets_the_default_for_its_tag():
    qs = [_item("qa", "A?", competency="nonsense"), _item("behavioral", "B?", competency=""),
          _item("qa", "C?", competency=" Domain_Knowledge ")]
    _, got = _run(_Fake(questions=qs))
    assert {q.text: q.competency for q in got} == {
        "A?": ScoreColumn.technical_depth, "C?": ScoreColumn.domain_knowledge, "B?": ScoreColumn.communication,
    }


def test_extra_questions_beyond_the_quota_and_unknown_tags_are_dropped():
    qs = [_item("qa", f"Q{i}?") for i in range(5)] + [_item("coding", "X?"), _item("behavioral", "B?")]
    _, got = _run(_Fake(questions=qs))
    assert [q.text for q in got] == ["Q0?", "Q1?", "Q2?", "B?"]


def test_empty_text_is_dropped_and_long_text_cut():
    qs = [_item("qa", "   "), _item("qa", "x " * 800), _item("behavioral", "B?")]
    _, got = _run(_Fake(questions=qs))
    assert len(got) == 2 and len(got[0].text) <= MAX_TEXT_CHARS and got[1].text == "B?"


def test_expected_is_at_most_three_short_points_without_semicolons():
    qs = [_item("qa", "A?", expected=["một; hai", " ", "ba", "bốn", "năm"]), _item("qa", "B?", expected="chỉ một ý"),
          _item("qa", "C?", expected=[])]
    _, got = _run(_Fake(questions=qs))
    assert [q.expected for q in got] == ["một, hai; ba; bốn", "chỉ một ý", ""]


def test_cv_analysis_failure_still_gives_questions_from_the_jd():
    fake, got = _run(_Fake(cv_error=RuntimeError("boom")))
    assert len(got) == 5
    user = fake.calls[-1][1][1]["content"]
    assert _JD in user and "no CV analysis available" in user and "[verified]" not in user


def test_empty_cv_skips_the_analysis_and_uses_the_jd():
    fake, got = _run(cv="  ")
    assert len(got) == 5 and fake.agents() == ["suggest_questions"]
    assert _JD in fake.calls[0][1][1]["content"]


def test_cv_with_no_verified_evidence_says_none():
    fake, _ = _run(_Fake(grounding=CvGrounding(required_skills=["RAG"])))
    assert "=== CV EVIDENCE (checked quotes) ===\n(none)" in fake.calls[-1][1][1]["content"]


def test_the_jd_is_cut_to_the_input_limit_when_there_is_no_analysis():
    fake, _ = _run(cv="", jd="j" * (sg.MAX_INPUT_CHARS + 5000))
    assert fake.calls[0][1][1]["content"].count("j") == sg.MAX_INPUT_CHARS


def test_model_failure_returns_none_and_never_raises():
    _, got = _run(_Fake(suggest_error=RuntimeError("down")))
    assert got is None


def test_unusable_answer_returns_none():
    assert _run(_Fake(raw=object()))[1] is None  # not a batch at all
    assert _run(_Fake(questions=[]))[1] is None  # no question
    assert _run(_Fake(questions=[_item("qa", " "), _item("other", "X?")]))[1] is None  # none survives the checks
    assert _run(_Fake(questions=[_item("qa", "Q?")]), existing=["q?"])[1] is None  # all duplicates


def test_existing_list_is_capped_in_the_prompt():
    existing = [f"Câu số {i}?" for i in range(sg.MAX_EXISTING + 10)]
    fake, _ = _run(existing=existing)
    user = fake.calls[-1][1][1]["content"]
    assert f"Câu số {sg.MAX_EXISTING - 1}?" in user and f"Câu số {sg.MAX_EXISTING}?" not in user


def test_suggest_messages_without_plan_and_existing():
    user = suggest_messages(_req(existing=[" "]), None)[1]["content"]
    assert "=== QUESTIONS HR ALREADY HAS ===\n(none)" in user and "SENIORITY LEVEL: mid" in user


def test_log_has_ids_and_counts_never_candidate_text(caplog):
    qs = _five()
    qs[0]["text"] = "Câu về SECRETQUESTIONWORD?"
    fake = _Fake(questions=qs)
    with caplog.at_level(logging.INFO):
        suggest_questions(
            _req(cv=_CV + _SECRET_CV, jd=_JD + _SECRET_JD, existing=["SECRETEXISTINGWORD?"]),
            fake, interview_id="suggest-s1",
        )
        suggest_questions(_req(), _Fake(suggest_error=RuntimeError("SECRETERRORWORD " + _CV)), interview_id="s2")
    line = next(r.getMessage() for r in caplog.records if "suggest_questions:" in r.getMessage() and "s1" in r.getMessage())
    assert "outcome=ok" in line and "qa=3" in line and "behavioral=2" in line and "existing=1" in line
    failed = next(r.getMessage() for r in caplog.records if "outcome=failed:RuntimeError" in r.getMessage())
    assert "interview=s2" in failed
    for word in ("SECRET", "RAG", "Kubernetes", "Python", "Bạn"):
        assert word not in caplog.text
