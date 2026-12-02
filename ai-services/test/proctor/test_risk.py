"""Rules R1-R7, level, coverage, HR review and wording of the proctor risk brain."""
from app.proctor.risk_models import AnswerWindow, FocusMark, RiskEvent, Station, TaskResult
from app.proctor.risk import assess
from test.proctor.risk_helpers import HOUR, T0, ev, req, rules, run

NO_SERVER = ["server_video"]  # the server did not check the video: only the browser detectors count


def finding(result, rule):
    return next(f for f in result.findings if f.rule == rule)


# --- which events may make findings -------------------------------------------------------------------------------------

def test_empty_log_with_full_coverage_is_low():
    r = run()
    assert r.level == "low" and r.findings == [] and not r.provisional
    assert len(r.reasons) == 1


def test_uncounted_dismissed_stale_duplicate_events_make_no_finding():
    evs = [
        ev("phone_detected", 10, 3, id="a", counted=False),
        ev("phone_detected", 100, 3, id="b", review_status="dismissed"),
        ev("phone_detected", 200, 3, id="c", details={"stale": True}),
        ev("phone_detected", 300, 3, id="d", details={"duplicate_of": "x"}),
    ]
    r = run(evs)
    assert r.findings == [] and r.level == "low"


def test_confirmed_event_is_marked_in_the_finding_text():
    r = run([ev("phone_detected", 10, 3, id="p", review_status="confirmed")])
    assert "HR đã xác nhận" in finding(r, "R1").text
    r = run([ev("phone_detected", 10, 3, id="p", review_status="confirmed")], language="en")
    assert "confirmed by HR" in finding(r, "R1").text


def test_unreviewed_finding_has_no_confirmed_mark():
    r = run([ev("phone_detected", 10, 3)])
    assert "xác nhận" not in finding(r, "R1").text


# --- R1 ------------------------------------------------------------------------------------------------------------------

def test_r1_one_multiple_faces_episode_is_high():
    """(user 30/11) the invitation asks the candidate to sit alone: one counted episode is high."""
    r = run([ev("multiple_faces", 100, 5, id="m1")])
    f = finding(r, "R1")
    assert f.level == "high" and f.event_ids == ["m1"] and f.t == T0 + 100
    assert f.text == "Có nhiều khuôn mặt trong khung hình 1 lần, tổng 5 giây."
    assert r.level == "high"


def test_r1_a_face_episode_shorter_than_3s_is_medium_from_3s_high():
    """(user 01/12) someone walking past or a 2 s browser flicker is not high on its own."""
    for dur, level in ((1, "medium"), (2.9, "medium"), (3, "high")):
        r = run([ev("multiple_faces", 100, dur, id="m1")])
        assert finding(r, "R1").level == level and r.level == level


def test_r1_a_short_face_episode_the_server_saw_or_hr_confirmed_is_high():
    assert finding(run([ev("multiple_faces", 100, 2, source="server")]), "R1").level == "high"
    assert finding(run([ev("multiple_faces", 100, 2, details={"server_check": "seen"})]), "R1").level == "high"
    assert finding(run([ev("multiple_faces", 100, 2, review_status="confirmed")]), "R1").level == "high"


def test_r1_multiple_faces_text_in_english():
    r = run([ev("multiple_faces", 100, 5)], language="en")
    assert finding(r, "R1").text == "Episodes with more than one face in the frame: 1, 5 seconds in total."


def test_r1_one_long_episode_among_short_ones_makes_all_of_them_one_high_finding():
    r = run([ev("multiple_faces", 100, 2, id="a"), ev("multiple_faces", 900, 3, id="b"), ev("multiple_faces", 2000, 2, id="c")])
    f = finding(r, "R1")
    assert f.level == "high" and f.event_ids == ["a", "b", "c"] and r.level == "high"


def test_r1_short_episodes_do_not_add_up_to_high():
    """Each episode is judged on its own length: two 2 s episodes are one medium finding with both."""
    r = run([ev("multiple_faces", 100, 2, id="a"), ev("multiple_faces", 900, 2, id="b")])
    f = finding(r, "R1")
    assert rules(r) == ["R1"] and f.level == "medium" and f.event_ids == ["a", "b"]
    assert f.text == "Có nhiều khuôn mặt trong khung hình 2 lần, tổng 4 giây."


def test_r1_phone_one_is_medium_two_close_together_is_high():
    assert finding(run([ev("phone_detected", 100, 3)]), "R1").level == "medium"
    r = run([ev("phone_detected", 100, 3, id="a"), ev("phone_detected", 109, 3, id="b")])
    assert finding(r, "R1").level == "high" and finding(r, "R1").event_ids == ["a", "b"]
    assert "trong vòng 5 phút" in finding(r, "R1").text
    r = run([ev("phone_detected", 100, 3, id="a"), ev("phone_detected", 109, 3, id="b")], language="en")
    assert "within 5 minutes" in finding(r, "R1").text


def test_r1_phone_scattered_stays_medium():
    r = run([ev("phone_detected", 100, 3, id="a"), ev("phone_detected", 935, 3, id="b")])
    f = finding(r, "R1")
    assert f.level == "medium" and f.event_ids == ["a", "b"] and "2 lần" in f.text
    r = run([ev("phone_detected", t, 3, id=str(t)) for t in (100, 900, 1800)])
    assert finding(r, "R1").level == "medium"


