"""Golden scenarios of the risk brain: honest sessions must not look bad, cheating patterns must reach the right level."""
from app.proctor.risk_models import AnswerWindow, FocusMark
from test.proctor.risk_helpers import HOUR, T0, ev, rules, run

NO_SERVER = ["server_video"]


def long_honest_oa(extra=(), **kw):
    """3-hour OA as the backend stores it: the browser has no up/down, so every glance at the keyboard is a counted
    ``gaze_away`` (head_turned); an uncounted ``face_absent``. No tab switch, no other face and no second screen: under
    the owner's rules (user 30/11, 01/12) one of any is already "high", so an honest candidate has none. ``extra`` adds
    events."""
    n = 3 * HOUR
    events = [ev("gaze_away", 120 + i * 270, 6, id=f"gd{i}", details={"reason": "head_turned"}) for i in range(38)]
    events += [ev("gaze_away", 900 + i * 1500, 7, id=f"ga{i}", details={"reason": "head_turned"}) for i in range(7)]
    events += [ev("face_absent", 3000, 6, id="fa", counted=False)]
    events += [ev("device_change", 40, 0, id="dc")] + list(extra)
    kw.setdefault("not_checked", ["usb", "window_management"])
    return run(events, started_at=T0, ended_at=T0 + n, recording_parts=[{"started_at": T0, "ended_at": T0 + n}], **kw)


def keyboard_burst(**details):
    """8 glances at the keyboard in a coding spurt: 6 s each, 35 s apart, counted browser gaze_away."""
    return [ev("gaze_away", 1000 + i * 35, 6, id=f"kb{i}", details={"reason": "head_turned", **details}) for i in range(8)]


def test_honest_keyboard_burst_is_not_high():
    r = run(keyboard_burst())
    assert r.level == "medium" and finding_levels(r) == ["medium"]


def test_keyboard_burst_the_server_did_not_see_is_dropped():
    r = run(keyboard_burst(server_check="not_seen"))
    assert r.level == "low" and r.findings == []


def test_keyboard_burst_the_server_saw_is_high():
    assert run(keyboard_burst(server_check="seen")).level == "high"


def test_poster_seen_as_other_faces_in_the_browser_makes_no_r1():
    poster = [ev("multiple_faces", 300 + i * 600, 3, id=f"mf{i}", details={"server_check": "seen", "server_static": True})
              for i in range(3)]
    r = run(poster)
    assert r.findings == [] and r.level == "low"
    unseen = [ev("multiple_faces", 300 + i * 600, 3, id=f"mu{i}", details={"server_check": "not_seen"}) for i in range(3)]
    assert run(unseen).findings == []
    real = [ev("multiple_faces", 300 + i * 600, 3, id=f"mr{i}", details={"server_check": "seen"}) for i in range(3)]
    assert run(real).level == "high"


def test_coverage_never_trusts_silence_about_the_server():
    unsupported = ev("detection_unsupported", 5, 0, counted=False, details={"detector": "face"})
    assert run([unsupported], server_checked=False).level == "insufficient"
    assert run(ai_assist=False, server_checked=False).level == "insufficient"
    assert run(server_checked=True, ai_assist=False).level == "low"


def test_p2_today_no_browser_events_no_server_check_is_insufficient():
    r = run(browser=False, server_checked=False, phase="screening")
    assert r.level == "insufficient" and {"face", "focus"} <= set(r.coverage.not_checked)


def test_no_browser_marker_means_focus_and_browser_face_are_not_checked():
    r = run(browser=False, server_checked=False)
    assert r.level == "insufficient" and "focus" in r.coverage.not_checked and "face" in r.coverage.not_checked
    r = run(browser=False, server_checked=True)  # the server covers face; tab switches still need the browser
    assert r.level == "insufficient" and r.coverage.not_checked[0] == "focus"
    usb_marker = ev("detection_unsupported", 0, 0, counted=False, details={"detector": "usb"})
    assert run([usb_marker], browser=False, server_checked=False).coverage.checked == ["face", "focus", "recording"]


