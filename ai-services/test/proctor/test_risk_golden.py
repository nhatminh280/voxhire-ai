"""Golden scenarios of the risk brain: honest sessions must not look bad, cheating patterns must reach the right level."""
from app.proctor.risk_models import AnswerWindow, FocusMark
from test.proctor.risk_helpers import HOUR, T0, ev, rules, run

NO_SERVER = ["server_video"]


def long_honest_oa(**kw):
    """3-hour OA: glances at the keyboard (listed only), a few gaze_away spread out, a valid second monitor, two tab switches."""
    n = 3 * HOUR
    events = [ev("gaze_down", 120 + i * 300, 8, id=f"gd{i}", counted=False) for i in range(30)]
    events += [ev("gaze_away", 900 + i * 1500, 7, id=f"ga{i}") for i in range(7)]
    events += [ev("tab_switch", 2000, 4, id="ts1"), ev("tab_switch", 7000, 3, id="ts2")]
    events += [ev("secondary_monitor", 5, 0, id="sm", counted=False), ev("face_absent", 3000, 6, id="fa", counted=False)]
    events += [ev("device_change", 40, 0, id="dc")]
    kw.setdefault("not_checked", ["usb", "window_management"])
    return run(events, started_at=T0, ended_at=T0 + n, recording_parts=[{"started_at": T0, "ended_at": T0 + n}], **kw)


def test_honest_long_oa_is_low_not_high():
    r = long_honest_oa()
    assert r.level == "low" and r.findings == []
    assert {"usb", "window_management"} <= set(r.coverage.not_checked)


def test_honest_long_oa_with_browser_detectors_only_is_low():
    r = long_honest_oa(not_checked=["server_video", "usb", "window_management"])
    assert r.level == "low"


def test_honest_p2_looking_away_to_think_is_not_medium():
    windows = [AnswerWindow(question_id=f"q{i}", asked_at=T0 + 600 * i + 10, start=T0 + 600 * i + 20, end=T0 + 600 * i + 120)
               for i in range(5)]
    events = [ev("gaze_away", 600 * i + 30, 20, id=f"ga{i}", counted=False) for i in range(5)]
    events += [ev("gaze_down", 600 * i + 60, 15, id=f"gd{i}", counted=False) for i in range(5)]
    events += [ev("face_absent", 1000, 8, id="fa", counted=False)]
    r = run(events, phase="screening", answer_windows=windows)
    assert r.level == "low"


def test_p2_even_counted_gaze_does_not_reach_medium():
    events = [ev("gaze_away", 100 + i * 50, 30, id=f"ga{i}") for i in range(12)]
    assert run(events, phase="screening").level == "low"


def test_p2_tab_switch_during_two_answers_is_high():
    windows = [AnswerWindow(question_id=f"q{i}", asked_at=T0 + 600 * i + 10, start=T0 + 600 * i + 20, end=T0 + 600 * i + 120)
               for i in range(5)]
    events = [ev("tab_switch", 600 * 1 + 50, 6, id="a"), ev("tab_switch", 600 * 3 + 40, 6, id="b")]
    r = run(events, phase="screening", answer_windows=windows)
    assert r.level == "high" and rules(r) == ["R7"]


def test_tab_switch_then_pasted_code_is_high():
    r = run([ev("tab_switch", 1200, 20, id="t"), ev("paste_large", 1235, 0, id="p", severity="high")])
    assert r.level == "high" and "R3" in rules(r)


def test_dense_tab_switches_are_high():
    r = run([ev("tab_switch", 1000 + i * 25, 3) for i in range(7)])
    assert r.level == "high" and rules(r) == ["R2"]


def test_three_episodes_of_other_faces_are_high():
    r = run([ev("multiple_faces", 300 + i * 900, 3, source="server") for i in range(3)], phase="interview")
    assert r.level == "high"


def test_a_phone_seen_is_medium():
    assert run([ev("phone_detected", 400, 4, source="server")]).level == "medium"


def test_detectors_failed_is_insufficient_not_low():
    unsupported = [ev("detection_unsupported", 0, 0, id="u1", counted=False, details={"detector": "face"}),
                   ev("detection_unsupported", 0, 0, id="u2", counted=False, details={"detector": "usb"})]
    r = run(unsupported, not_checked=NO_SERVER)
    assert r.level == "insufficient"
    assert "face" in r.coverage.not_checked and "usb" in r.coverage.not_checked


def test_oa_trial_29_11_browser_face_unsupported_but_server_checked_has_full_coverage():
    merged = ["face", "server_audio", "usb", "window_management"]  # what the backend sends: browser detectors | server list
    r = run([ev("detection_unsupported", 0, 0, counted=False, details={"detector": "face"})], not_checked=merged)
    assert r.level == "low"
    assert r.coverage.checked == ["face", "focus", "recording"]
    assert set(r.coverage.not_checked) == {"server_audio", "usb", "window_management"}


def test_server_still_checking_is_provisional_and_flagged():
    r = run(server_checking=True)
    assert r.provisional and "server" in r.note.lower()
    r = run([ev("phone_detected", 10, 3)], server_checking=True)
    assert r.provisional and r.level == "medium"


def test_hr_dismissing_the_only_evidence_clears_the_finding():
    e = ev("multiple_faces", 100, 8, id="m")
    assert run([e]).level == "medium"
    assert run([e.model_copy(update={"review_status": "dismissed"})]).level == "low"


def test_hr_confirmed_evidence_is_marked_but_does_not_change_the_level():
    e = ev("multiple_faces", 100, 8, id="m")
    c = run([e.model_copy(update={"review_status": "confirmed"})])
    assert c.level == run([e]).level == "medium"
    assert "HR đã xác nhận" in c.findings[0].text


def test_oa_gaze_share_in_one_task_with_focus_marks():
    focus = [FocusMark(task_id="coding", at=T0), FocusMark(task_id="mcq", at=T0 + 2400)]
    events = [ev("gaze_away", 100 + i * 200, 60, id=f"g{i}") for i in range(7)]  # 420 s: 17.5 % of the task, 11.7 % of the exam
    assert run(events, focus=focus).level == "low"
    events = [ev("gaze_away", 100 + i * 200, 110, id=f"g{i}") for i in range(7)]  # 770 s of 2400 s = 32 %
    assert "R4" in rules(run(events, focus=focus))