def test_r1_phone_window_edge_is_five_minutes_inclusive():
    """Same edge as R2: starts exactly 300 s apart count as one burst."""
    r = run([ev("phone_detected", 100, 3, id="a"), ev("phone_detected", 400, 3, id="b")])
    assert finding(r, "R1").level == "high"
    r = run([ev("phone_detected", 100, 3, id="a"), ev("phone_detected", 401, 3, id="b")])
    assert finding(r, "R1").level == "medium"


def test_r1_phone_and_faces_are_separate_findings():
    r = run([ev("phone_detected", 100, 3), ev("multiple_faces", 500, 6)])
    assert rules(r).count("R1") == 2


def test_r1_multiple_faces_is_high_in_every_phase():
    for phase in ("oa", "screening", "interview"):
        assert finding(run([ev("multiple_faces", 100, 6)], phase=phase), "R1").level == "high"


def test_r1_one_secondary_monitor_episode_is_high_in_every_phase():
    """(user 01/12) a second screen is plugged in: one counted episode is high, like a tab switch."""
    for phase in ("oa", "screening", "interview"):
        r = run([ev("secondary_monitor", 100, 30, id="sm", details={"extended": True})], phase=phase)
        f = finding(r, "R1")
        assert rules(r) == ["R1"] and f.level == "high" and f.event_ids == ["sm"] and f.t == T0 + 100 and r.level == "high"
        assert f.text == "Có màn hình phụ 1 lần, tổng 30 giây."


def test_r1_secondary_monitor_counts_all_episodes_and_the_union_of_their_time_in_english():
    evs = [ev("secondary_monitor", 100, 30, id="a"), ev("secondary_monitor", 2000, 10, id="b")]
    f = finding(run(evs, language="en"), "R1")
    assert f.event_ids == ["a", "b"] and f.text == "Second screen connected: 2 time(s), 40 seconds in total."


def test_r1_secondary_monitor_dismissed_or_uncounted_does_not_count():
    evs = [ev("secondary_monitor", 100, 30, id="d", review_status="dismissed"),
           ev("secondary_monitor", 200, 30, id="u", counted=False)]
    r = run(evs)
    assert rules(r) == [] and r.level == "low"


def test_r1_secondary_monitor_and_faces_are_separate_findings():
    r = run([ev("secondary_monitor", 100, 30), ev("multiple_faces", 200, 5)])
    assert rules(r) == ["R1", "R1"]


def test_r1_second_screen_that_lost_its_end_runs_to_the_end_of_the_phase_in_the_report():
    """The tab was closed with the screen still plugged in: no end ever came. Not "0 seconds"."""
    r = run([RiskEvent(id="sm", kind="secondary_monitor", started_at=T0 + 1)])
    assert finding(r, "R1").text == "Có màn hình phụ 1 lần, tổng 3599 giây."


def test_r1_second_screen_across_a_reload_is_one_period_in_the_report():
    evs = [RiskEvent(id="sm1", kind="secondary_monitor", started_at=T0 + 1),
           RiskEvent(id="sm2", kind="secondary_monitor", started_at=T0 + 1198),  # the new run checks before its marker
           ev("device_change", 1200, id="inv2", counted=False, details={"inventory": True})]
    f = finding(run(evs), "R1")
    assert f.event_ids == ["sm1", "sm2"] and f.text == "Có màn hình phụ 1 lần, tổng 3599 giây."


def test_r1_second_screen_flapping_within_ten_seconds_is_one_period():
    evs = [ev("secondary_monitor", 100, 30, id="a"), ev("secondary_monitor", 135, 15, id="b")]  # 5 s apart
    assert finding(run(evs), "R1").text == "Có màn hình phụ 1 lần, tổng 50 giây."


# --- R2 ------------------------------------------------------------------------------------------------------------------

def tabs(n, gap=60.0, start=100.0):
    return [ev("tab_switch", start + i * gap, 2, id=f"t{i}") for i in range(n)]


def test_r2_one_tab_switch_is_high_in_oa_and_interview():
    """(user 30/11) no company lets a candidate look things up: one counted tab switch is high in phases 1 and 3."""
    for phase in ("oa", "interview"):
        r = run([ev("tab_switch", 100, 2, id="t")], phase=phase)
        f = finding(r, "R2")
        assert rules(r) == ["R2"] and f.level == "high" and f.event_ids == ["t"] and f.t == T0 + 100 and r.level == "high"
        assert f.text == "Chuyển tab 1 lần, tổng 2 giây ở ngoài bài."


def test_r2_strict_text_counts_all_switches_and_the_union_of_their_time():
    evs = [ev("tab_switch", 100, 10, id="a"), ev("tab_switch", 105, 10, id="b"), ev("tab_switch", 2000, 20, id="c")]
    r = run(evs)
    f = finding(r, "R2")
    assert f.event_ids == ["a", "b", "c"] and f.text == "Chuyển tab 3 lần, tổng 35 giây ở ngoài bài."  # 100-115 and 2000-2020
    en = finding(run(evs, language="en"), "R2")
    assert en.text == "Tab switches: 3, 35 seconds away in total."


def test_r2_strict_tab_switches_are_not_a_burst_scattered_ones_count_too():
    r = run(tabs(3, gap=1000))  # far more than five minutes apart
    assert finding(r, "R2").level == "high" and len(finding(r, "R2").event_ids) == 3