def finding_levels(r):
    return [f.level for f in r.findings]


def test_honest_long_oa_is_low_not_high():
    r = long_honest_oa()
    assert r.level == "low" and r.findings == []
    assert {"usb", "window_management"} <= set(r.coverage.not_checked)


def test_honest_long_oa_with_browser_detectors_only_is_low():
    r = long_honest_oa(not_checked=["server_video", "usb", "window_management"])
    assert r.level == "low"


def test_otherwise_honest_long_oa_with_two_tab_switches_is_high():
    """(user 30/11) no company lets a candidate look things up: leaving the exam tab at all is high, however long the OA."""
    r = long_honest_oa(extra=[ev("tab_switch", 2000, 4, id="ts1"), ev("tab_switch", 7000, 3, id="ts2")])
    assert r.level == "high" and rules(r) == ["R2"]
    assert r.findings[0].text == "Chuyển tab 2 lần, tổng 7 giây ở ngoài bài."
    assert r.findings[0].event_ids == ["ts1", "ts2"]


def test_otherwise_honest_long_oa_with_one_other_face_episode_is_high():
    r = long_honest_oa(extra=[ev("multiple_faces", 5000, 3, id="mf")])
    assert r.level == "high" and rules(r) == ["R1"]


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


def test_tab_switch_then_pasted_code_is_high_now_that_internal_pastes_are_tagged():
    """The R3 combination is high by itself (user 01/12): in phase 2, where one tab switch is not high, it alone makes
    the phase high. A paste the FE tagged as the editor's own copy is not counted."""
    events = [ev("tab_switch", 1200, 20, id="t"), ev("paste_large", 1235, 0, id="p", severity="high")]
    r = run(events, phase="screening")
    assert r.level == "high" and rules(r) == ["R3"]
    r = run(events)  # in the OA the tab switch itself is high (R2) too
    assert r.level == "high" and rules(r) == ["R2", "R3"]
    internal = [events[0], ev("paste_large", 1235, 0, id="p", details={"internal": True})]
    assert run(internal, phase="screening").findings == []


def test_dense_tab_switches_are_high():
    r = run([ev("tab_switch", 1000 + i * 25, 3) for i in range(7)])
    assert r.level == "high" and rules(r) == ["R2"]
    r = run([ev("tab_switch", 1000 + i * 25, 3) for i in range(7)], phase="screening")  # the burst rule of phase 2
    assert r.level == "high" and rules(r) == ["R2"] and "7 lần trong vòng 5 phút" in r.findings[0].text


def test_three_episodes_of_other_faces_are_high():
    r = run([ev("multiple_faces", 300 + i * 900, 3, source="server") for i in range(3)], phase="interview")
    assert r.level == "high"


def test_one_episode_of_other_faces_is_high():
    """(user 30/11) the invitation asks the candidate to sit alone."""
    r = run([ev("multiple_faces", 300, 3, source="server")], phase="interview")
    assert r.level == "high" and rules(r) == ["R1"]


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
    assert run([e]).level == "high"
    assert run([e.model_copy(update={"review_status": "dismissed"})]).level == "low"


def test_hr_confirmed_evidence_is_marked_but_does_not_change_the_level():
    e = ev("multiple_faces", 100, 8, id="m")
    c = run([e.model_copy(update={"review_status": "confirmed"})])
    assert c.level == run([e]).level == "high"
    assert "HR đã xác nhận" in c.findings[0].text


def test_oa_gaze_share_in_one_task_with_focus_marks():
    focus = [FocusMark(task_id="coding", at=T0), FocusMark(task_id="mcq", at=T0 + 2400)]
    events = [ev("gaze_away", 100 + i * 200, 60, id=f"g{i}") for i in range(7)]  # 420 s: 17.5 % of the task, 11.7 % of the exam
    assert run(events, focus=focus).level == "low"
    events = [ev("gaze_away", 100 + i * 200, 110, id=f"g{i}") for i in range(7)]  # 770 s of 2400 s = 32 %
    assert "R4" in rules(run(events, focus=focus))
