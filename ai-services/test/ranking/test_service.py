"""The ranking and the comparison end to end with a scripted model: formula, switches, masking, failures, tiers."""

import random

import pytest

from app.agents.ranking.models import CompareRequest, Criteria, Jd
from app.agents.ranking.reading import ExtractRead, SchoolRead, SkillRead
from app.agents.ranking.service import MAX_FAILED_SHARE, RankingUnavailable, compare_candidates, rank_candidates
from test.ranking.fakes import FakeClient, cand, cv, request

SCHOOL_LINE = "Hanoi University of Science and Technology, BSc Computer Science, 2018"
HR_LIST = ["Hanoi University of Science and Technology"]


def school(cid_to_matched: dict[str, str]) -> dict[str, SchoolRead]:
    return {
        c: SchoolRead(school="Hanoi University of Science and Technology", quote="Hanoi University of Science and Technology", matched=m)
        for c, m in cid_to_matched.items()
    }


def ids(resp):
    return [r.candidate_id for r in resp.ranking]


def test_the_default_formula_orders_the_batch():
    fake = FakeClient(fits={"a": 80, "b": 60, "c": 90})
    req = request([cand("a", interview=80, oa=60), cand("b", interview=70, oa=70), cand("c", interview=50, oa=90)])
    resp = rank_candidates(req, fake)
    # a: .55*.8+.20*.6+.25*.8=.76  b: .55*.7+.20*.7+.25*.6=.675  c: .55*.5+.20*.9+.25*.9=.68 (c ahead of b by the unrounded score)
    assert ids(resp) == ["a", "c", "b"]
    assert [r.score_100 for r in resp.ranking] == [76, 68, 68]
    assert [r.rank for r in resp.ranking] == [1, 2, 3]
    assert resp.meta.weights_used == {"interview": 0.55, "oa": 0.20, "cv_fit": 0.25}
    assert resp.meta.school_applied is False


def test_the_order_does_not_depend_on_the_order_of_the_request():
    cands = [cand(f"c{i}", interview=60 + i, oa=50 + 2 * i) for i in range(8)]
    fits = {f"c{i}": 40 + 5 * i for i in range(8)}
    base = ids(rank_candidates(request(cands), FakeClient(fits=fits)))
    for seed in range(4):
        shuffled = cands[:]
        random.Random(seed).shuffle(shuffled)
        assert ids(rank_candidates(request(shuffled), FakeClient(fits=fits))) == base


def test_the_school_boost_is_off_by_default_even_when_the_school_is_in_the_list():
    fake = FakeClient(fits={"a": 70, "b": 70}, schools=school({"a": "Hanoi University of Science and Technology"}))
    req = request([cand("a", interview=70, oa=70, cv_text=cv(SCHOOL_LINE)), cand("b", interview=70, oa=70)],
                  criteria={"school": {"top_schools": HR_LIST}})  # enabled not set
    resp = rank_candidates(req, fake)
    assert all(r.components.school_boost == 0 for r in resp.ranking)
    assert resp.meta.school_applied is False
    assert all("school_not_found" not in r.flags for r in resp.ranking)


def test_the_school_boost_applies_to_a_verified_match_and_flips_a_close_pair():
    fits = {"a": 70, "b": 71}
    plain = FakeClient(fits=fits, schools=school({"a": "Hanoi University of Science and Technology"}))
    cands = [cand("a", interview=70, oa=70, cv_text=cv(SCHOOL_LINE)), cand("b", interview=70, oa=70)]
    off = rank_candidates(request(cands, criteria={"school": {"enabled": False, "top_schools": HR_LIST}}), plain)
    on = rank_candidates(request(cands, criteria={"school": {"enabled": True, "top_schools": HR_LIST, "boost": 0.04}}),
                         FakeClient(fits=fits, schools=school({"a": "Hanoi University of Science and Technology"})))
    assert ids(off) == ["b", "a"]
    assert ids(on) == ["a", "b"]
    top = on.ranking[0]
    assert top.components.school_boost == 0.04 and any("top-school" in d for d in top.explanation.details)
    assert on.meta.school_applied is True


def test_the_boost_applies_even_when_the_model_left_the_match_empty():
    fake = FakeClient(fits={"a": 70}, schools=school({"a": ""}))  # the code matches the school to HR's list
    resp = rank_candidates(request([cand("a", cv_text=cv(SCHOOL_LINE))],
                                   criteria={"school": {"enabled": True, "top_schools": HR_LIST}}), fake)
    assert resp.ranking[0].components.school_boost == 0.04 and "school_not_found" not in resp.ranking[0].flags


