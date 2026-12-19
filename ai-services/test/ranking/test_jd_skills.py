"""Must-haves read from the JD when the caller sends none, and the missing must-haves reported per candidate."""

import pytest

from app.agents.ranking import jd_skills
from app.agents.ranking.models import CompareRequest, Criteria, Jd
from app.agents.ranking.reading import ExtractRead, SkillRead
from app.agents.ranking.service import compare_candidates, rank_candidates
from test.ranking.fakes import FakeClient, cand, request

JD_TEXT = "We need strong Python and Docker. Experience with Lang Graph or similar is required. Azure is a plus. Team player."
NO_MUST = {"position": "AI", "text": JD_TEXT, "must_have": [], "language": "en"}


@pytest.fixture(autouse=True)
def _fresh_cache():
    jd_skills.clear_cache()
    yield
    jd_skills.clear_cache()


def j_calls(fake):
    return [c for c in fake.calls if c[1] == "j"]


def ev(*names):
    return ExtractRead(must_have=[SkillRead(skill=n, status="evidenced", quote="Built the booking API with FastAPI") for n in names])


def test_the_must_haves_are_read_from_the_jd_when_the_caller_sends_none():
    fake = FakeClient(fits={"a": 70}, jd_must_have=["Python", "Docker", "LangGraph"])
    resp = rank_candidates(request([cand("a")], jd=NO_MUST), fake)
    assert resp.meta.must_have == ["Python", "Docker", "LangGraph"] and resp.meta.must_have_source == "jd"
    assert len(j_calls(fake)) == 1
    assert len(fake.user_texts("x")) == 1  # the skill reading now runs, which it did not without must-haves


def test_a_skill_the_model_invents_is_dropped_and_a_split_name_is_kept():
    fake = FakeClient(fits={"a": 70}, jd_must_have=["Python", "Kubernetes", "LangGraph", "python", "Docker"])
    resp = rank_candidates(request([cand("a")], jd=NO_MUST), fake)
    assert resp.meta.must_have == ["Python", "LangGraph", "Docker"]  # not in the JD: Kubernetes; repeated: python


def test_the_callers_must_haves_win_and_the_jd_is_not_read():
    fake = FakeClient(fits={"a": 70}, jd_must_have=["Python"])
    resp = rank_candidates(request([cand("a")]), fake)
    assert j_calls(fake) == [] and resp.meta.must_have_source == "request" and resp.meta.must_have == ["FastAPI", "PostgreSQL"]


def test_the_same_jd_is_read_once():
    fake = FakeClient(fits={"a": 70, "b": 70}, jd_must_have=["Python"])
    rank_candidates(request([cand("a")], jd=NO_MUST), fake)
    rank_candidates(request([cand("b")], jd=NO_MUST), fake)
    assert len(j_calls(fake)) == 1


def test_a_failed_jd_reading_is_a_warning_and_the_ranking_goes_on():
    fake = FakeClient(fits={"a": 70}, fail=[("j", "jd")])
    resp = rank_candidates(request([cand("a")], jd=NO_MUST), fake)
    assert "must_have_unavailable" in resp.meta.warnings and resp.meta.must_have_source == "none"
    assert resp.ranking[0].meets_must_have is None and fake.user_texts("x") == []
    again = FakeClient(fits={"a": 70}, jd_must_have=["Python"])  # a failure is not remembered
    assert rank_candidates(request([cand("a")], jd=NO_MUST), again).meta.must_have == ["Python"]


def test_a_jd_with_no_must_haves_says_none_without_a_warning():
    resp = rank_candidates(request([cand("a")], jd=NO_MUST), FakeClient(fits={"a": 70}, jd_must_have=[]))
    assert resp.meta.must_have_source == "none" and "must_have_unavailable" not in resp.meta.warnings


def test_no_jd_text_makes_no_call():
    fake = FakeClient(fits={"a": 70})
    rank_candidates(request([cand("a")], jd={"position": "x", "text": "", "must_have": []}), fake)
    assert j_calls(fake) == []


def test_each_candidate_lists_the_must_haves_the_cv_does_not_show():
    ext = {"a": ev("FastAPI", "PostgreSQL"),
           "b": ExtractRead(must_have=[SkillRead(skill="FastAPI", status="evidenced", quote="Built the booking API with FastAPI"),
                                       SkillRead(skill="PostgreSQL", status="listed_only")]),
           "c": ExtractRead(must_have=[SkillRead(skill="FastAPI", status="evidenced", quote="not in this cv at all")])}
    resp = rank_candidates(request([cand("a"), cand("b"), cand("c")]), FakeClient(fits={"a": 80, "b": 70, "c": 60}, extracts=ext))
    by = {r.candidate_id: r for r in resp.ranking}
    assert (by["a"].missing_must_have, by["a"].meets_must_have) == ([], True)
    assert (by["b"].missing_must_have, by["b"].meets_must_have) == (["PostgreSQL"], False)
    assert by["c"].missing_must_have == ["FastAPI", "PostgreSQL"] and by["c"].meets_must_have is False  # the invented quote is dropped
    assert "missing: PostgreSQL" in by["b"].explanation.one_line


def test_it_cannot_be_said_when_the_cv_or_the_skill_reading_is_not_available():
    fake = FakeClient(fits={"a": 70, "b": 70}, fail=[("x", "b")], extracts={"a": ev("FastAPI", "PostgreSQL")})
    resp = rank_candidates(request([cand("a"), cand("b"), cand("c", cv_text="")]), fake)
    by = {r.candidate_id: r for r in resp.ranking}
    assert by["a"].meets_must_have is True
    assert by["b"].meets_must_have is None and by["b"].missing_must_have == []  # the skill reading failed
    assert by["c"].meets_must_have is None  # no CV to judge


def test_the_missing_line_is_in_the_language_of_the_jd():
    jd = {**NO_MUST, "language": "vi", "must_have": ["FastAPI"]}
    resp = rank_candidates(request([cand("a")], jd=jd), FakeClient(fits={"a": 70}))
    assert "thiếu: FastAPI" in resp.ranking[0].explanation.one_line


def test_a_comparison_names_what_each_candidate_misses():
    ext = {"a": ev("FastAPI"), "b": ev("FastAPI", "PostgreSQL")}
    fake = FakeClient(fits={"a": 70, "b": 70}, extracts=ext)
    req = CompareRequest(jd=Jd(text="x", must_have=["FastAPI", "PostgreSQL"]), criteria=Criteria(), a=cand("a"), b=cand("b"))
    got = compare_candidates(req, fake)
    assert got.missing_must_have == {"a": ["PostgreSQL"], "b": []}


def test_the_jd_is_read_for_a_comparison_too():
    fake = FakeClient(fits={"a": 70, "b": 70}, jd_must_have=["Python"])
    req = CompareRequest(jd=Jd.model_validate(NO_MUST), criteria=Criteria(), a=cand("a"), b=cand("b"))
    compare_candidates(req, fake)
    assert len(j_calls(fake)) == 1
