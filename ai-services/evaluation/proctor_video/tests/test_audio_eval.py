"""audio_eval on synthetic VAD scores: events follow the server's rule, the clock check peaks at 0, and the leave-one-out choice
adds audio only when it adds excess hits inside the false-mark allowance. No audio file, no model, no network."""
from types import SimpleNamespace

import numpy as np

from evaluation.proctor_video import audio_eval as ae
from evaluation.proctor_video.metrics import Event, honest_spans


def _scores(seconds: float, speech: list[tuple[float, float]]) -> np.ndarray:
    s = np.zeros(int(seconds / ae.FRAME_S))
    for a, b in speech:
        s[int(a / ae.FRAME_S): int(b / ae.FRAME_S)] = 0.9
    return s


def _subject(name, gt, speech, video_s=600.0):
    video = SimpleNamespace(name=name, gt=gt, video_s=video_s, honest=honest_spans(video_s, gt, 2.0))
    s = ae.Subject(video, None, _scores(video_s, speech), 0.0, video_s)
    return s


def test_a_speech_group_needs_min_speech_and_merges_close_segments():
    sc = _scores(60, [(10, 11.2), (12.2, 13.4), (30, 30.6)])  # two 1.2 s pieces 1 s apart; one 0.6 s blip
    ev = ae.audio_events(sc, 0.5, min_s=2.0, merge_s=3.0)
    assert len(ev) == 1 and abs(ev[0].start - 10) < 0.1 and abs(ev[0].end - 13.4) < 0.1
    assert ae.audio_events(sc, 0.5, min_s=2.0, merge_s=0.5) == []  # not merged: 1.2 s each, below 2 s
    assert len(ae.audio_events(sc, 0.5, min_s=0.5, merge_s=0.5)) == 3


def test_the_pts_offset_moves_the_events():
    sc = _scores(30, [(10, 14)])
    assert abs(ae.audio_events(sc, 0.5, 2.0, 3.0, offset_s=1.5)[0].start - 11.5) < 0.1


def test_vad_threshold_decides_what_is_speech():
    sc = np.full(int(30 / ae.FRAME_S), 0.4)
    assert ae.audio_events(sc, 0.3, 2.0, 3.0) != [] and ae.audio_events(sc, 0.5, 2.0, 3.0) == []


def test_clock_check_peaks_at_zero_when_aligned():
    s = _subject("subject1", [(100.0, 106.0, "2"), (300.0, 306.0, "2"), (450.0, 456.0, "2")],
                 [(100, 106), (300, 306), (450, 456)])
    scan = ae.align_report([s])[0]["hits_when_audio_moved_by_s (tolerance 0)"]
    assert scan["+0"] == 3 and scan["-10"] < 3 and scan["+10"] < 3 and scan["+0"] >= max(scan.values())


def test_summarize_counts_hits_false_and_type_recall():
    s = _subject("subject1", [(100.0, 106.0, "2"), (300.0, 306.0, "3")], [(100, 106), (400, 410)])
    per = {"subject1": ae.audio_events(s.scores, 0.5, 2.0, 3.0)}
    r = ae.summarize(per, [s], chance_n=0)
    assert (r["events"], r["hit_events"], r["hits"], r["intervals"], r["false"]) == (2, 1, 1, 2, 1)
    assert r["recall_by_type"] == {"2": {"hits": 1, "total": 1, "recall": 1.0}, "3": {"hits": 0, "total": 1, "recall": 0.0}}
    assert r["precision"] == 0.5 and r["recall"] == 0.5


def test_choose_audio_adds_it_only_when_it_helps_inside_the_allowance():
    helpful = [_subject(f"subject{i}", [(100.0, 106.0, "2"), (300.0, 306.0, "2")], [(100, 106), (300, 306)]) for i in (1, 2, 3)]
    video = {s.name: [] for s in helpful}
    assert ae.choose_audio(video, helpful, extra_false=1.0) is not None
    useless = [_subject(f"subject{i}", [(100.0, 106.0, "2")], [(400, 410), (450, 460)]) for i in (1, 2, 3)]
    assert ae.choose_audio({s.name: [] for s in useless}, useless, extra_false=1.0) is None  # only false marks


def test_leave_one_out_result_is_scored_on_the_left_out_subjects():
    subs = [_subject(f"subject{i}", [(100.0, 106.0, "2"), (300.0, 306.0, "2")], [(100, 106), (300, 306)]) for i in (1, 2, 3)]
    video = {s.name: [Event("gaze_away", 100, 106)] for s in subs}
    r = ae.loso(video, subs, extra_false=1.0, chance_n=0)
    assert r["result"]["hits"] == 6 and r["result"]["intervals"] == 6 and r["result"]["false"] == 0


def test_normalize_scales_a_quiet_signal_and_removes_the_offset():
    rng = np.random.default_rng(0)
    x = (rng.normal(0, 40, 16000) + 7).astype(np.int16)
    y, gain = ae.normalize_pcm(x)
    assert gain > 10 and abs(float(np.median(y))) < 2 and np.percentile(np.abs(y), 99.9) > 0.2 * 32768 * 0.9
    z, g0 = ae.normalize_pcm(np.zeros(100, np.int16))
    assert g0 == ae.MAX_GAIN and not z.any()  # silence stays silence


def test_inside_share_of_speech():
    gt = [(100.0, 110.0, "2")]
    assert ae.inside_share([Event("s", 100, 110)], gt) == 1.0
    assert ae.inside_share([Event("s", 200, 210)], gt) is None or ae.inside_share([Event("s", 200, 210)], gt) == 0.0
    assert ae.inside_share([], gt) is None
    assert ae.inside_share([Event("s", 95, 105)], gt) == 0.7  # 3 s of the 10 s are before gt - 2 s


def test_the_shift_scan_also_reports_where_the_speech_is():
    s = _subject("subject1", [(100.0, 106.0, "2"), (300.0, 306.0, "2")], [(100, 106), (300, 306)])
    row = ae.align_report([s])[0]
    assert row["speech_inside_labelled_share_when_moved_by_s"]["+0"] == 1.0
    assert (row["speech_inside_labelled_share_when_moved_by_s"]["+60"] or 0) < 0.5
