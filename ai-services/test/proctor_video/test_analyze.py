"""analyze_session over synthetic webm parts: gaps, chaining, browser checks, OA audio, ids. No real media, fake models."""
import numpy as np

from app.proctor.video.analyze import AnalyzeRequest, analyze_session
from app.proctor.video.rules import VideoRules
from app.proctor.video.features import FaceBox, Landmarks, VisionModels
from app.proctor.video.rules import VideoRules
from test.proctor_video.clips import AUDIO_RATE, make_webm, silence, voice

T0 = 1_700_000_000.0
MAIN = FaceBox(0.35, 0.25, 0.30, 0.40, 0.95)
SECOND = FaceBox(0.75, 0.30, 0.15, 0.20, 0.90)


def _state(t, script):
    for a, b, name in script:
        if a <= t < b:
            return name
    return "neutral"


def scripted_color(script):
    """The picture says what the fake models report: red = head turned, blue = a second face, green = looking down.
    The green channel flips every frame (a live picture is never identical twice)."""
    base = {"neutral": (110, 40, 110), "red": (225, 40, 40), "blue": (40, 40, 225), "green": (40, 225, 40), "yellow": (225, 225, 40)}

    def color(t):
        r, g, b = base[_state(t, script)]
        return (r, g + (6 if int(round(t * 4)) % 2 else 0), b) if g < 200 else (r, g - (6 if int(round(t * 4)) % 2 else 0), b)
    return color


def fake_models():
    def faces(rgb):
        r, g, b = (float(rgb[..., i].mean()) for i in range(3))
        sway = 0.03 if int(round(g)) % 12 >= 6 or g > 200 else -0.03  # a live head moves a little
        out = [FaceBox(MAIN.x + sway, MAIN.y, MAIN.w, MAIN.h, MAIN.score)]
        if b > 200:
            out.append(SECOND)
        return out

    def landmark(rgb):
        r, g, b = (float(rgb[..., i].mean()) for i in range(3))
        return Landmarks(yaw=45.0 if r > 200 else 0.0, pitch=-40.0 if g > 200 else 0.0, eye_h=0.0, eye_v=0.0)

    return VisionModels(detect_faces=faces, landmark=landmark, detect_phone=lambda rgb: 0.9 if float(rgb[..., 0].mean()) > 200 and float(rgb[..., 1].mean()) > 200 else 0.0)


def times(seconds):
    return [i * 0.25 for i in range(int(seconds * 4))]


def req(parts, phase="interview", start=None, end=None, events=(), session="s1"):
    start = parts[0][1] if start is None else start
    end = parts[-1][2] if end is None else end
    return AnalyzeRequest(
        session_id=session, phase=phase, started_at=start, ended_at=end,
        parts=[{"path": p, "started_at": a, "ended_at": b} for p, a, b in parts],
        browser_events=[{"id": i, "kind": k, "started_at": a, "ended_at": b} for i, k, a, b in events])


def kinds(result, kind):
    return [e for e in result.new_events if e.kind == kind]


def test_gaps_between_parts(tmp_path):
    r = req([("a.webm", 0.0, 100.0), ("b.webm", 160.0, 300.0)], start=0.0, end=330.0)
    res = analyze_session(r, str(tmp_path), None, None)
    gaps = sorted((e.start_ts, e.end_ts) for e in kinds(res, "recording_gap"))
    assert gaps == [(100.0, 160.0), (300.0, 330.0)]
    gap = kinds(res, "recording_gap")[0]
    assert gap.counted and gap.confidence == 1.0


def test_gap_rules_edges(tmp_path):
    # a hole shorter than gap_s is no gap; one of exactly gap_s is; overlapping parts leave no hole; no parts is one gap
    r = req([("a.webm", 0.0, 100.0), ("b.webm", 120.0, 200.0), ("c.webm", 190.0, 260.0)], start=0.0, end=290.0)
    assert [(e.start_ts, e.end_ts) for e in kinds(analyze_session(r, str(tmp_path), None, None), "recording_gap")] == [
        (260.0, 290.0)]
    r2 = AnalyzeRequest(session_id="s", phase="oa", started_at=0.0, ended_at=100.0, parts=[], browser_events=[])
    assert [(e.start_ts, e.end_ts) for e in kinds(analyze_session(r2, str(tmp_path), None, None), "recording_gap")] == [
        (0.0, 100.0)]


