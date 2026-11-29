"""cv_tune: folds, hit bit sets, chance draws, the search (cap, ties), pooling and the whole cross-validation, on synthetic
videos (no OEP, no models)."""
import numpy as np
import pytest

from app.proctor.video.features import FaceBox, FrameFeatures
from app.proctor.video.rules import VideoRules
from evaluation.proctor_video import cv_tune as cv
from evaluation.proctor_video import oep
from evaluation.proctor_video.metrics import Event, honest_spans, score, shift_events

FACE = FaceBox(0.35, 0.25, 0.30, 0.40, 0.95)


def frames(seconds, yaw_at=lambda t: 0.0, phone_at=lambda t: 0.0):
    """4 fps, a valid face, the phone score only on every 4th frame (the production stream)."""
    out = []
    for i in range(int(seconds * 4)):
        t = i * 0.25
        out.append(FrameFeatures(ts=t, brightness=120.0, faces=[FACE], yaw=yaw_at(t), pitch=0.0, eye_h=0.0, eye_v=0.0,
                                 phone_score=phone_at(t) if i % 4 == 0 else None, diff_prev=1.0))
    return out


def video(n, gt, seconds=200.0, **kw):
    return cv.Video(f"subject{n}", n, oep.group_of(n), seconds, list(gt), honest_spans(seconds, gt, cv.TOL_S),
                    frames(seconds, **kw))


def looking_away(t):
    return 45.0 if 40 <= t < 50 else 0.0


def phone_seen(t):
    return 0.9 if 120 <= t < 126 else 0.0


# ---- folds

def test_folds_partition_the_subjects_and_are_stratified_and_repeatable():
    subjects = list(range(1, 25))
    folds = cv.make_folds(subjects, 4, seed=5)
    assert sorted(n for f in folds for n in f) == subjects
    assert {len(f) for f in folds} == {6}
    for f in folds:
        assert any(oep.group_of(n) == "actor" for n in f) and any(oep.group_of(n) == "real" for n in f)
    assert folds == cv.make_folds(subjects, 4, seed=5)
    assert folds != cv.make_folds(subjects, 4, seed=6)


def test_folds_of_few_subjects_still_cover_everyone():
    folds = cv.make_folds([1, 2, 10], 4, seed=1)
    assert sorted(n for f in folds for n in f) == [1, 2, 10] and sum(1 for f in folds if f) == 3


# ---- bit sets, chance, false events

def test_hit_bits_is_the_scorers_hit_definition():
    gt = [(10.0, 20.0, "1"), (100.0, 110.0, "1"), (300.0, 310.0, "2")]
    events = [Event("a", 21.5, 25.0), Event("a", 111.9, 112.0), Event("a", 200.0, 205.0), Event("a", 300.0, 301.0, False)]
    bits = cv.hit_bits(events, gt)
    assert bits == 0b011  # +-2 s tolerance; the uncounted event hits nothing
    assert bin(bits).count("1") == sum(c.hits for c in score(events, gt, [(0, 400)]).per_type.values())


def test_table_bits_and_false_match_the_scorer_at_the_real_position_and_at_a_shift():
    gt = [(40.0, 50.0, "1"), (150.0, 160.0, "1")]
    vids = [video(1, gt), video(2, gt[:1])]
    t = cv.Table.start(vids, 3)
    events = [[Event("x", 41.0, 43.0), Event("x", 90.0, 95.0)], [Event("x", 10.0, 12.0)]]
    bits, false = t.bits_and_false(events)
    assert bits[0] == 0b001  # video 1 interval 0 only; video 2's interval is at offset 2 and is not hit
    assert list(false) == [1, 1]  # one event outside every interval in each video
    for d in (1, 2, 3):
        for vi, v in enumerate(vids):
            moved = shift_events(events[vi], v.video_s, t.shifts[vi][d - 1])
            expect = sum(c.hits for c in score(moved, v.gt, v.honest).per_type.values())
            got = ((bits[d] >> t.offsets[vi]) & ((1 << len(v.gt)) - 1)).bit_count()
            assert got == expect