def test_r2_strict_open_tab_switch_runs_to_now_only_during_the_phase():
    open_tab = RiskEvent(id="open", kind="tab_switch", started_at=T0 + 3000)  # no end
    r = run([open_tab], live=True)  # during the phase: still away
    assert finding(r, "R2").text == "Chuyển tab 1 lần, tổng 600 giây ở ngoài bài."  # 3000 -> 3600
    r = run([open_tab])  # the report after the phase: its end was lost, never "3300 s away" for a 3 s glance
    assert finding(r, "R2").level == "high" and finding(r, "R2").text == "Chuyển tab 1 lần, tổng 0 giây ở ngoài bài."


def test_r2_strict_dismissed_uncounted_or_stale_tab_switches_do_not_count():
    evs = [ev("tab_switch", 100, 2, id="d", review_status="dismissed"), ev("tab_switch", 200, 2, id="u", counted=False),
           ev("tab_switch", 300, 2, id="s", details={"stale": True})]
    assert run(evs).findings == []


# the burst rule stays in phase 2 (screening): there a few tab switches are only noise until R7 says "while answering"

def test_r2_screening_three_tab_switches_in_five_minutes_is_medium():
    r = run(tabs(3, gap=100), phase="screening")
    assert finding(r, "R2").level == "medium" and len(finding(r, "R2").event_ids) == 3
    assert finding(r, "R2").text == "Chuyển tab: 3 lần trong vòng 5 phút."


def test_r2_screening_two_tab_switches_is_nothing():
    assert run(tabs(2, gap=10), phase="screening").findings == []


def test_r2_screening_six_tab_switches_in_five_minutes_is_high():
    assert finding(run(tabs(6, gap=50), phase="screening"), "R2").level == "high"


def test_r2_screening_spread_over_more_than_five_minutes_is_nothing():
    assert run(tabs(6, gap=301), phase="screening").findings == []


def test_r2_screening_window_edge_is_five_minutes_inclusive():
    evs = [ev("tab_switch", 0, 1), ev("tab_switch", 150, 1), ev("tab_switch", 300, 1)]
    r = run(evs, phase="screening")
    assert rules(r) == ["R2"] and finding(r, "R2").level == "medium"
    assert run([ev("tab_switch", 0, 1), ev("tab_switch", 150, 1), ev("tab_switch", 301, 1)], phase="screening").findings == []


def gazes(n, gap=40.0, start=100.0, dur=6.0, kind="gaze_away"):
    return [ev(kind, start + i * gap, dur, id=f"{kind}{start}-{i}") for i in range(n)]


def test_r2_gaze_four_is_medium_eight_is_high():
    assert finding(run(gazes(4)), "R2").level == "medium"
    assert run(gazes(3)).findings == []


def server_gazes(n, **kw):
    return [e.model_copy(update={"source": "server"}) for e in gazes(n, **kw)]


def test_r2_browser_only_gaze_stops_at_medium_high_needs_the_server():
    assert finding(run(gazes(8, gap=30)), "R2").level == "medium"
    assert finding(run(gazes(12, gap=20)), "R2").level == "medium"
    assert finding(run(server_gazes(8, gap=30)), "R2").level == "high"
    seen = [e.model_copy(update={"details": {"server_check": "seen"}}) for e in gazes(8, gap=30)]
    assert finding(run(seen), "R2").level == "high"


def test_r2_high_needs_eight_strong_gazes_not_one():
    evs = gazes(7, gap=30) + [e.model_copy(update={"source": "server"}) for e in gazes(1, start=400)]
    assert finding(run(evs), "R2").level == "medium"


def test_r2_browser_gaze_the_server_did_not_see_is_dropped():
    evs = [e.model_copy(update={"details": {"server_check": "not_seen"}}) for e in gazes(8, gap=30)]
    assert run(evs).findings == []


def test_r2_gaze_away_is_ignored_in_screening_even_if_counted():
    assert run(gazes(8, gap=30), phase="screening").findings == []


def test_r2_gaze_down_sustained_counts_only_in_interview():
    evs = gazes(4, kind="gaze_down_sustained")
    assert rules(run(evs, phase="interview")) == ["R2"]
    assert run(evs, phase="oa").findings == []
    assert run(evs, phase="screening").findings == []


def test_r2_gaze_away_and_down_sustained_are_counted_apart():
    evs = gazes(2) + gazes(2, start=240, kind="gaze_down_sustained")
    assert run(evs, phase="interview").findings == []


def test_r2_down_sustained_has_its_own_label():
    r = run(gazes(4, kind="gaze_down_sustained"), phase="interview")
    assert "Cúi nhìn xuống" in finding(r, "R2").text
    r = run(gazes(8, gap=30, kind="gaze_down_sustained"), phase="interview", language="en")
    assert finding(r, "R2").level == "high" and "Looking down" in finding(r, "R2").text


def test_r2_tabs_and_gazes_are_not_mixed():
    evs = tabs(2, gap=10) + gazes(3, start=500)  # 3 gazes alone are nothing; the 2 tab switches are their own finding
    r = run(evs)
    assert rules(r) == ["R2"] and finding(r, "R2").event_ids == ["t0", "t1"]
    assert "Chuyển tab 2 lần" in finding(r, "R2").text


# --- R3 ------------------------------------------------------------------------------------------------------------------

def test_r3_tab_switch_then_paste_within_60s_is_high():
    r = run([ev("tab_switch", 100, 10, id="t"), ev("paste_large", 170, 0, id="p")])  # 60 s after the tab was back
    f = finding(r, "R3")
    assert f.level == "high" and f.event_ids == ["t", "p"] and f.t == T0 + 100


def test_r3_internal_paste_is_skipped():
    evs = [ev("tab_switch", 100, 10), ev("paste_large", 120, 0, details={"internal": True})]
    assert "R3" not in rules(run(evs))


