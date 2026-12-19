"""The model steps: masking the school, and checking every quote against the CV."""

import pytest

from app.agents.ranking.models import Criteria, Jd
from app.agents.ranking.reading import (
    MASK,
    ExtractRead,
    SchoolRead,
    SkillRead,
    mask_school,
    read_school,
    verified_skills,
)
from test.ranking.fakes import FakeClient, cand, cv

CV = cv("Hanoi University of Science and Technology (HUST), BSc Computer Science, 2018",
        "Summary\nHUST graduate who worked at FPT Software for 2 years.")


def test_the_school_line_goes_whole_so_an_acronym_beside_it_cannot_leak():
    out, hits = mask_school(CV, ["Hanoi University of Science and Technology"], keyword_fallback=False)
    assert hits == 1
    assert "HUST)" not in out and "Hanoi" not in out and MASK in out
    assert "FastAPI" in out  # experience is untouched


def test_every_line_that_names_the_school_is_masked():
    out, hits = mask_school(CV, ["HUST"], keyword_fallback=False)
    assert hits == 2 and "HUST" not in out
    assert "FPT Software" not in out  # the summary line named it too


def test_an_unrelated_employer_line_is_not_masked_by_a_school_name_that_is_not_in_it():
    out, _ = mask_school(CV, ["Hanoi University of Science and Technology"], keyword_fallback=False)
    assert "Acme" in out


def test_the_keyword_fallback_masks_institution_lines_only():
    out, hits = mask_school(CV, [], keyword_fallback=True)
    assert hits == 0
    assert "Hanoi" not in out and "Acme" in out and "FPT Software" in out
    out2, _ = mask_school("Phân tích thị trường 2 năm\nTrường Đại học Bách Khoa Hà Nội", [], keyword_fallback=True)
    assert out2.split("\n")[0].startswith("Phân tích thị trường") and out2.split("\n")[1] == MASK


def test_read_school_drops_a_quote_that_is_not_in_the_cv():
    c = cand("c1", cv_text=CV)
    fake = FakeClient(schools={"c1": SchoolRead(school="Stanford", quote="Stanford University, PhD")})
    got, err = read_school(fake, c, Criteria(), interview_id="rank-s-c1")
    assert got is None and err is None


def test_read_school_keeps_a_verified_school_and_a_match_only_from_hr_list():
    c = cand("c1", cv_text=CV)
    crit = Criteria.model_validate({"school": {"enabled": True, "top_schools": ["Dai hoc Bach khoa Ha Noi"]}})
    ok = FakeClient(schools={"c1": SchoolRead(school="Hanoi University of Science and Technology", quote="Hanoi University of Science and Technology (HUST)", matched="dai hoc bach khoa ha noi")})
    got, _ = read_school(ok, c, crit, interview_id="rank-s-c1")
    assert got is not None and got.matched == "Dai hoc Bach khoa Ha Noi"  # canonical spelling of HR's entry
    bad = FakeClient(schools={"c1": SchoolRead(school="Hanoi University of Science and Technology", quote="Hanoi University of Science and Technology (HUST)", matched="MIT")})
    got, _ = read_school(bad, c, crit, interview_id="rank-s-c1")
    assert got is not None and got.matched == ""  # a model's invented list entry never counts


def test_read_school_without_the_switch_never_matches_and_sends_no_list():
    c = cand("c1", cv_text=CV)
    crit = Criteria.model_validate({"school": {"enabled": False, "top_schools": ["HUST"]}})
    fake = FakeClient(schools={"c1": SchoolRead(school="HUST", quote="HUST", matched="HUST")})
    got, _ = read_school(fake, c, crit, interview_id="rank-s-c1")
    assert got is not None and got.matched == ""
    assert "LIST:" not in fake.user_texts("s")[0]


def test_read_school_reports_the_error_type_only():
    fake = FakeClient(fail=[("s", "c1")])
    got, err = read_school(fake, cand("c1", cv_text=CV), Criteria(), interview_id="rank-s-c1")
    assert got is None and err == "RuntimeError"