def test_shifts_are_the_same_for_a_video_in_any_subject_set():
    a, b = video(1, []), video(2, [])
    assert cv.draw_shifts(a, 5) == cv.draw_shifts(video(1, []), 5)
    assert cv.draw_shifts(a, 5) != cv.draw_shifts(b, 5)
    assert all(60.0 <= k <= 140.0 for k in cv.draw_shifts(a, 20))  # 200 s: [60, 140]


# ---- statistics and pooling

def test_stats_pool_adds_hits_draws_and_false_and_p_follows_the_pooled_draws():
    a = cv.Stats(5, 20, [3, 4, 5], 2, 600.0)
    b = cv.Stats(2, 10, [1, 1, 1], 1, 1200.0)
    p = cv.pool_stats([a, b])
    assert (p.actual, p.total, p.draws, p.false, p.honest_s) == (7, 30, [4, 5, 6], 3, 1800.0)
    assert p.chance.median == 5 and p.excess == 2
    assert p.chance.p == pytest.approx(1 / (1 + 3))  # no draw reaches 7: only the real run counts
    assert p.false_per_10min == pytest.approx(1.0)


def test_stats_p_counts_draws_at_least_as_high():
    s = cv.Stats(4, 10, [4, 3, 5, 1], 0, 600.0)
    assert s.chance.p == pytest.approx((1 + 2) / 5)


# ---- the search

def tiny_table(options, false, n_draws=3):
    """One video of 4 intervals and four components; `options[c]` = list of (real+draw bit sets); false[c] = per option."""
    gt = [(10.0, 20.0, "1"), (50.0, 60.0, "1"), (90.0, 100.0, "1"), (130.0, 140.0, "1")]
    t = cv.Table.start([video(1, gt, seconds=6000.0)], n_draws)  # 6000 s: 100 honest minutes
    comps = []
    for c, opts in enumerate(options):
        comps.append(cv.Component(f"c{c}", f"k{c}", tuple(
            cv.Option(f"o{o}", (("gaze_enter_s", 5.0 + o),) if o else (), default=(o == 0)) for o in range(len(opts)))))
    t.comps = comps
    t.bits = [[list(b) for b in opts] for opts in options]
    t.false = [np.array(f, dtype=float).reshape(-1, 1) for f in false]
    return t


def test_search_takes_the_best_excess_under_the_false_cap_and_breaks_ties_by_false_then_knobs():
    zero = [0, 0, 0, 0]
    # component 0: option 1 hits intervals 0,1 at the real position, nothing when shifted: excess 2; option 2 hits 3 but has
    # 20 false events in ~99 honest minutes (2.0 per 10 min): over the cap of 1.0
    c0 = [[0, 0, 0, 0], [0b0011, 0, 0, 0], [0b0111, 0, 0, 0]]
    f0 = [0, 5, 20]
    # component 1: option 1 hits interval 3 (excess 1) with 0 false; option 2 the same bit but 1 false (a worse tie)
    c1 = [zero, [0b1000, 0, 0, 0], [0b1000, 0, 0, 0]]
    f1 = [0, 0, 1]
    t = tiny_table([c0, c1, [zero], [zero]], [f0, f1, [0], [0]])
    sets = {"all": cv.make_set(t, "all", [0])}
    got = cv.search(t, sets)["all"]
    assert got.cfg == (1, 1, 0, 0)
    assert (got.hits, got.chance_median, got.excess, got.false) == (3, 0, 3, 5)


def test_search_falls_back_to_the_empty_configuration_when_nothing_beats_the_cap():
    zero = [0, 0, 0, 0]
    t = tiny_table([[zero, [0b1, 0, 0, 0]], [zero], [zero], [zero]], [[0, 500], [0], [0], [0]])
    got = cv.search(t, {"all": cv.make_set(t, "all", [0])})["all"]
    assert got.cfg == (0, 0, 0, 0) and got.excess == 0


def test_search_does_not_reward_what_chance_gets_too():
    # hits at the real position equal the chance median: excess 0, so the cheaper (fewer knobs) option wins the tie
    t = tiny_table([[[0, 0, 0, 0], [0b1, 0b1, 0b1, 0b1]], [[0, 0, 0, 0]], [[0, 0, 0, 0]], [[0, 0, 0, 0]]],
                   [[0, 0], [0], [0], [0]])
    got = cv.search(t, {"all": cv.make_set(t, "all", [0])})["all"]
    assert got.cfg == (0, 0, 0, 0) and got.excess == 0