def test_stable_episode_ids(tmp_path):
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([(10, 20, "red"), (28, 32, "blue")]))
    r = req([("a.webm", T0, T0 + 40), ("b.webm", T0 + 100, T0 + 140)], end=T0 + 200)
    one = analyze_session(r, str(tmp_path), fake_models(), None)
    two = analyze_session(r, str(tmp_path), fake_models(), None)
    ids = [e.episode_id for e in one.new_events]
    assert len(one.new_events) >= 3 and ids == [e.episode_id for e in two.new_events]
    assert len(set(ids)) == len(ids) and all(i.startswith("srv:") and len(i) == 4 + 16 for i in ids)
    other = analyze_session(r.model_copy(update={"session_id": "s2"}), str(tmp_path), fake_models(), None)
    assert not set(ids) & {e.episode_id for e in other.new_events}


def test_absolute_times(tmp_path):
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([(10, 20, "red")]))
    res = analyze_session(req([("a.webm", T0, T0 + 40)]), str(tmp_path), fake_models(), None)
    gaze = kinds(res, "gaze_away")
    assert len(gaze) == 1 and gaze[0].counted
    assert abs(gaze[0].start_ts - (T0 + 10)) < 0.6 and abs(gaze[0].end_ts - (T0 + 20)) < 0.6


def test_browser_check_seen_not_seen(tmp_path):
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([(10, 20, "red"), (28, 32, "blue")]))
    events = [("g_seen", "gaze_away", T0 + 12, T0 + 18), ("g_not", "gaze_away", T0 + 24, T0 + 34),
              ("m_seen", "multiple_faces", T0 + 28, T0 + 31), ("m_not", "multiple_faces", T0 + 12, T0 + 16),
              ("g_novideo", "gaze_away", T0 + 100, T0 + 105), ("other", "tab_hidden", T0 + 12, T0 + 18)]
    res = analyze_session(req([("a.webm", T0, T0 + 40)], events=events), str(tmp_path), fake_models(), None)
    checks = {c.event_id: c for c in res.checks}
    assert {k: c.server_check for k, c in checks.items()} == {
        "g_seen": "seen", "g_not": "not_seen", "m_seen": "seen", "m_not": "not_seen", "g_novideo": "unknown"}
    assert checks["g_seen"].confidence >= 0.5 and checks["g_not"].confidence > 0.5
    assert checks["g_novideo"].confidence == 0.0
    assert res.coverage.not_checked == []


POSTER = FaceBox(0.05, 0.05, 0.15, 0.20, 0.90)


def poster_models():
    """fake_models plus a poster: the same face, never moving, on every frame."""
    m = fake_models()
    return VisionModels(detect_faces=lambda rgb: m.detect_faces(rgb) + [POSTER], landmark=m.landmark,
                        detect_phone=m.detect_phone)


def test_browser_multiple_faces_check_on_a_poster_is_seen_static(tmp_path):
    # I3: a poster all 60 s (a static track) + a live second face at 40-44 s. The browser saw "two faces" at 20-24 s
    # (candidate + poster) and at 40-44 s (the live second face). Only the second is a confirmed second person.
    make_webm(tmp_path / "a.webm", times(60), size=(64, 48), color=scripted_color([(40, 46, "blue")]))
    events = [("m_poster", "multiple_faces", T0 + 20, T0 + 24), ("m_live", "multiple_faces", T0 + 40, T0 + 46)]
    res = analyze_session(req([("a.webm", T0, T0 + 60)], events=events), str(tmp_path), poster_models(), None)
    checks = {c.event_id: c for c in res.checks}
    assert checks["m_poster"].server_check == "seen"
    assert checks["m_poster"].details == {"static": True} and checks["m_poster"].confidence == 0.5
    assert checks["m_live"].server_check == "seen" and not checks["m_live"].details.get("static")
    assert checks["m_live"].confidence > 0.5
    # the server's own events agree: the poster stretch is a still face (uncounted), the live face is counted
    mf = kinds(res, "multiple_faces")
    assert any(e.details.get("static") and not e.counted for e in mf)
    assert any(e.counted and not e.details.get("static") for e in mf)


def test_gaze_check_needs_half_of_the_window(tmp_path):
    # off 10-14 s only: the window of 12-18 s (+-2 s) has 16 of 40 frames off (not seen); of 10-13 s, 16 of 28 (seen)
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([(10, 14, "red")]))
    ev = [("a", "gaze_away", T0 + 12, T0 + 18), ("b", "gaze_away", T0 + 10, T0 + 13)]
    res = analyze_session(req([("a.webm", T0, T0 + 40)], events=ev), str(tmp_path), fake_models(), None)
    got = {c.event_id: c.server_check for c in res.checks}
    assert got == {"a": "not_seen", "b": "seen"}


