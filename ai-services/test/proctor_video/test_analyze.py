"""analyze_session over synthetic webm parts: gaps, chaining, browser checks, OA audio, ids. No real media, fake models."""
import numpy as np

from app.proctor.video.analyze import AnalyzeRequest, analyze_session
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
    base = {"neutral": (110, 40, 110), "red": (225, 40, 40), "blue": (40, 40, 225), "green": (40, 225, 40)}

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

    return VisionModels(detect_faces=faces, landmark=landmark, detect_phone=lambda rgb: 0.0)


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


def test_gaze_check_needs_half_of_the_window(tmp_path):
    # off 10-14 s only: the window of 12-18 s (+-2 s) has 16 of 40 frames off (not seen); of 10-13 s, 16 of 28 (seen)
    make_webm(tmp_path / "a.webm", times(40), size=(64, 48), color=scripted_color([(10, 14, "red")]))
    ev = [("a", "gaze_away", T0 + 12, T0 + 18), ("b", "gaze_away", T0 + 10, T0 + 13)]
    res = analyze_session(req([("a.webm", T0, T0 + 40)], events=ev), str(tmp_path), fake_models(), None)
    got = {c.event_id: c.server_check for c in res.checks}
    assert got == {"a": "not_seen", "b": "seen"}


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
    assert all(e.counted and e.confidence == 0.6 and e.end_ts - e.start_ts >= 2.0 for e in speech)
    assert "server_audio" in res.coverage.not_checked  # no embedder: no voice check
    assert not kinds(res, "other_voice")


def test_oa_other_voice(tmp_path):
    length = _oa_clip(tmp_path / "a.webm")
    res = analyze_session(req([("a.webm", T0, T0 + length)], phase="oa"), str(tmp_path), fake_models(),
                          LoudnessEmbedder())
    other = kinds(res, "other_voice")
    assert len(other) >= 1
    start_b = 1.0 + 5 * 7.0
    assert all(abs(e.start_ts - (T0 + start_b)) < 3.5 for e in other)
    assert all(e.counted and e.confidence >= 0.5 for e in other)
    assert "server_audio" not in res.coverage.not_checked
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