# ---- the real grid on synthetic video

def test_the_grid_has_option_a_in_every_component_and_the_config_maps_to_rules():
    comps = cv.build_components()
    cfg = cv.default_config(comps)
    assert config_rules_equal_default(comps, cfg)
    assert cv.describe(comps, cfg)["fields_changed"] == {} and cv.describe(comps, cfg)["knobs_changed"] == 0
    assert all(sum(o.default for o in c.options) == 1 for c in comps)
    # moving the eye thresholds together, phone k with n, and switching a kind off
    gaze = next(i for i, o in enumerate(comps[0].options) if o.label == "enter8_eye0.6_yaw35")
    off = len(comps[2].options) - 1
    d = cv.describe(comps, (gaze, cv.default_config(comps)[1], off, 0))
    assert d["fields_changed"] == {"gaze_enter_s": 8.0, "eye_h_thresh": 0.6, "eye_v_thresh": 0.6, "gaze_yaw_deg": 35.0}
    assert d["kinds_off"] == ["multiple_faces"] and d["knobs_changed"] == 5


def config_rules_equal_default(comps, cfg):
    return cv.config_rules(comps, cfg) == VideoRules()


def test_component_events_together_equal_what_detect_counts():
    vids = [video(1, [(40.0, 50.0, "1")], yaw_at=looking_away, phone_at=phone_seen),
            video(10, [(120.0, 126.0, "1")], yaw_at=looking_away, phone_at=phone_seen)]
    t = cv.Table.start(vids, 2)
    t.add_components(cv.build_components())
    check = cv.decomposition_check(t, n=6)
    assert check["mismatches"] == 0 and check["videos"] == 2
    # and the default configuration really counts both events
    kinds = {e.kind for e in cv.config_events(t.comps, cv.default_config(t.comps), vids[0])}
    assert kinds == {"gaze_away", "phone_detected"}


def small_components():
    """2 gaze options, 2 phone options, multi and face_absent with one each: 4 configurations."""
    gaze = (cv.Option("enter5", (("gaze_enter_s", 5.0),), default=True), cv.Option("off", off=True))
    phone = (cv.Option("k3n3", (("phone_k", 3), ("phone_n", 3)), default=True),
             cv.Option("k4n4", (("phone_k", 4), ("phone_n", 4))))
    multi = (cv.Option("min2", (("multi_face_min_s", 2.0),), default=True),)
    absent = (cv.Option("off", off=True, default=True),)
    return [cv.Component("gaze", "gaze_away", gaze), cv.Component("phone", "phone_detected", phone),
            cv.Component("multi", "multiple_faces", multi), cv.Component("absent", "face_absent", absent)]


def test_run_cv_end_to_end_on_a_few_videos():
    subjects = (1, 2, 3, 4, 10, 11, 12, 13)
    vids = [video(n, [(40.0, 50.0, "1"), (120.0, 126.0, "1")], yaw_at=looking_away, phone_at=phone_seen) for n in subjects]
    t = cv.Table.start(vids, 5)
    t.add_components(small_components())
    folds = cv.make_folds(subjects, 4, seed=3)
    res = cv.run_cv(t, folds)
    assert res["subjects"] == sorted(subjects) and len(res["per_fold"]) == 4
    pooled = res["out_of_fold"]["all"]
    assert pooled["total"] == 16 and pooled["n_draws"] == 5
    # every subject is tested exactly once: the groups add up to the whole
    assert res["out_of_fold"]["actor"]["total"] + res["out_of_fold"]["real"]["total"] == pooled["total"]
    assert sum(len(p["test_subjects"]) for p in res["per_fold"]) == 8
    # each fold chose on subjects other than its own test subjects (nothing leaks: the train set excludes the test fold)
    for p in res["per_fold"]:
        assert p["train"]["honest_s"] == pytest.approx(
            sum(sum(b - a for a, b in v.honest) for v in vids if v.n not in p["test_subjects"]), abs=0.5)
    # excluding subjects drops them from every set but keeps the folds
    ex = cv.run_cv(t, folds, excluded=(1, 2))
    assert ex["subjects"] == [3, 4, 10, 11, 12, 13] and ex["excluded_subjects"] == [1, 2]
    assert ex["out_of_fold"]["all"]["total"] == 12