def test_gaze_check_uses_the_browsers_thresholds_not_the_servers(tmp_path):
    # a 20 degree turn is "off" for the browser (12) but not for the server's own gaze rule (28): the server detector
    # reports nothing, yet re-checking the browser's mark with the browser's threshold says "seen"
    base = fake_models()

    def landmark(rgb):
        r = float(rgb[..., 0].mean())
        return Landmarks(yaw=20.0 if 150 < r < 200 else 0.0, pitch=0.0, eye_h=0.0, eye_v=0.0)

    models = VisionModels(detect_faces=base.detect_faces, landmark=landmark, detect_phone=base.detect_phone)

    def color(t):
        return (170 if 10 <= t < 20 else 110, 40 + (6 if int(round(t * 4)) % 2 else 0), 110)

    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=color)
    ev = [("g", "gaze_away", T0 + 11, T0 + 18)]
    res = analyze_session(req([("a.webm", T0, T0 + 40)], events=ev), str(tmp_path), models, None)
    assert kinds(res, "gaze_away") == []
    assert {c.event_id: c.server_check for c in res.checks} == {"g": "seen"}
    old = analyze_session(req([("a.webm", T0, T0 + 40)], events=ev), str(tmp_path), models, None,
                          rules=VideoRules(check_gaze_yaw_deg=28.0))
    assert {c.event_id: c.server_check for c in old.checks} == {"g": "not_seen"}


def test_gaze_check_uses_the_browsers_eye_threshold(tmp_path):
    # an eye offset of 0.3 is "off" for the browser (0.25) but not for the server detector (0.4)
    base = fake_models()

    def landmark(rgb):
        r = float(rgb[..., 0].mean())
        return Landmarks(yaw=0.0, pitch=0.0, eye_h=0.3 if 150 < r < 200 else 0.0, eye_v=0.0)

    models = VisionModels(detect_faces=base.detect_faces, landmark=landmark, detect_phone=base.detect_phone)

    def color(t):
        return (170 if 10 <= t < 20 else 110, 40 + (6 if int(round(t * 4)) % 2 else 0), 110)

    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=color)
    ev = [("g", "gaze_away", T0 + 11, T0 + 18)]
    res = analyze_session(req([("a.webm", T0, T0 + 40)], events=ev), str(tmp_path), models, None)
    assert kinds(res, "gaze_away") == []
    assert {c.event_id: c.server_check for c in res.checks} == {"g": "seen"}
    old = analyze_session(req([("a.webm", T0, T0 + 40)], events=ev), str(tmp_path), models, None,
                          rules=VideoRules(check_eye_thresh=0.4))
    assert {c.event_id: c.server_check for c in old.checks} == {"g": "not_seen"}


def test_no_models_not_checked(tmp_path):
    make_webm(tmp_path / "a.webm", times(20), size=(64, 48), color=scripted_color([(5, 15, "red")]))
    ev = [("g", "gaze_away", T0 + 6, T0 + 12), ("m", "multiple_faces", T0 + 6, T0 + 12)]
    res = analyze_session(req([("a.webm", T0, T0 + 20)], events=ev), str(tmp_path), None, None)
    assert "server_video" in res.coverage.not_checked
    assert {c.server_check for c in res.checks} == {"unknown"} and len(res.checks) == 2
    assert res.coverage.analyzed_s == 0.0 and res.coverage.video_s == 20.0
    assert [e for e in res.new_events if e.kind != "recording_gap"] == []


def test_parts_are_chained(tmp_path):
    # one look-away from 16 to 24 s across the cut at 20 s: one event, not two halves, with one baseline for both parts
    color = scripted_color([(16, 24, "red")])
    make_webm(tmp_path / "a.webm", times(20), size=(64, 48), color=color)
    make_webm(tmp_path / "b.webm", [t - 20 for t in times(40)[80:]], size=(64, 48), color=lambda t: color(t + 20))
    res = analyze_session(req([("a.webm", T0, T0 + 20), ("b.webm", T0 + 20, T0 + 40)]), str(tmp_path),
                          fake_models(), None)
    gaze = kinds(res, "gaze_away")
    assert len(gaze) == 1
    assert abs(gaze[0].start_ts - (T0 + 16)) < 0.6 and abs(gaze[0].end_ts - (T0 + 24)) < 0.6
    assert res.coverage.video_s == 40.0 and 39.0 <= res.coverage.analyzed_s <= 41.0
    assert not kinds(res, "recording_gap")