JD = Jd(must_have=["FastAPI", "PostgreSQL", "Docker"], text="x")


def test_an_evidenced_skill_needs_a_quote_found_in_the_cv():
    ext = ExtractRead(must_have=[
        SkillRead(skill="FastAPI", status="evidenced", quote="Built the booking API with FastAPI"),
        SkillRead(skill="PostgreSQL", status="evidenced", quote="Led a team of 40 engineers"),  # invented
        SkillRead(skill="Docker", status="listed_only"),
    ])
    rows = {r.skill: r for r in verified_skills(JD, ext, CV)}
    assert rows["FastAPI"].status == "evidenced" and rows["FastAPI"].quote
    assert "PostgreSQL" not in rows  # dropped, not kept as evidenced
    assert rows["Docker"].status == "listed_only" and rows["Docker"].quote == ""


def test_unknown_and_repeated_skills_are_ignored_and_the_order_follows_the_jd():
    ext = ExtractRead(must_have=[
        SkillRead(skill="docker", status="absent"),
        SkillRead(skill="Kubernetes", status="evidenced", quote="Docker"),
        SkillRead(skill="DOCKER", status="evidenced", quote="Docker"),
        SkillRead(skill="fastapi", status="listed_only"),
    ])
    rows = verified_skills(JD, ext, CV)
    assert [r.skill for r in rows] == ["FastAPI", "Docker"]
    assert rows[1].status == "absent"  # the first answer for a skill wins


def test_no_extract_means_no_rows():
    assert verified_skills(JD, None, CV) == []


LONG = ("Backend developer with 3 years of experience building the booking API with FastAPI and PostgreSQL on Docker for a "
        "ticketing platform, serving 30 endpoints. Education: Hanoi University of Science and Technology (HUST), BSc "
        "Computer Science 2018. Skills: Python, FastAPI, PostgreSQL, Docker, Kubernetes, CI/CD, monitoring with Grafana.")


def test_a_one_paragraph_cv_keeps_its_content_when_the_school_is_masked():
    assert "\n" not in LONG and len(LONG) > 240
    out, hits = mask_school(LONG, ["Hanoi University of Science and Technology"], keyword_fallback=False)
    assert hits == 1 and "Hanoi" not in out and MASK in out
    assert "FastAPI" in out and "Kubernetes" in out and "Backend developer" in out


def test_a_one_paragraph_cv_without_a_verified_school_masks_the_words_around_the_keyword():
    out, _ = mask_school(LONG, [], keyword_fallback=True)
    assert "Hanoi" not in out and "University" not in out and "FastAPI" in out and "Kubernetes" in out


def test_a_name_the_regex_cannot_find_masks_the_whole_long_line_rather_than_leaking():
    # quote_in_cv ignores punctuation, so "Hanoi, University" is found in the line; a literal pattern would not find it
    out, hits = mask_school(LONG.replace("Hanoi University", "Hanoi-University"), ["Hanoi University of Science and Technology"],
                            keyword_fallback=False)
    assert hits == 1 and "Hanoi" not in out


def test_a_school_name_found_in_the_cv_is_enough_when_the_quote_was_copied_loosely():
    c = cand("c1", cv_text=CV)
    loose = SchoolRead(school="Hanoi University of Science and Technology", quote="HUST Hanoi, Computer Engineering degree",
                       matched="")
    got, err = read_school(FakeClient(schools={"c1": loose}), c, Criteria(), interview_id="rank-s-c1")
    assert err is None and got is not None and got.school.startswith("Hanoi University")


def test_an_answer_with_nothing_found_in_the_cv_is_asked_once_more_then_dropped():
    fake = FakeClient(schools={"c1": SchoolRead(school="Stanford", quote="Stanford University, PhD")})
    got, err = read_school(fake, cand("c1", cv_text=CV), Criteria(), interview_id="rank-s-c1")
    assert got is None and err is None and len(fake.calls) == 2


