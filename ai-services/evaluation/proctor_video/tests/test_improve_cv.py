"""improve_cv: the grid keeps today's options, the system is deduped like the backend, the search respects the cap, and the
bootstrap is deterministic and sees a real gain."""
from types import SimpleNamespace

import numpy as np

from evaluation.proctor_video import cv_tune, improve_cv as ic
from evaluation.proctor_video.metrics import Event


def test_every_component_has_exactly_one_today_option_and_an_off_option():
    for comp, opts in zip(ic.COMPONENTS, ic.build_options()):
        assert sum(o.default for o in opts) == 1, comp
        assert sum(o.off for o in opts) == 1, comp


def test_today_options_are_the_product_values():
    from app.proctor.video.rules import VideoRules
    v = VideoRules()
    opts = {c: next(o for o in os if o.default) for c, os in zip(ic.COMPONENTS, ic.build_options())}
    assert opts["bg"].params == (12.0, 22.0, 4.0, 0.25)
    assert opts["bf"].params == (0.5, 0.0, 2.0)
    assert opts["sg"].params == (v.gaze_baseline_s, v.gaze_enter_s, v.gaze_yaw_deg, v.gaze_pitch_deg, v.eye_h_thresh)
    assert opts["sf"].params == (v.multi_face_min_s, v.face_min_score, v.face_min_h, v.static_face_s)
    assert opts["sp"].params == (v.phone_k, v.phone_n, v.phone_min_score)


def test_system_drops_a_server_event_that_repeats_a_browser_one_of_the_same_kind_only():
    parts = {"bg": [Event("gaze_away", 10, 20)], "bf": [],
             "sg": [Event("gaze_away", 12, 22), Event("gaze_away", 100, 110)],
             "sf": [Event("multiple_faces", 12, 22)], "sp": [Event("phone_detected", 12, 22)]}
    got = [(e.kind, e.start) for e in ic.system_events(parts)]
    assert got == [("gaze_away", 10), ("multiple_faces", 12), ("phone_detected", 12), ("gaze_away", 100)]


def _video(name, group, gt, video_s=600.0):
    from evaluation.proctor_video.metrics import honest_spans
    return SimpleNamespace(name=name, group=group, gt=gt, video_s=video_s, honest=honest_spans(video_s, gt, 2.0), n=1)


def _toy_table():
    """One video, 600 s, two intervals; component 0 has options: today (hits nothing), good (hits both, no false),
    noisy (hits both, 5 false marks), off. Every other component only has today/off with no events."""
    v = _video("subject1", "actor", [(100.0, 110.0, "1"), (300.0, 310.0, "1")])
    t = cv_tune.Table.start([v], 5)
    ic._OPTS = [[ic.Opt("today", default=True), ic.Opt("good"), ic.Opt("noisy"), ic.Opt("tắt", off=True)]]
    ic._OPTS += [[ic.Opt("today", default=True), ic.Opt("tắt", off=True)] for _ in range(4)]
    ev = {0: [[], [Event("gaze_away", 100, 110), Event("gaze_away", 300, 310)],
              [Event("gaze_away", 100, 110), Event("gaze_away", 300, 310)] + [Event("gaze_away", 400 + 20 * i, 405 + 20 * i) for i in range(5)],
              []]}
    t.bits, t.false = [], []
    for ci, opts in enumerate(ic._OPTS):
        rows, falses = [], []
        for oi in range(len(opts)):
            b, f = t.bits_and_false([ev.get(ci, [[]] * len(opts))[oi]])
            rows.append(b)
            falses.append(f)
        t.bits.append(rows)
        t.false.append(np.array(falses))
    return t, v


def test_search_takes_the_best_option_under_the_cap_and_prunes_the_dominated_one():
    t, v = _toy_table()
    sd = cv_tune.make_set(t, "all", [0])  # 600 - 2*(10+4) honest = about 572 s -> 5 false = 5.2 per 10 min
    best = ic.search(t, sd, cap=1.0)[0][1]
    assert ic._OPTS[0][best[0]].label == "good"
    wide = {ic._OPTS[0][c[0]].label for _, c in ic.search(t, sd, cap=100.0)}
    assert "noisy" not in wide  # same hits as "good" and more false marks: never worth a place in the short list