def test_r3_n_counts_distinct_pastes_not_pairs():
    evs = [ev("tab_switch", 100, 5, id="t1"), ev("tab_switch", 110, 5, id="t2"), ev("paste_large", 130, 0, id="p")]
    f = finding(run(evs, language="en"), "R3")
    assert "(1 time(s))" in f.text and set(f.event_ids) == {"t1", "t2", "p"}


def test_r3_device_inventory_snapshot_is_not_a_device_change():
    evs = [ev("device_change", 100, 0, id="inv", details={"inventory": True}), ev("multiple_faces", 130, 2)]
    assert "R3" not in rules(run(evs))


def test_r3_paste_after_more_than_60s_is_nothing():
    assert "R3" not in rules(run([ev("tab_switch", 100, 10), ev("paste_large", 171, 0)]))


def test_r3_paste_before_tab_switch_is_nothing():
    assert "R3" not in rules(run([ev("tab_switch", 100, 10), ev("paste_large", 50, 0)]))


def test_r3_device_change_then_multiple_faces_or_gaze_is_medium():
    r = run([ev("device_change", 100, 0, id="d"), ev("multiple_faces", 150, 1, id="m")])
    assert finding(r, "R3").level == "medium" and finding(r, "R3").event_ids == ["d", "m"]
    r = run([ev("device_change", 100, 0, id="d"), ev("gaze_away", 160, 6, id="g")])
    assert finding(r, "R3").level == "medium"
    assert run([ev("device_change", 100, 0), ev("gaze_away", 161, 6)]).findings == []


def test_r3_device_change_then_gaze_is_ignored_in_screening():
    assert run([ev("device_change", 100, 0), ev("gaze_away", 120, 6)], phase="screening").findings == []


def test_r3_copy_or_cut_then_tab_switch_within_30s_is_medium():
    for key in ("copy", "cut"):
        r = run([ev("clipboard", 100, 0, id="c", details={"key": key}), ev("tab_switch", 130, 5, id="t")])
        assert finding(r, "R3").level == "medium" and finding(r, "R3").event_ids == ["c", "t"]
    assert "R3" not in rules(run([ev("clipboard", 100, 0, details={"key": "copy"}), ev("tab_switch", 131, 5)]))
    assert "R3" not in rules(run([ev("clipboard", 100, 0, details={"key": "devtools"}), ev("tab_switch", 110, 5)]))


def test_r3_copy_then_tab_switch_with_the_frontend_event_shape():
    copy = ev("key_shortcut", 100, 0, id="k", counted=True, source="browser", details={"key": "copy"})
    r = run([copy, ev("tab_switch", 120, 4, id="t")])
    assert finding(r, "R3").level == "medium" and finding(r, "R3").event_ids == ["k", "t"]
    cut = ev("key_shortcut", 100, 0, id="k", details={"key": "cut"})
    assert "R3" in rules(run([cut, ev("tab_switch", 125, 4)]))
    devtools = ev("key_shortcut", 100, 0, id="k", details={"key": "devtools"})
    assert "R3" not in rules(run([devtools, ev("tab_switch", 110, 4)]))
    assert "R3" not in rules(run([ev("key_shortcut", 100, 0, id="k", details={"key": "paste"}), ev("tab_switch", 110, 4)]))


def test_r3_one_finding_per_combination_with_all_pairs():
    evs = [ev("tab_switch", 100, 5, id="t1"), ev("paste_large", 120, 0, id="p1"),
           ev("tab_switch", 1000, 5, id="t2"), ev("paste_large", 1010, 0, id="p2")]
    f = finding(run(evs), "R3")
    assert f.event_ids == ["t1", "p1", "t2", "p2"]


# --- R4 ------------------------------------------------------------------------------------------------------------------

def test_r4_oa_task_frame_from_focus_marks():
    focus = [FocusMark(task_id="q1", at=T0 + 0), FocusMark(task_id="q2", at=T0 + 1800)]
    evs = [ev("gaze_away", 1800 + 10 + i * 20, 12, id=f"g{i}") for i in range(2)]  # 24 s of 1800 s: low share
    assert "R4" not in rules(run(evs, focus=focus))
    evs = [ev("tab_switch", 1800 + 20 * i, 12, id=f"t{i}") for i in range(2)]
    evs += [ev("gaze_away", 2000 + 100 * i, 100, id=f"g{i}") for i in range(5)]  # 24 + 500 s of 1800 s: 29 %
    assert "R4" not in rules(run(evs, focus=focus))
    evs += [ev("gaze_away", 2900, 40, id="gx")]  # 564 s of 1800 s: 31 %
    r = run(evs, focus=focus)
    f = finding(r, "R4")
    assert f.level == "medium" and "q2" in f.text and "gx" in f.event_ids


def test_r4_focus_marks_of_the_same_task_are_summed():
    focus = [FocusMark(task_id="a", at=T0), FocusMark(task_id="b", at=T0 + 1000),
             FocusMark(task_id="a", at=T0 + 2000), FocusMark(task_id="b", at=T0 + 2200)]
    # task a frames: 0-1000 and 2000-2200 -> 1200 s; 400 s of gaze inside them = 33 %
    evs = [ev("gaze_away", 100, 200, id="g1"), ev("gaze_away", 2000, 200, id="g2")]
    assert "q" not in finding(run(evs, focus=focus), "R4").text
    assert finding(run(evs, focus=focus), "R4").level == "medium"