def test_oa_does_not_count_sustained_down(tmp_path):
    make_webm(tmp_path / "a.webm", times(60), size=(64, 48), color=scripted_color([(20, 40, "green")]))
    parts = [("a.webm", T0, T0 + 60)]
    oa = kinds(analyze_session(req(parts, phase="oa"), str(tmp_path), fake_models(), None), "gaze_down_sustained")
    live = kinds(analyze_session(req(parts, phase="interview"), str(tmp_path), fake_models(), None),
                 "gaze_down_sustained")
    assert len(oa) == 1 and not oa[0].counted
    assert len(live) == 1 and live[0].counted


def test_screening_lists_gaze_but_never_counts_it(tmp_path):
    script = [(5, 13, "red"), (20, 45, "green"), (52, 58, "blue")]
    make_webm(tmp_path / "a.webm", times(70), size=(64, 48), color=scripted_color(script))
    parts = [("a.webm", T0, T0 + 70)]
    scr = analyze_session(req(parts, phase="screening"), str(tmp_path), fake_models(), None)
    live = analyze_session(req(parts, phase="interview"), str(tmp_path), fake_models(), None)
    gaze = ("gaze_away", "gaze_down", "gaze_down_sustained")
    for kind in gaze:
        assert kinds(scr, kind), kind  # still listed for HR
        assert not any(e.counted for e in kinds(scr, kind)), kind
    assert any(e.counted for e in kinds(live, "gaze_away")) and any(e.counted for e in kinds(live, "gaze_down_sustained"))
    # everything else behaves as in the interview
    rest = lambda r: [(e.kind, e.start_ts, e.end_ts, e.counted) for e in r.new_events if e.kind not in gaze]
    assert rest(scr) == rest(live) and kinds(scr, "multiple_faces")
    assert not kinds(scr, "speech_during_oa")
    assert not {"server_audio", "server_voice", "server_voice_enrol"} & set(scr.coverage.not_checked)


def test_screening_recording_gap_is_counted(tmp_path):
    res = analyze_session(req([("a.webm", 0.0, 100.0)], phase="screening", start=0.0, end=200.0), str(tmp_path),
                          None, None)
    gap = kinds(res, "recording_gap")
    assert len(gap) == 1 and gap[0].counted


def _oa_clip(path, with_other=True):
    """Candidate voice (5 x 3 s, loud) and, last, a quieter other voice (3 s); 4 s of silence between."""
    pieces = [silence(1.0)]
    for _ in range(5):
        pieces += [voice(3.0, f0=120.0, seed=len(pieces)), silence(4.0)]
    if with_other:
        pieces += [(voice(3.0, f0=200.0, seed=99) * 0.4).astype(np.int16), silence(1.0)]
    pcm = np.concatenate(pieces)
    make_webm(path, times(len(pcm) / AUDIO_RATE), size=(64, 48), audio=pcm)
    return len(pcm) / AUDIO_RATE


class LoudnessEmbedder:
    """Stands in for the speaker model: a loud segment is voice A, a quiet one voice B (unit vectors)."""

    def embed(self, pcm, rate):
        rms = float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2)))
        return np.array([1.0, 0.0] if rms > 650 else [0.0, 1.0], dtype=np.float32)


def test_oa_speech(tmp_path):
    length = _oa_clip(tmp_path / "a.webm")
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="oa"), str(tmp_path), fake_models(), None)
    speech = sorted(kinds(res, "speech_during_oa"), key=lambda e: e.start_ts)
    assert len(speech) == 6
    assert abs(speech[0].start_ts - (T0 + 1.0)) < 0.7  # absolute: part start + offset in the recording
    # listed, not counted (OEP 27/11, option A): provisional until speech in OA is measured
    assert all(not e.counted and e.details["provisional"] is True and e.confidence == 0.6
               and e.end_ts - e.start_ts >= 2.0 for e in speech)
    assert res.coverage.not_checked == ["server_voice"]  # audio was checked (speech events), no embedder: no voice check
    assert not kinds(res, "other_voice")
    on = VideoRules(count_speech_during_oa=True)  # the flag brings the old policy back: counted at confidence 0.6
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="oa"), str(tmp_path), fake_models(), None, on)
    speech = kinds(res, "speech_during_oa")
    assert len(speech) == 6 and all(e.counted and "provisional" not in e.details for e in speech)