def test_a_cv_that_states_no_school_is_not_asked_twice():
    fake = FakeClient()  # answers an empty school
    got, err = read_school(fake, cand("c1", cv_text="Self-taught developer, 4 years of FastAPI work."), Criteria(), interview_id="rank-s-c1")
    assert got is None and err is None and len(fake.calls) == 1


def test_an_empty_answer_for_a_cv_that_names_a_school_is_asked_once_more():
    sch = SchoolRead(school="Hanoi University of Science and Technology", quote="Hanoi University of Science and Technology")
    calls = iter([SchoolRead(), sch])

    class Twice(FakeClient):
        def call(self, agent, messages, result_type, *, interview_id=None):
            self.calls.append((agent, "s", "c1", messages[-1]["content"]))
            return next(calls)

    fake = Twice()
    got, err = read_school(fake, cand("c1", cv_text=CV), Criteria(), interview_id="rank-s-c1")
    assert err is None and got is not None and len(fake.calls) == 2


HR = ["Đại học Bách khoa TP.HCM", "Đại học Công nghệ - ĐHQGHN"]


def test_the_code_matches_the_school_to_hr_list_even_when_the_model_left_it_empty():
    from app.agents.ranking.reading import match_hr_list
    assert match_hr_list(HR, ["Đại học Bách khoa TP.HCM"], "") == HR[0]
    assert match_hr_list(HR, ["đại học bách khoa tp.hcm"], "") == HR[0]  # case and punctuation do not matter
    assert match_hr_list(HR, ["Đại học Công nghệ - ĐHQGHN"], "") == HR[1]


def test_an_acronym_the_cv_gives_for_the_school_can_be_the_hr_entry():
    from app.agents.ranking.reading import match_hr_list
    assert match_hr_list(["HUST", "MIT"], ["Hanoi University of Science and Technology", "HUST"], "") == "HUST"


@pytest.mark.parametrize("entry,school", [
    ("Hanoi University", "Hanoi University of Science and Technology"),   # the entry is only the start of the name
    ("Đại học Bách khoa", "Đại học Bách khoa Đà Nẵng"),
    ("Đại học Bách khoa TP.HCM", "Đại học Bách khoa Hà Nội"),
    ("Harvard University", "University of Danang"),                          # another school is named in the quote only
])
def test_a_school_is_not_the_hr_entry_when_the_entry_is_only_part_of_its_name(entry, school):
    from app.agents.ranking.reading import match_hr_list
    assert match_hr_list([entry], [school], "") == ""


def test_the_model_pick_counts_for_an_abbreviation_only_when_it_is_an_entry_of_the_list():
    from app.agents.ranking.reading import match_hr_list
    assert match_hr_list(HR, ["BK TPHCM"], "đại học bách khoa tp.hcm") == HR[0]
    assert match_hr_list(HR, ["BK TPHCM"], "MIT") == ""
    assert match_hr_list([], ["x"], "x") == ""


def test_a_quote_that_names_another_school_does_not_earn_the_boost():
    sch = SchoolRead(school="University of Danang", quote="Exchange at Harvard University; BSc University of Danang")
    c = cand("a", cv_text="Exchange at Harvard University; BSc University of Danang\nBuilt services")
    crit = Criteria.model_validate({"school": {"enabled": True, "top_schools": ["Harvard University"]}})
    got, _ = read_school(FakeClient(schools={"a": sch}), c, crit, interview_id="rank-s-a")
    assert got is not None and got.matched == ""


def test_the_schema_the_model_gets_caps_the_alias_list():
    """An open list can run to the token limit (measured); the cap goes into the JSON schema."""
    assert SchoolRead.model_json_schema()["properties"]["aliases"]["maxItems"] == 3


def test_the_prompts_say_that_naming_tools_or_following_a_course_is_not_real_use():
    from app.agents.ranking.reading import _extract_messages, _fit_messages
    jd = Jd(text="x", must_have=["FastAPI"])
    for text in (_extract_messages(jd, Criteria(), "cv")[-1]["content"], _fit_messages(jd, "cv")[-1]["content"]):
        assert "concrete" in text and "tutorial" in text