def test_a_school_that_is_not_in_the_list_gets_no_boost_even_if_the_model_names_another_entry():
    fake = FakeClient(fits={"a": 70}, schools=school({"a": "MIT"}))  # "MIT" is not an entry of HR's list
    resp = rank_candidates(request([cand("a", cv_text=cv(SCHOOL_LINE))],
                                   criteria={"school": {"enabled": True, "top_schools": ["Some Other University"]}}), fake)
    assert resp.ranking[0].components.school_boost == 0 and "school_not_found" not in resp.ranking[0].flags


@pytest.mark.parametrize("enabled", [False, True])
def test_the_scoring_calls_never_see_the_school(enabled):
    fake = FakeClient(fits={"a": 70, "b": 70}, schools=school({"a": "Hanoi University of Science and Technology"}),
                      extracts={"a": ExtractRead()})
    crit = {"school": {"enabled": enabled, "top_schools": HR_LIST}}
    rank_candidates(request([cand("a", cv_text=cv(SCHOOL_LINE)), cand("b", cv_text=cv(SCHOOL_LINE))], criteria=crit), fake)
    for kind in ("f", "x"):
        for text in fake.user_texts(kind):
            assert "Hanoi" not in text and "Science and Technology" not in text


def test_when_the_school_read_fails_the_school_still_does_not_reach_the_scoring_calls():
    fake = FakeClient(fits={"a": 70}, fail=[("s", "a")])
    resp = rank_candidates(request([cand("a", cv_text=cv(SCHOOL_LINE))],
                                   criteria={"school": {"enabled": True, "top_schools": HR_LIST}}), fake)
    assert all("Hanoi" not in t for t in fake.user_texts("f") + fake.user_texts("x"))
    assert "school_not_found" in resp.ranking[0].flags
    assert resp.ranking[0].components.school_boost == 0


def test_a_school_flag_only_shows_when_the_switch_is_on():
    fake = FakeClient(fits={"a": 70}, fail=[("s", "a")])
    resp = rank_candidates(request([cand("a")]), fake)
    assert "school_not_found" not in resp.ranking[0].flags


def test_a_custom_criterion_boosts_only_with_a_quote_found_in_the_cv():
    good = ExtractRead(custom_evidenced=True, custom_quote="Built the booking API with FastAPI")
    made_up = ExtractRead(custom_evidenced=True, custom_quote="Ran the payments platform at Visa")
    fake = FakeClient(fits={"a": 70, "b": 70, "c": 70}, extracts={"a": good, "b": made_up})
    crit = {"custom": {"enabled": True, "text": "payments experience", "boost": 0.05}}
    resp = rank_candidates(request([cand("a"), cand("b"), cand("c")], criteria=crit), fake)
    by = {r.candidate_id: r for r in resp.ranking}
    assert by["a"].components.custom_boost == 0.05
    assert by["b"].components.custom_boost == 0 and by["c"].components.custom_boost == 0


def test_the_custom_criterion_is_not_asked_when_it_is_off():
    fake = FakeClient(fits={"a": 70})
    rank_candidates(request([cand("a")], jd={"text": "x", "must_have": []}, criteria={"custom": {"enabled": False, "text": "x"}}), fake)
    assert fake.user_texts("x") == []


def test_skills_are_returned_only_with_verified_quotes():
    ext = ExtractRead(must_have=[
        SkillRead(skill="FastAPI", status="evidenced", quote="Built the booking API with FastAPI"),
        SkillRead(skill="PostgreSQL", status="evidenced", quote="not in this cv at all"),
    ])
    resp = rank_candidates(request([cand("a")]), FakeClient(fits={"a": 70}, extracts={"a": ext}))
    skills = resp.ranking[0].cv_fit.skills
    assert [(s.skill, s.status) for s in skills] == [("FastAPI", "evidenced")]
    assert "FastAPI" in resp.ranking[0].explanation.one_line


def test_a_failed_cv_read_drops_the_component_and_shares_its_weight():
    cands = [cand(f"c{i}", interview=80, oa=80) for i in range(10)]
    fits = {f"c{i}": 80 for i in range(10)}
    resp = rank_candidates(request(cands), FakeClient(fits=fits, fail=[("f", "c3")]))
    by = {r.candidate_id: r for r in resp.ranking}
    assert "cv_fit_missing" in by["c3"].flags and by["c3"].components.cv_fit is None and by["c3"].cv_fit.score is None
    assert by["c3"].score_100 == 80  # (0.55*.8 + 0.20*.8)/0.75, never pulled down by a zero
    assert all("cv_fit_missing" not in r.flags for r in resp.ranking if r.candidate_id != "c3")


