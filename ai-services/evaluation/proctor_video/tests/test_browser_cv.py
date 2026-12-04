"""Cross-validated choice of the browser thresholds: balanced folds, the cap, and that a fold never sees its own test set."""
from evaluation.proctor_video.browser_cv import Cell, NOW, choose, excess, make_folds, pooled, rate


def test_folds_are_balanced_deterministic_and_cover_every_video():
    groups = ["actor"] * 15 + ["real"] * 9
    folds = make_folds(groups, 4)
    assert sorted(i for f in folds for i in f) == list(range(24))
    assert folds == make_folds(groups, 4)
    for f in folds:
        actors = sum(1 for i in f if groups[i] == "actor")
        assert 3 <= actors <= 4 and 2 <= len(f) - actors <= 3


def _table():
    # two videos x three configurations: (hits, total, false, honest_s); 600 s honest each
    return [
        [Cell(5, 10, 1, 600.0), Cell(8, 10, 6, 600.0), Cell(4, 10, 0, 600.0)],
        [Cell(5, 10, 1, 600.0), Cell(9, 10, 6, 600.0), Cell(4, 10, 0, 600.0)],
    ]


CFGS = [NOW, (20.0, 15.0, 2.0, 0.4), (28.0, 22.0, 5.0, None)]


def test_excess_over_chance_beats_raw_hits():
    # config 0 hits 9 of which 8 by chance; config 1 hits 6 with 1 by chance: config 1 wins
    t = [[Cell(9, 10, 0, 600.0, (8, 8, 8)), Cell(6, 10, 0, 600.0, (1, 1, 1))]]
    assert excess(pooled(t, 0, [0])) == 1 and excess(pooled(t, 1, [0])) == 5
    assert choose(t, [NOW, (20.0, 15.0, 2.0, 0.4)], [0], cap=4.0) == 1


def test_the_most_hits_under_the_cap_wins():
    t = _table()
    assert choose(t, CFGS, [0, 1], cap=4.0) == 0  # config 1 has more hits but 6 false / 10 min
    assert choose(t, CFGS, [0, 1], cap=6.0) == 1
    assert rate(pooled(t, 1, [0, 1])) == 6.0


def test_with_nothing_under_the_cap_the_fewest_false_wins():
    assert choose(_table(), CFGS, [0, 1], cap=-1.0) == 2


def test_the_choice_reads_only_the_given_videos():
    t = _table()
    t[1][1] = Cell(9, 10, 0, 600.0)  # only video 1 makes config 1 look good
    assert choose(t, CFGS, [0], cap=4.0) == 0
    assert choose(t, CFGS, [1], cap=4.0) == 1
