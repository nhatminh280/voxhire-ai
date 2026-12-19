"""The head-to-head step inside the top group: when it runs, what it can change, and what it can never change."""

import pytest

from app.agents.ranking import refine
from app.agents.ranking.models import Jd
from app.agents.ranking.service import compare_candidates, rank_candidates
from test.ranking.fakes import FakeClient, cand, request
from test.ranking.test_review_fixes import cmp_req, with_stored

JD = Jd(text="x", must_have=["FastAPI"])


def cands(fits):
    return [(cid, f, f"cv of {cid}") for cid, f in fits.items()]


def pair_calls(fake):
    return [c for c in fake.calls if c[1] == "p"]


def test_the_best_cvs_close_together_are_compared_both_ways_and_re_spread_inside_their_range():
    fake = FakeClient(pairs={("a", "b"): "B", ("b", "a"): "A", ("a", "c"): "A", ("c", "a"): "B", ("b", "c"): "A", ("c", "b"): "B"})
    # b beats a and c, a beats c: b .. a .. c; they were 0.90 / 0.91 / 0.88
    got = refine.refine_top(cands({"a": 0.90, "b": 0.91, "c": 0.88}), JD, fake, run_id="r", workers=4)
    assert len(pair_calls(fake)) == 6  # k * (k - 1): every ordered pair
    assert got["b"][0] == pytest.approx(0.91) and got["c"][0] == pytest.approx(0.88)  # the range is kept
    assert got["b"][0] > got["a"][0] > got["c"][0]
    assert got["b"][1:] == (4, 4) and got["c"][1:] == (0, 4)


def test_no_cv_leaves_the_range_it_already_spanned():
    fake = FakeClient()
    fits = {"a": 0.95, "b": 0.90, "c": 0.86, "d": 0.70}
    got = refine.refine_top(cands(fits), JD, fake, run_id="r", workers=4)
    assert "d" not in got  # more than the band below the best: not compared
    assert all(0.86 - 1e-9 <= v[0] <= 0.95 + 1e-9 for v in got.values())


def test_a_judge_that_always_picks_the_first_cv_changes_nothing():
    fake = FakeClient(pairs={(a, b): "A" for a in "abc" for b in "abc" if a != b})
    got = refine.refine_top(cands({"a": 0.90, "b": 0.91, "c": 0.88}), JD, fake, run_id="r", workers=4)
    assert {i: v[0] for i, v in got.items()} == pytest.approx({"a": 0.90, "b": 0.91, "c": 0.88})


def test_the_group_is_capped_so_the_cost_is_bounded():
    fits = {f"c{i:02d}": 0.90 - i * 0.001 for i in range(14)}
    fake = FakeClient()
    got = refine.refine_top(cands(fits), JD, fake, run_id="r", workers=8)
    assert len(got) == refine.TOP and len(pair_calls(fake)) == refine.TOP * (refine.TOP - 1)


def test_nothing_is_compared_when_the_best_cv_stands_alone_or_there_is_one():
    fake = FakeClient()
    assert refine.refine_top(cands({"a": 0.95, "b": 0.60}), JD, fake, run_id="r", workers=4) == {}
    assert refine.refine_top(cands({"a": 0.95}), JD, fake, run_id="r", workers=4) == {}
    assert pair_calls(fake) == []


def test_failed_comparisons_are_skipped_and_all_failing_changes_nothing():
    fake = FakeClient(fail=[("p", "a__b"), ("p", "b__a")])
    got = refine.refine_top(cands({"a": 0.90, "b": 0.89, "c": 0.88}), JD, fake, run_id="r", workers=4)
    assert got["a"][2] == 2 and got["b"][2] == 2 and got["c"][2] == 4  # each made fewer comparisons, none counted as lost
    broken = FakeClient(fail=[("p", f"{a}__{b}") for a in "ab" for b in "ab" if a != b])
    assert refine.refine_top(cands({"a": 0.90, "b": 0.89}), JD, broken, run_id="r", workers=4) == {}


def test_the_ranking_follows_the_comparisons_when_the_fits_are_close():
    pairs = {("a", "b"): "B", ("b", "a"): "A"}  # the judge prefers b in both orders, although a has the higher fit
    cs = [cand("a", interview=70, oa=70), cand("b", interview=70, oa=70)]
    fits = {"a": 90, "b": 88}
    on = rank_candidates(request(cs), FakeClient(fits=fits, pairs=pairs), do_refine=True)
    off = rank_candidates(request(cs), FakeClient(fits=fits, pairs=pairs))  # off by default
    assert [r.candidate_id for r in off.ranking] == ["a", "b"]
    assert [r.candidate_id for r in on.ranking] == ["b", "a"]
    assert any("head to head" in d for d in on.ranking[0].explanation.details)
    assert 0.88 <= on.ranking[0].components.cv_fit <= 0.90  # still inside the range the two CVs spanned


def test_a_candidate_with_a_stored_reading_is_not_compared_again():
    fake = FakeClient(fits={"b": 88})
    a = with_stored(cand("a", interview=70, oa=70), {"cv_fit": 90})
    rank_candidates(request([a, cand("b", interview=70, oa=70)]), fake, do_refine=True)
    assert pair_calls(fake) == []  # only one candidate was read by the model: a group of one


def test_a_comparison_of_two_candidates_does_not_run_the_head_to_head_step():
    fake = FakeClient(fits={"a": 90, "b": 89})
    compare_candidates(cmp_req(cand("a"), cand("b")), fake)
    assert pair_calls(fake) == []


def test_the_step_is_off_unless_asked_for():
    fake = FakeClient(fits={"a": 90, "b": 89})
    rank_candidates(request([cand("a"), cand("b")]), fake)
    assert pair_calls(fake) == []