def test_r4_without_focus_uses_the_whole_exam_frame():
    evs = [ev("gaze_away", 200 + i * 400, 130, id=f"g{i}") for i in range(3)]  # 390 s of 1200 s = 32.5 %
    r = run(evs, started_at=T0, ended_at=T0 + 1200, recording_parts=[{"started_at": T0, "ended_at": T0 + 1200}])
    assert "R4" in rules(r)


def test_r4_interview_stations():
    stations = [Station(t0=T0, t1=T0 + 600, kind="coding"), Station(t0=T0 + 600, t1=T0 + 3600, kind="qa")]
    evs = [ev("tab_switch", 10 + i * 70, 60, id=f"t{i}") for i in range(3)]  # 180 s of 600 s = 30 %
    f = finding(run(evs, phase="interview", stations=stations), "R4")
    assert f.level == "medium" and "bài code" in f.text
    f = finding(run(evs, phase="interview", stations=[Station(t0=T0, t1=T0 + 600, kind="qa")], language="en"), "R4")
    assert "Q&A part" in f.text
    f = finding(run(evs, phase="interview", stations=[Station(t0=T0, t1=T0 + 600, kind="weird")]), "R4")
    assert "Phần 1" in f.text and "weird" not in f.text


def r4a_req(events, passed=True, **kw):
    focus = [FocusMark(task_id="code", at=T0), FocusMark(task_id="mcq", at=T0 + 2000)]
    return run(events, focus=focus, task_results=[TaskResult(task_id="code", all_passed=passed)], **kw)


def test_r4a_paste_in_a_coding_task_that_passed_all_tests_is_high():
    r = r4a_req([ev("paste_large", 500, 0, id="p")])
    f = finding(r, "R4")
    assert f.level == "high" and f.event_ids == ["p"] and r.level == "high" and f.t == T0 + 500


def test_r4a_internal_paste_is_skipped():
    assert r4a_req([ev("paste_large", 500, 0, details={"internal": True})]).findings == []


def test_r4a_not_when_tests_did_not_pass():
    assert r4a_req([ev("paste_large", 500, 0)], passed=False).findings == []


def test_r4a_not_when_the_paste_is_in_another_task():
    assert r4a_req([ev("paste_large", 2500, 0)]).findings == []


def test_r4a_not_without_focus_marks():
    r = run([ev("paste_large", 500, 0)], task_results=[TaskResult(task_id="code", all_passed=True)])
    assert r.findings == []


def test_r4a_not_in_other_phases_and_dismissed_paste_removes_it():
    assert "R4" not in rules(run([ev("paste_large", 500, 0)], phase="interview", task_results=[TaskResult(task_id="code", all_passed=True)],
                                 focus=[FocusMark(task_id="code", at=T0)]))
    p = ev("paste_large", 500, 0, id="p")
    assert r4a_req([p]).level == "high"
    r = r4a_req([p.model_copy(update={"review_status": "dismissed"})])
    assert r.findings == [] and r.level == "low"


def test_r4_tiny_frames_are_skipped():
    focus = [FocusMark(task_id="a", at=T0), FocusMark(task_id="b", at=T0 + 30)]
    assert "R4" not in rules(run([ev("tab_switch", 5, 20)], focus=focus, started_at=T0, ended_at=T0 + 30))


def test_r4_gaze_in_screening_is_ignored():
    stations = [Station(t0=T0, t1=T0 + 600, kind="qa")]
    evs = [ev("gaze_away", 0, 300)]
    assert run(evs, phase="screening", stations=stations).findings == []


# --- R5 ------------------------------------------------------------------------------------------------------------------

def test_r5_gaze_total_over_15_percent_is_medium():
    evs = [ev("gaze_away", i * 600, 100, id=f"g{i}") for i in range(6)]  # 600 s of 3600 s = 16.7 %, one per 10 min
    f = finding(run(evs), "R5")
    assert f.level == "medium" and len(f.event_ids) == 6 and f.t == T0


def test_r5_exactly_15_percent_is_nothing():
    evs = [ev("gaze_away", i * 600, 90, id=f"g{i}") for i in range(6)]  # 540 s
    assert run(evs).findings == []


def test_r5_overlapping_gaze_episodes_are_not_double_counted():
    evs = [ev("gaze_away", 0, 400, id="a"), ev("gaze_away", 100, 400, id="b")]  # union 500 s = 13.9 %
    assert "R5" not in rules(run(evs))


def test_r5_ignored_in_screening():
    assert run([ev("gaze_away", 0, 3000)], phase="screening").findings == []


# --- R6 ------------------------------------------------------------------------------------------------------------------

def test_r6_server_recording_gap_event_is_medium_and_names_the_range():
    r = run([ev("recording_gap", 600, 90, id="gap", source="server")])
    f = finding(r, "R6")
    assert f.level == "medium" and f.event_ids == ["gap"] and "10:00" in f.text and "11:30" in f.text


def test_r6_from_parts_when_server_has_not_checked():
    parts = [{"started_at": T0, "ended_at": T0 + 1000}, {"started_at": T0 + 1100, "ended_at": T0 + HOUR}]
    r = run([], recording_parts=parts, not_checked=NO_SERVER)
    f = finding(r, "R6")
    assert f.level == "medium" and f.event_ids == [] and f.t == T0 + 1000


def test_r6_from_parts_while_server_is_checking():
    parts = [{"started_at": T0, "ended_at": T0 + 1000}, {"started_at": T0 + 1100, "ended_at": T0 + HOUR}]
    assert "R6" in rules(run([], recording_parts=parts, server_checking=True))


