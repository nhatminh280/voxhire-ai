"""multiface_effect: the two-option component list and the A vs A+candidate comparison on synthetic video."""
from evaluation.proctor_video import cv_tune as cv
from evaluation.proctor_video import multiface_effect as mf
from evaluation.proctor_video.tests.test_cv_tune import video


def test_components_keep_the_defaults_and_the_one_candidate():
    comps = mf.components()
    assert [len(c.options) for c in comps] == [1, 1, 2, 1]
    assert comps[2].options[1].label == mf.CANDIDATE and comps[2].options[0].label == mf.BASELINE


def test_compare_reports_both_configurations_per_group_and_the_changed_knob():
    vids = [video(n, [(40.0, 50.0, "1")]) for n in (1, 10, 22)]
    t = cv.Table.start(vids, 3)
    t.add_components(mf.components())
    out = mf.compare(t)
    assert out["candidate"]["fields_changed"] == {"multi_face_min_s": 5.0}
    assert out["all_24"]["all"]["option_a"]["total"] == 3 and out["without_21_24"]["all"]["option_a"]["total"] == 2
    assert out["all_24"]["actor"]["option_a_plus"]["false_multiple_faces"] == 0