def test_too_many_failed_reads_is_not_ranked():
    n = 10
    limit = int(MAX_FAILED_SHARE * n)  # 3 failures are tolerated
    cands = [cand(f"c{i}") for i in range(n)]
    ok = rank_candidates(request(cands), FakeClient(fail=[("f", f"c{i}") for i in range(limit)]))
    assert len(ok.ranking) == n
    with pytest.raises(RankingUnavailable):
        rank_candidates(request(cands), FakeClient(fail=[("f", f"c{i}") for i in range(limit + 1)]))


def test_an_empty_cv_makes_no_model_call_and_is_flagged_not_counted_as_a_failure():
    fake = FakeClient(fits={"b": 70})
    resp = rank_candidates(request([cand("a", cv_text=""), cand("b")]), fake)
    assert "cv_fit_missing" in {f for r in resp.ranking if r.candidate_id == "a" for f in r.flags}
    assert all(c[2] != "a" for c in fake.calls)


def test_an_empty_cv_with_the_school_switch_on_gets_the_school_flag():
    fake = FakeClient(fits={"b": 70})
    resp = rank_candidates(request([cand("a", cv_text=""), cand("b")],
                                   criteria={"school": {"enabled": True, "top_schools": HR_LIST}}), fake)
    flags = {r.candidate_id: r.flags for r in resp.ranking}
    assert "school_not_found" in flags["a"] and "cv_fit_missing" in flags["a"]
    assert all(c[2] != "a" for c in fake.calls)


def test_a_candidate_without_an_interview_is_listed_after_the_interviewed_ones():
    fake = FakeClient(fits={"a": 20, "b": 100})
    resp = rank_candidates(request([cand("a", interview=30, oa=30), cand("b", interview=None, oa=100)]), fake)
    assert ids(resp) == ["a", "b"]
    assert "interview_missing" in resp.ranking[1].flags


def test_a_lower_stage_is_listed_after_the_final_stage_with_a_warning():
    fake = FakeClient(fits={"a": 30, "b": 100})
    resp = rank_candidates(request([cand("a", interview=40, oa=40, stage=3), cand("b", interview=95, oa=95, stage=2)]), fake)
    assert ids(resp) == ["a", "b"]
    assert "not_final_stage" in resp.ranking[1].flags and "mixed_stages" in resp.meta.warnings


def test_missing_oa_is_flagged_and_mixed_grader_versions_warn():
    g1 = {"model": "m", "prompt_version": "v15"}
    g2 = {"model": "m", "prompt_version": "v16"}
    fake = FakeClient(fits={"a": 70, "b": 70})
    resp = rank_candidates(request([cand("a", oa=None, grader=g1), cand("b", grader=g2)]), fake)
    assert resp.meta.grader_versions == ["v15", "v16"] and resp.meta.warnings == ["mixed_grader_versions"]
    assert "oa_missing" in {f for r in resp.ranking if r.candidate_id == "a" for f in r.flags}


def test_near_ties_are_reported_both_ways():
    fake = FakeClient(fits={"a": 70, "b": 71, "c": 20})
    resp = rank_candidates(request([cand("a"), cand("b"), cand("c")]), fake)
    by = {r.candidate_id: r for r in resp.ranking}
    assert by["a"].near_tie_with == ["b"] and by["b"].near_tie_with == ["a"] and by["c"].near_tie_with == []


def test_the_explanation_follows_the_jd_language():
    en = rank_candidates(request([cand("a")]), FakeClient(fits={"a": 70}))
    vi = rank_candidates(request([cand("a")], jd={"text": "x", "must_have": [], "language": "vi"}), FakeClient(fits={"a": 70}))
    assert "interview 70/100" in en.ranking[0].explanation.one_line
    assert "phỏng vấn 70/100" in vi.ranking[0].explanation.one_line


def test_cost_is_taken_from_the_caller():
    resp = rank_candidates(request([cand("a")]), FakeClient(fits={"a": 70}), cost=lambda: 0.123456)
    assert resp.meta.cost_usd == 0.12346


def test_custom_weights_change_the_order():
    fake_fits = {"a": 90, "b": 10}
    cands = [cand("a", interview=40, oa=40), cand("b", interview=95, oa=95)]  # default: a .60, b .61
    default = rank_candidates(request(cands), FakeClient(fits=fake_fits))
    cv_only = rank_candidates(request(cands, criteria={"weights": {"interview": 0, "oa": 0, "cv_fit": 1}}), FakeClient(fits=fake_fits))
    assert ids(default) == ["b", "a"] and ids(cv_only) == ["a", "b"]