def test_r6_server_gaps_need_more_than_60s_in_total():
    assert run([ev("recording_gap", 600, 35, id="g1", source="server")]).findings == []
    r = run([ev("recording_gap", 600, 35, id="g1", source="server"), ev("recording_gap", 1200, 35, id="g2", source="server")])
    f = finding(r, "R6")
    assert f.level == "medium" and f.event_ids == ["g1", "g2"]


def test_r6_parts_are_not_used_once_the_server_has_checked():
    parts = [{"started_at": T0, "ended_at": T0 + 1000}, {"started_at": T0 + 1100, "ended_at": T0 + HOUR}]
    assert run([], recording_parts=parts).findings == []


def test_r6_gap_of_60s_or_less_is_nothing_and_leading_trailing_holes_count():
    parts = [{"started_at": T0, "ended_at": T0 + 1000}, {"started_at": T0 + 1060, "ended_at": T0 + HOUR}]
    assert run([], recording_parts=parts, not_checked=NO_SERVER).findings == []
    parts = [{"started_at": T0 + 100, "ended_at": T0 + HOUR}]  # 100 s missing at the start
    assert "R6" in rules(run([], recording_parts=parts, not_checked=NO_SERVER))
    parts = [{"started_at": T0, "ended_at": T0 + HOUR - 100}]
    assert "R6" in rules(run([], recording_parts=parts, not_checked=NO_SERVER))


def test_r6_overlapping_parts_are_merged():
    parts = [{"started_at": T0, "ended_at": T0 + 2000}, {"started_at": T0 + 1500, "ended_at": T0 + HOUR}]
    assert run([], recording_parts=parts, not_checked=NO_SERVER).findings == []


def test_r6_no_parts_is_a_coverage_gap_not_a_finding():
    r = run([], recording_parts=[])
    assert r.findings == [] and r.level == "insufficient" and "recording" in r.coverage.not_checked


# --- R7 ------------------------------------------------------------------------------------------------------------------

def windows():
    return [AnswerWindow(question_id=f"q{i}", asked_at=T0 + 1000 * i + 100, start=T0 + 1000 * i + 110, end=T0 + 1000 * i + 200)
            for i in range(3)]


def test_r7_tab_switch_during_one_answer_is_medium():
    r = run([ev("tab_switch", 150, 5, id="t")], phase="screening", answer_windows=windows())
    f = finding(r, "R7")
    assert f.level == "medium" and f.event_ids == ["t"] and f.t == T0 + 150


def test_r7_window_runs_from_the_question_not_the_start_of_the_answer():
    r = run([ev("tab_switch", 105, 2)], phase="screening", answer_windows=windows())  # after asked_at, before start
    assert "R7" in rules(r)


def test_r7_two_answers_with_tab_switches_is_high():
    r = run([ev("tab_switch", 150, 5, id="a"), ev("tab_switch", 1150, 5, id="b")], phase="screening", answer_windows=windows())
    f = finding(r, "R7")
    assert f.level == "high" and f.event_ids == ["a", "b"]


def test_r7_two_switches_in_the_same_answer_is_one_question():
    r = run([ev("tab_switch", 120, 2), ev("tab_switch", 160, 2)], phase="screening", answer_windows=windows())
    assert finding(r, "R7").level == "medium"


def test_r7_tab_switch_outside_windows_is_nothing():
    assert run([ev("tab_switch", 500, 5)], phase="screening", answer_windows=windows()).findings == []


def test_r7_window_without_an_end_runs_to_the_end_of_the_session():
    w = [AnswerWindow(question_id="q", asked_at=T0 + 100, start=None, end=None)]
    assert rules(run([ev("tab_switch", 150, 5)], phase="screening", answer_windows=w)) == ["R7"]
    assert rules(run([ev("tab_switch", 3000, 5)], phase="screening", answer_windows=w)) == ["R7"]
    assert run([ev("tab_switch", 50, 5)], phase="screening", answer_windows=w).findings == []


def test_r7_open_window_ends_at_the_next_question_so_one_tab_switch_counts_once():
    w = [AnswerWindow(question_id="q0", asked_at=T0 + 100, start=None, end=None),
         AnswerWindow(question_id="q1", asked_at=T0 + 1100, start=T0 + 1110, end=T0 + 1200)]
    r = run([ev("tab_switch", 1150, 5, id="t")], phase="screening", answer_windows=w)
    assert finding(r, "R7").level == "medium" and finding(r, "R7").event_ids == ["t"]
    assert "1 câu" in finding(r, "R7").text
    # still counted for the open question when it falls inside it
    r = run([ev("tab_switch", 500, 5, id="a"), ev("tab_switch", 1150, 5, id="b")], phase="screening", answer_windows=w)
    assert finding(r, "R7").level == "high"
    # unsorted input gives the same result
    assert run([ev("tab_switch", 1150, 5)], phase="screening", answer_windows=w[::-1]).level == "medium"


def test_r7_other_phases_do_not_use_answer_windows():
    assert "R7" not in rules(run([ev("tab_switch", 150, 5)], phase="oa", answer_windows=windows()))


# --- level and coverage --------------------------------------------------------------------------------------------------

def test_level_is_the_highest_finding():
    r = run([ev("multiple_faces", 100, 6)] + gazes(4, start=1000))  # R1 high, R2 (gaze) medium
    assert r.level == "high"
    assert [f.level for f in r.findings] == ["high", "medium"]  # high first