def test_choose_applies_the_cap_to_the_exact_system_false_rate():
    t, v = _toy_table()
    # the exact path needs events_of: serve the toy events through a fake option_events
    toy = {"good": [Event("gaze_away", 100, 110), Event("gaze_away", 300, 310)], "today": [], "tắt": [],
           "noisy": [Event("gaze_away", 100, 110), Event("gaze_away", 300, 310)] + [Event("gaze_away", 400 + 20 * i, 405 + 20 * i) for i in range(5)]}
    real = ic.option_events
    ic.option_events = lambda comp, opt, video: toy[opt.label] if comp == "bg" else []
    try:
        sd = cv_tune.make_set(t, "all", [0])
        cfg, st = ic.choose(t, sd, 1.0, {})
    finally:
        ic.option_events = real
    assert ic._OPTS[0][cfg[0]].label == "good" and st.actual == 2 and st.false == 0


def test_bootstrap_is_deterministic_and_sees_a_gain():
    names = [f"subject{i}" for i in range(1, 13)]
    groups = {n: ("actor" if i < 8 else "real") for i, n in enumerate(names)}
    before = {n: {"events": 10, "hit_events": 4, "hits": 4, "intervals": 10, "false": 3, "honest_s": 600.0} for n in names}
    after = {n: {"events": 10, "hit_events": 6, "hits": 6, "intervals": 10, "false": 3, "honest_s": 600.0} for n in names}
    a = ic.bootstrap(before, after, groups, n=200)
    assert a == ic.bootstrap(before, after, groups, n=200)
    f1 = a["metrics"]["f1"]
    assert f1["diff"] > 0.15 and f1["ci95"][0] > 0 and f1["share_above_0"] == 1.0
    assert a["metrics"]["false_per_10min"]["diff"] == 0.0


def test_bootstrap_of_no_change_has_an_interval_around_zero():
    names = [f"subject{i}" for i in range(1, 9)]
    groups = {n: "actor" for n in names}
    row = lambda h: {"events": 10, "hit_events": h, "hits": h, "intervals": 10, "false": 2, "honest_s": 600.0}  # noqa: E731
    same = {n: row(3 + i % 3) for i, n in enumerate(names)}
    r = ic.bootstrap(same, same, groups, n=100)["metrics"]["f1"]
    assert r["diff"] == 0 and r["ci95"] == [0.0, 0.0]


def test_single_component_cv_picks_the_best_option_under_its_own_cap(monkeypatch):
    t, v = _toy_table()
    toy = {"good": [Event("gaze_away", 100, 110), Event("gaze_away", 300, 310)], "today": [], "tắt": [],
           "noisy": [Event("gaze_away", 100, 110), Event("gaze_away", 300, 310)] + [Event("gaze_away", 400 + 20 * i, 405 + 20 * i) for i in range(5)]}
    monkeypatch.setattr(ic, "option_events", lambda comp, opt, video: toy[opt.label] if comp == "bg" else [])
    t.videos[0].n = 1
    two = ic.single_cv(t, [[1], [99]], "bg", cap=1.0)  # fold 1 holds no video; it trains on subject 1
    assert two["per_fold"][1]["option"] == "good"


def test_render_tables_from_a_minimal_result():
    from evaluation.proctor_video import render_improve as rr
    i = {"precision": 0.5, "recall": 0.6, "f1": 0.545, "false_per_10min": 4.0, "events": 10, "hits": 6, "intervals": 10}
    det = {"all": {"interval": i, "frame": {"precision": 0.1, "recall": 0.2, "f1": 0.13, "accuracy": 0.5},
                   "recall_by_type": {"1": {"hits": 1, "total": 2, "recall": 0.5}}, "chance": {"chance_median": 3.0}},
           "actor": {"interval": i}, "real": {"interval": i}}
    cfg = {k: {"label": "x", "params": [], "off": k == "bf", "is_today": False} for k in ic.COMPONENTS}
    cap = {"out_of_fold": {d: det for d in rr.DETECTORS}, "final_config": cfg, "final_in_sample": {"system": det}, "per_fold": [{"fold": 0, "config": cfg}],
           "bootstrap_vs_before": {"metrics": {k: {"diff": 0.01, "ci95": [-0.02, 0.04]} for k in ("f1", "recall", "false_per_10min")}}}
    r = {"before": {d: det for d in rr.DETECTORS}, "today_config": cfg, "caps": {c: cap for c in ("5", "6", "8.64")}}
    for fn in (rr.curve, rr.per_detector, rr.by_type, rr.frames, rr.groups, rr.configs, rr.stability):
        out = fn(r)
        assert "|" in out and "nan" not in out.lower()
    assert "0,500" in rr.per_detector(r) and "**tắt**" in rr.configs(r)