def test_oa_other_voice(tmp_path):
    length = _oa_clip(tmp_path / "a.webm")
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="oa"), str(tmp_path), fake_models(),
                          LoudnessEmbedder())
    other = kinds(res, "other_voice")
    assert len(other) >= 1
    start_b = 1.0 + 5 * 7.0
    assert all(abs(e.start_ts - (T0 + start_b)) < 3.5 for e in other)
    assert all(not e.counted and e.confidence < 0.5 and e.details["provisional"] is True for e in other)
    assert "server_audio" not in res.coverage.not_checked
    assert "server_voice_enrol" not in res.coverage.not_checked
    assert len(kinds(res, "speech_during_oa")) == 6


def test_oa_too_little_speech_no_voice_check(tmp_path):
    pcm = np.concatenate([silence(1.0), voice(3.0), silence(1.0), (voice(3.0, f0=200.0, seed=9) * 0.4).astype(np.int16)])
    make_webm(tmp_path / "a.webm", times(len(pcm) / AUDIO_RATE), size=(64, 48), audio=pcm)
    res = analyze_session(req([("a.webm", T0, T0 + 8)], phase="oa"), str(tmp_path), None, LoudnessEmbedder())
    assert not kinds(res, "other_voice") and kinds(res, "speech_during_oa")


def test_interview_no_audio_events(tmp_path):
    length = _oa_clip(tmp_path / "a.webm")
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="interview"), str(tmp_path), fake_models(),
                          LoudnessEmbedder())
    assert not kinds(res, "speech_during_oa") and not kinds(res, "other_voice")
    assert "server_audio" not in res.coverage.not_checked


def test_unreadable_or_escaping_part_is_skipped(tmp_path):
    (tmp_path / "bad.webm").write_bytes(b"not a webm at all")
    r = req([("bad.webm", T0, T0 + 50), ("../outside.webm", T0 + 50, T0 + 100)], phase="oa",
            events=[("g", "gaze_away", T0 + 10, T0 + 15)])
    res = analyze_session(r, str(tmp_path), fake_models(), LoudnessEmbedder())
    assert res.checks[0].server_check == "unknown"
    assert res.coverage.analyzed_s == 0.0 and res.coverage.video_s == 100.0
    assert res.timing.wall_s >= 0.0 and res.timing.cpu_s >= 0.0


def test_overlapping_parts_do_not_repeat_frames(tmp_path):
    color = scripted_color([(10, 20, "red")])
    make_webm(tmp_path / "a.webm", times(30), size=(64, 48), color=color)
    make_webm(tmp_path / "b.webm", [t - 20 for t in times(50)[80:]], size=(64, 48), color=lambda t: color(t + 20))
    res = analyze_session(req([("a.webm", T0, T0 + 30), ("b.webm", T0 + 20, T0 + 50)]), str(tmp_path),
                          fake_models(), None)
    assert len(kinds(res, "gaze_away")) == 1
    assert 49.0 <= res.coverage.analyzed_s <= 51.0


def test_other_voice_counted_follows_confidence(tmp_path):
    from dataclasses import replace
    length = _oa_clip(tmp_path / "a.webm")
    rules = replace(VideoRules(), other_voice_conf=0.6, other_voice_conf_strong=0.8)
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="oa"), str(tmp_path), fake_models(),
                          LoudnessEmbedder(), rules)
    other = kinds(res, "other_voice")
    assert other and all(e.counted for e in other)


def test_browser_check_event_in_a_hole_is_unknown(tmp_path):
    # the part ends at T+40; events in the hole 1-10 s after it have only padding frames: no verdict, not "not_seen"
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([]))
    ev = [("g", "gaze_away", T0 + 41, T0 + 50), ("m", "multiple_faces", T0 + 41, T0 + 44),
          ("short", "gaze_away", T0 + 36, T0 + 50)]  # 4 of 14 s inside: 0.29 < 0.3
    res = analyze_session(req([("a.webm", T0, T0 + 40)], end=T0 + 60, events=ev), str(tmp_path), fake_models(), None)
    assert {c.event_id: (c.server_check, c.confidence) for c in res.checks} == {
        "g": ("unknown", 0.0), "m": ("unknown", 0.0), "short": ("unknown", 0.0)}