def test_ai_assist_off_means_no_face_coverage():
    r = run(ai_assist=False, not_checked=NO_SERVER)
    assert r.level == "insufficient" and "face" in r.coverage.not_checked and "face" not in r.coverage.checked


def test_ai_assist_off_but_server_checked_is_covered():
    r = run(ai_assist=False)  # a recording exists and the server did not report server_video as not checked
    assert r.level == "low" and "face" in r.coverage.checked


def test_detection_unsupported_face_makes_coverage_insufficient():
    r = run([ev("detection_unsupported", 0, 0, counted=False, details={"detector": "face"})], not_checked=NO_SERVER)
    assert r.level == "insufficient" and "face" in r.coverage.not_checked


def test_browser_face_in_merged_not_checked_without_server_check_is_insufficient():
    r = run(not_checked=["face", "server_video", "usb"])
    assert r.level == "insufficient" and "face" in r.coverage.not_checked


def test_detection_unsupported_face_but_server_checked_is_covered():
    r = run([ev("detection_unsupported", 0, 0, counted=False, details={"detector": "face"})])
    assert r.level == "low" and "face" in r.coverage.checked and r.coverage.not_checked == []


def test_detection_unsupported_is_read_even_when_dismissed():
    e = ev("detection_unsupported", 0, 0, counted=False, review_status="dismissed", details={"detector": "face"})
    assert run([e], not_checked=NO_SERVER).level == "insufficient"


def test_focus_is_always_checked_whatever_the_detector_names_say():
    e = ev("detection_unsupported", 0, 0, counted=False, details={"detector": "focus"})
    r = run([e])
    assert r.level == "low" and "focus" in r.coverage.checked


def test_informational_detectors_do_not_make_coverage_insufficient():
    e = ev("detection_unsupported", 0, 0, counted=False, details={"detector": "window_management"})
    r = run([e], not_checked=["usb", "server_audio", "server_voice"])
    assert r.level == "low"
    assert {"usb", "window_management", "server_audio", "server_voice"} <= set(r.coverage.not_checked)


def test_never_low_when_a_required_detector_is_missing():
    for kw in (dict(ai_assist=False, not_checked=NO_SERVER), dict(recording_parts=[])):
        assert run(**kw).level == "insufficient"


def test_findings_with_missing_coverage_keep_their_level():
    r = run([ev("phone_detected", 10, 3)], recording_parts=[])
    assert r.level == "medium" and "recording" in r.coverage.not_checked


def test_server_checking_is_provisional_and_says_so():
    r = run(server_checking=True)
    assert r.provisional and r.level == "low"
    assert "server" in r.note.lower()
    assert not run().provisional


def test_server_checking_does_not_count_as_server_checked_for_face():
    r = run([ev("detection_unsupported", 0, 0, counted=False, details={"detector": "face"})], server_checking=True)
    assert r.level == "insufficient" and r.provisional


# --- HR review ----------------------------------------------------------------------------------------------------------

def test_dismissing_the_only_event_removes_the_finding_and_lowers_the_level():
    e = ev("phone_detected", 100, 3, id="p")
    assert run([e]).level == "medium"
    d = e.model_copy(update={"review_status": "dismissed"})
    r = run([d])
    assert r.findings == [] and r.level == "low"


def dismissed(e):
    return e.model_copy(update={"review_status": "dismissed"})


def test_dismissing_the_only_tab_switch_clears_r2():
    evs = tabs(1)
    r = run(evs)
    assert rules(r) == ["R2"] and r.level == "high"
    r = run([dismissed(evs[0])])
    assert r.findings == [] and r.level == "low"


def test_dismissing_one_of_two_tab_switches_keeps_r2_high_with_one():
    evs = tabs(2, gap=50)
    assert "2 lần" in finding(run(evs), "R2").text
    evs[0] = dismissed(evs[0])
    f = finding(run(evs), "R2")
    assert f.level == "high" and f.event_ids == ["t1"] and "1 lần" in f.text


def test_dismissing_one_of_two_face_episodes_keeps_r1_high_with_one():
    evs = [ev("multiple_faces", 100, 4, id="a"), ev("multiple_faces", 900, 4, id="b")]
    evs[0] = dismissed(evs[0])
    f = finding(run(evs), "R1")
    assert f.level == "high" and f.event_ids == ["b"] and "1 lần" in f.text
    assert run([dismissed(evs[0]), dismissed(evs[1])]).findings == []


def test_dismissing_one_of_three_tab_switches_drops_the_screening_burst():
    evs = tabs(3, gap=50)
    assert rules(run(evs, phase="screening")) == ["R2"]
    evs[1] = dismissed(evs[1])
    assert run(evs, phase="screening").findings == []


def test_dismissing_one_event_of_a_high_screening_burst_lowers_it():
    evs = tabs(6, gap=50)
    assert finding(run(evs, phase="screening"), "R2").level == "high"
    evs[0] = dismissed(evs[0])
    assert finding(run(evs, phase="screening"), "R2").level == "medium"


# --- wording -------------------------------------------------------------------------------------------------------------

def test_reasons_are_one_to_five_short_sentences_in_the_requested_language():
    evs = [ev("phone_detected", 100, 3), ev("multiple_faces", 300, 6)] + tabs(6, gap=40, start=1000) + gazes(8, gap=30, start=2000)
    evs += [ev("device_change", 3000, 0), ev("multiple_faces", 3010, 1)]
    for lang in ("vi", "en"):
        r = run(evs, language=lang)
        assert 1 <= len(r.reasons) <= 5
        assert all(len(s) < 200 for s in r.reasons)
    vi = run(evs, language="vi")
    en = run(evs, language="en")
    assert vi.reasons != en.reasons