# ---- compare ----

def cmp_req(a, b, **kw):
    return CompareRequest(jd=Jd(text="x", must_have=["FastAPI"], language="en"), criteria=Criteria.model_validate(kw.get("criteria", {})), a=a, b=b)


def test_compare_names_the_higher_score_and_agrees_with_the_ranking():
    a, b = cand("a", interview=80, oa=70), cand("b", interview=60, oa=70)
    fits = {"a": 80, "b": 60}
    cmp = compare_candidates(cmp_req(a, b), FakeClient(fits=fits))
    rank = rank_candidates(request([a, b]), FakeClient(fits=fits))
    assert cmp.winner == "A" and ids(rank)[0] == "a"
    assert cmp.confidence == "high" and any("interview" in r for r in cmp.reasons)
    assert cmp.components.a.interview == 0.8 and cmp.components.b.interview == 0.6
    swapped = compare_candidates(cmp_req(b, a), FakeClient(fits=fits))
    assert swapped.winner == "B"


def test_compare_is_a_tie_under_the_near_tie_gap():
    cmp = compare_candidates(cmp_req(cand("a"), cand("b")), FakeClient(fits={"a": 70, "b": 72}))
    assert cmp.winner == "tie" and cmp.confidence == "low"


def test_compare_explains_a_skill_one_shows_and_the_other_only_lists():
    ev = ExtractRead(must_have=[SkillRead(skill="FastAPI", status="evidenced", quote="Built the booking API with FastAPI")])
    listed = ExtractRead(must_have=[SkillRead(skill="FastAPI", status="listed_only")])
    cmp = compare_candidates(cmp_req(cand("a"), cand("b")), FakeClient(fits={"a": 70, "b": 70}, extracts={"a": ev, "b": listed}))
    assert any("FastAPI" in r and "only lists" in r for r in cmp.reasons)


def test_compare_does_not_answer_when_a_read_failed():
    with pytest.raises(RankingUnavailable):
        compare_candidates(cmp_req(cand("a"), cand("b")), FakeClient(fail=[("f", "b")]))


# ---- one more attempt per model step ----

def test_a_step_that_fails_once_is_tried_again_and_nothing_is_flagged():
    fake = FakeClient(fits={"a": 70}, schools=school({"a": "Hanoi University of Science and Technology"}),
                      flaky=[("f", "a"), ("s", "a")])
    resp = rank_candidates(request([cand("a", cv_text=cv(SCHOOL_LINE))],
                                   criteria={"school": {"enabled": True, "top_schools": HR_LIST}}), fake)
    r = resp.ranking[0]
    assert r.flags == [] and r.components.cv_fit == 0.7 and r.components.school_boost == 0.04


def test_a_step_that_keeps_failing_is_tried_twice_and_counts_toward_the_failure_limit():
    fake = FakeClient(fail=[("f", "a")])
    fake = FakeClient(fits={"b": 70}, fail=[("f", "a")])
    with pytest.raises(RankingUnavailable):  # 1 of 2 lost = 50% > 30%
        rank_candidates(request([cand("a"), cand("b")]), fake)
    assert sum(1 for c in fake.calls if c[1] == "f" and c[2] == "a") == 2


# ---- the batch is read side by side ----

def test_a_batch_takes_about_the_time_of_one_candidate_not_of_all_of_them():
    import time
    n, delay = 12, 0.15
    fake = FakeClient(fits={f"c{i}": 70 for i in range(n)}, delay=delay)
    start = time.monotonic()
    rank_candidates(request([cand(f"c{i}") for i in range(n)]), fake)
    took = time.monotonic() - start
    assert len(fake.calls) >= n * 3  # school, fit and skills for everybody
    assert took < 6 * delay  # one chain is school then fit/skills side by side = 2 calls; one at a time it would be 36 calls = 5.4 s


def test_reading_the_jd_does_not_hold_up_the_school_reads():
    import time
    fake = FakeClient(fits={"a": 70}, jd_must_have=["Python"], delay=0.2)
    start = time.monotonic()
    rank_candidates(request([cand("a")], jd={"position": "x", "text": "Python role", "must_have": []}), fake)
    took = time.monotonic() - start
    assert took < 0.2 * 3 + 0.2  # JD and school together, then fit and skills together: 2 calls long (+ margin), not 4


def test_one_worker_still_finishes_without_a_deadlock():
    fake = FakeClient(fits={"a": 70, "b": 60})
    resp = rank_candidates(request([cand("a"), cand("b")]), fake, workers=1)
    assert [r.candidate_id for r in resp.ranking] == ["a", "b"]