def test_not_seen_confidence_scales_with_cover(tmp_path):
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([]))
    ev = [("half", "gaze_away", T0 + 30, T0 + 44), ("full", "gaze_away", T0 + 10, T0 + 20),
          ("m_half", "multiple_faces", T0 + 30, T0 + 44)]
    res = analyze_session(req([("a.webm", T0, T0 + 40)], end=T0 + 50, events=ev), str(tmp_path), fake_models(), None)
    got = {c.event_id: c for c in res.checks}
    assert got["full"].server_check == "not_seen" and got["full"].confidence == 1.0
    assert got["half"].server_check == "not_seen" and abs(got["half"].confidence - 10 / 14) < 0.03
    assert got["m_half"].server_check == "not_seen" and abs(got["m_half"].confidence - 10 / 14) < 0.03


def test_oa_without_audio_track_is_not_checked(tmp_path):
    make_webm(tmp_path / "a.webm", times(20), size=(64, 48))  # video only
    res = analyze_session(req([("a.webm", T0, T0 + 20)], phase="oa"), str(tmp_path), fake_models(),
                          LoudnessEmbedder())
    assert "server_audio" in res.coverage.not_checked and "server_voice_enrol" not in res.coverage.not_checked
    assert not kinds(res, "speech_during_oa")


def test_oa_enrolment_not_reached_is_flagged(tmp_path):
    pcm = np.concatenate([silence(1.0), voice(3.0), silence(1.0)])
    make_webm(tmp_path / "a.webm", times(len(pcm) / AUDIO_RATE), size=(64, 48), audio=pcm)
    res = analyze_session(req([("a.webm", T0, T0 + 5)], phase="oa"), str(tmp_path), fake_models(), LoudnessEmbedder())
    assert res.coverage.not_checked == ["server_voice_enrol"]
    assert kinds(res, "speech_during_oa")


def test_events_spanning_a_hole_between_parts_are_marked(tmp_path):
    # a phone seen at 16-20 s (part a) and 25-30 s (part b): the phone rule bridges the 5 s hole into one event
    color = scripted_color([(16, 30, "yellow")])
    make_webm(tmp_path / "a.webm", times(20), size=(64, 48), color=color)
    make_webm(tmp_path / "b.webm", [t - 25 for t in times(50)[100:]], size=(64, 48), color=lambda t: color(t + 25))
    res = analyze_session(req([("a.webm", T0, T0 + 20), ("b.webm", T0 + 25, T0 + 50)]), str(tmp_path),
                          fake_models(), None)
    phone = kinds(res, "phone_detected")
    assert len(phone) == 1 and phone[0].details.get("spans_gap") is True
    assert phone[0].start_ts < T0 + 20 and phone[0].end_ts > T0 + 25
    assert not kinds(res, "recording_gap")  # the hole is 5 s, shorter than gap_s
    assert all("spans_gap" not in e.details for e in res.new_events if e.end_ts <= T0 + 20 or e.start_ts >= T0 + 25)


def test_energy_vad_events_are_marked_and_not_counted(tmp_path, monkeypatch):
    from app.proctor.video import audio
    monkeypatch.setattr(audio, "_silero_session", lambda: None)
    length = _oa_clip(tmp_path / "a.webm", with_other=False)
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="oa"), str(tmp_path), None, None)
    speech = kinds(res, "speech_during_oa")
    assert speech and all(e.details["vad"] == "energy" and e.confidence == 0.45 and not e.counted for e in speech)


def test_overlapping_parts_audio_counts_once(tmp_path):
    pcm = np.concatenate([silence(1.0), voice(3.0), silence(3.0)])  # speech 1-4 s; part b repeats the same sound
    make_webm(tmp_path / "a.webm", times(len(pcm) / AUDIO_RATE), size=(64, 48), audio=pcm)
    make_webm(tmp_path / "b.webm", times(len(pcm) / AUDIO_RATE), size=(64, 48), audio=pcm)
    res = analyze_session(req([("a.webm", T0, T0 + 7), ("b.webm", T0 + 2, T0 + 9)], phase="oa"), str(tmp_path),
                          None, None)
    speech = kinds(res, "speech_during_oa")
    assert len(speech) == 1  # the second copy (3-6 s of b = 5-8 s) lies partly after a's end: only that tail is new
    assert speech[0].details["speech_s"] < 4.5