def test_level_wording_by_language():
    assert "thấp" in run(language="vi").note.lower()
    assert "low" in run(language="en").note.lower()
    assert "chưa đủ" in run(ai_assist=False, not_checked=NO_SERVER, language="vi").note.lower()
    assert "insufficient" in run(ai_assist=False, not_checked=NO_SERVER, language="en").note.lower()


def test_note_lists_what_was_not_checked():
    r = run(ai_assist=False, not_checked=NO_SERVER, language="en")
    assert "face" in r.note.lower() or "gaze" in r.note.lower()


def test_assess_is_pure_and_deterministic():
    evs = tabs(3, gap=50) + [ev("phone_detected", 5, 3)]
    q = req(evs)
    before = q.model_dump()
    a, b = assess(q), assess(q)
    assert a == b and q.model_dump() == before


# --- final review (29/11) ------------------------------------------------------------------------------------------------

def test_m4_one_tab_switch_spanning_two_answers_counts_once():
    w = [AnswerWindow(question_id="q0", asked_at=T0 + 100, start=T0 + 110, end=T0 + 200),
         AnswerWindow(question_id="q1", asked_at=T0 + 210, start=T0 + 220, end=T0 + 300)]
    r = run([ev("tab_switch", 150, 100, id="t")], phase="screening", answer_windows=w)  # 150-250 reaches into q1
    assert finding(r, "R7").level == "medium" and "1 câu" in finding(r, "R7").text
    assert finding(run([ev("tab_switch", 95, 105, id="t")], phase="screening", answer_windows=w), "R7").level == "medium"
    assert run([ev("tab_switch", 50, 40)], phase="screening", answer_windows=w).findings == []  # ends before the question


def test_r7_one_switch_from_before_the_first_question_covering_two_counts_once():
    w = [AnswerWindow(question_id="q0", asked_at=T0 + 100, start=T0 + 110, end=T0 + 200),
         AnswerWindow(question_id="q1", asked_at=T0 + 210, start=T0 + 220, end=T0 + 300)]
    r = run([ev("tab_switch", 50, 500, id="t")], phase="screening", answer_windows=w)  # 50-550 covers both answers
    assert finding(r, "R7").level == "medium" and "1 câu" in finding(r, "R7").text and finding(r, "R7").event_ids == ["t"]
    r = run([ev("tab_switch", 50, 500, id="t"), ev("tab_switch", 250, 5, id="u")], phase="screening", answer_windows=w)
    assert finding(r, "R7").level == "high"  # the second, separate switch is in q1


def test_c1_server_checked_flag_is_required_and_never_inferred():
    assert run(server_checked=False, ai_assist=False).level == "insufficient"
    assert run(server_checked=True, ai_assist=False).level == "low"
    assert run(server_checked=True, server_checking=True, ai_assist=False).level == "insufficient"
    assert run(server_checked=True, ai_assist=False, not_checked=NO_SERVER).level == "insufficient"
    assert run(server_checked=True, ai_assist=False, recording_parts=[]).level == "insufficient"


def test_r6_from_parts_when_the_server_check_never_ran():
    parts = [{"started_at": T0, "ended_at": T0 + 1000}, {"started_at": T0 + 1100, "ended_at": T0 + HOUR}]
    assert "R6" in rules(run([], recording_parts=parts, server_checked=False))


def test_i1_marker_forms_both_count():
    usb = ev("detection_unsupported", 0, 0, counted=False, details={"detector": "usb"})
    assert run([usb], browser=False).level == "low"
    assert run([], browser=False).level == "insufficient"


def test_i5_details_keep_only_known_keys():
    e = RiskEvent(id="x", kind="device_change", started_at=T0, details={
        "devices": ["Minh's AirPods"], "added": ["x"], "text": "secret", "key": "copy", "inventory": True, "server_check": "seen"})
    assert e.details == {"key": "copy", "inventory": True, "server_check": "seen"}


def test_m2_voice_enrol_has_a_label_and_the_unknown_detector_mark_is_dropped():
    r = run(not_checked=["server_voice_enrol", "?"])
    assert "?" not in r.coverage.not_checked and "server_voice_enrol" in r.coverage.not_checked
    assert "server học giọng" in r.note
    assert "server voice enrolment" in run(not_checked=["server_voice_enrol"], language="en").note


def test_m3_missing_coverage_reason_keeps_its_slot_with_many_findings():
    evs = [ev("phone_detected", 100, 3, id="p"), ev("multiple_faces", 300, 6, id="m"),
           ev("tab_switch", 1000, 2, id="a"), ev("tab_switch", 1030, 2, id="b"), ev("tab_switch", 1060, 2, id="c"),
           ev("gaze_away", 2000, 600, id="g")]  # R1 x2, R2, R4 (whole exam 1h: 16.7 % no), R5 over 15 %
    evs += [ev("device_change", 3000, 0, id="d"), ev("multiple_faces", 3010, 1, id="m2"),
            ev("tab_switch", 3100, 5, id="t"), ev("paste_large", 3120, 0, id="pp"),
            ev("key_shortcut", 3300, 0, id="k", details={"key": "copy"}), ev("tab_switch", 3310, 2, id="t3")]
    r = run(evs, recording_parts=[])
    assert len(r.findings) >= 5 and len(r.reasons) == 5
    assert "chưa kiểm được" in r.reasons[-1].lower()
