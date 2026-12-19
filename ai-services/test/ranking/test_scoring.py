"""Scoring and ordering are pure code: weights, missing components, tiers, ties, near ties."""

import random

import pytest

from app.agents.ranking.models import Weights
from app.agents.ranking.scoring import (
    MISSING_TIER,
    NEAR_TIE,
    Scored,
    assign_tiers,
    base_score,
    confidence,
    final_stage,
    near_ties,
    normalised_weights,
    order,
    score_all,
    to_100,
)

W = normalised_weights(Weights())


def s(cid, interview=None, oa=None, cv_fit=None, stage=None, **kw):
    return Scored(candidate_id=cid, interview=interview, oa=oa, cv_fit=cv_fit, stage=stage, **kw)


def test_default_weights_sum_to_one():
    assert W == pytest.approx({"interview": 0.45, "oa": 0.15, "cv_fit": 0.40})


def test_weights_are_normalised():
    w = normalised_weights(Weights(interview=2, oa=1, cv_fit=1))
    assert w == pytest.approx({"interview": 0.5, "oa": 0.25, "cv_fit": 0.25})


def test_score_is_the_weighted_mean():
    assert base_score(s("a", 0.8, 0.6, 0.9), W) == pytest.approx(0.45 * 0.8 + 0.15 * 0.6 + 0.40 * 0.9)


def test_a_missing_component_shares_its_weight_never_counts_as_zero():
    full = base_score(s("a", 0.8, 0.6, 0.9), W)
    no_oa = base_score(s("a", 0.8, None, 0.9), W)
    assert no_oa == pytest.approx((0.45 * 0.8 + 0.40 * 0.9) / 0.85)
    assert no_oa > full - 0.05  # a zero would drop it by 0.09 (0.15 * 0.6)


def test_nothing_present_scores_zero():
    assert base_score(s("a"), W) == 0.0


def test_present_components_with_zero_weight_use_equal_weights():
    only_cv = normalised_weights(Weights(interview=1, oa=0, cv_fit=0))
    assert base_score(s("a", None, 0.6, 0.8), only_cv) == pytest.approx(0.7)


def test_boosts_add_to_the_raw_score_and_to_100_is_clipped():
    a = s("a", 1.0, 1.0, 1.0, school_boost=0.04, custom_boost=0.05)
    score_all([a], W)
    assert a.raw == pytest.approx(1.09)
    assert to_100(a.raw) == 100
    assert to_100(-0.2) == 0
    assert to_100(0.5049) == 50


def test_order_breaks_ties_on_the_id_whatever_the_request_order():
    items = [s(c, 0.5, 0.5, 0.5) for c in "dbca"]
    for it in items:
        it.raw = 0.5
    for _ in range(5):
        random.shuffle(items)
        assert [x.candidate_id for x in order(items)] == ["a", "b", "c", "d"]


def test_order_uses_the_unrounded_score():
    a, b = s("a"), s("b")
    a.raw, b.raw = 0.5041, 0.5049  # both are 50 on the 0-100 scale
    assert to_100(a.raw) == to_100(b.raw)
    assert [x.candidate_id for x in order([a, b])] == ["b", "a"]


def test_final_stage_is_the_highest_stage_with_an_interview_score():
    assert final_stage([s("a", 0.5, stage=2), s("b", 0.5, stage=3), s("c", None, stage=3)]) == 3
    assert final_stage([s("a", None, stage=3)]) is None


def test_lower_stage_and_no_interview_are_listed_after():
    items = [s("final", 0.5, stage=3), s("early", 0.9, stage=2), s("none", None, 0.9, 0.9)]
    mixed = assign_tiers(items)
    assert mixed is True
    assert [i.tier for i in items] == [0, 1, MISSING_TIER]
    assert "not_final_stage" in items[1].flags and "interview_missing" in items[2].flags


def test_a_batch_without_any_interview_is_one_tier_with_a_flag():
    items = [s("a", None, 0.7, 0.7), s("b", None, 0.6, 0.6)]
    assert assign_tiers(items) is False
    assert [i.tier for i in items] == [0, 0]
    assert all("interview_missing" in i.flags for i in items)


def test_same_stage_is_not_mixed():
    items = [s("a", 0.5, stage=3), s("b", 0.6, stage=3)]
    assert assign_tiers(items) is False and [i.tier for i in items] == [0, 0]


def test_tier_beats_score_in_the_order():
    hi_late = s("late", 0.1, stage=3)
    hi_late.raw = 0.2
    lo_early = s("early", 0.9, stage=2)
    lo_early.raw = 0.9
    assign_tiers([hi_late, lo_early])
    assert [x.candidate_id for x in order([lo_early, hi_late])] == ["late", "early"]


def test_near_ties_stay_inside_their_tier_and_use_the_unrounded_gap():
    a, b, c, d = s("a"), s("b"), s("c"), s("d")
    a.raw, b.raw, c.raw, d.raw = 0.700, 0.700 + NEAR_TIE - 0.0001, 0.700 + NEAR_TIE, 0.705
    d.tier = 1
    ties = near_ties(order([a, b, c, d]))
    assert ties["a"] == ["b"]  # c is exactly NEAR_TIE away: not close; d is in another tier
    assert ties["d"] == []


def test_confidence_bands():
    assert [confidence(g) for g in (0.2, 0.10, 0.07, 0.05, 0.04)] == ["high", "high", "medium", "medium", "low"]


def test_each_earlier_round_is_its_own_tier_so_the_furthest_round_comes_first():
    items = [s("r1", 0.9, stage=1), s("r3", 0.2, stage=3), s("r2", 0.5, stage=2), s("none", None, 0.9, 0.9)]
    assign_tiers(items)
    for it in items:
        it.raw = {"r1": 0.9, "r3": 0.2, "r2": 0.5, "none": 0.95}[it.candidate_id]
    assert [x.candidate_id for x in order(items)] == ["r3", "r2", "r1", "none"]
    assert [x.tier for x in order(items)] == [0, 1, 2, MISSING_TIER]
