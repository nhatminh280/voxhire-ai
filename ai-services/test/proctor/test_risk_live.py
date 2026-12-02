"""The risk brain called DURING a phase (phases 1 and 3) to alert HR once: `RiskResult.alert`.

Live state as the backend has it mid-phase: the phase ends "now", the server has not checked the video yet
(`server_checking`), the last recording part is still growing. Since 30/11 the alert is every "high" finding's text in
findings order (time order), joined by one space: in phases 1 and 3 ONE tab switch (R2) or ONE episode of other faces (R1,
at least 3 s long since 01/12) is high, and since 01/12 ONE second-screen episode (R1) too. Faces only the browser saw carry a "maybe a poster" note until
the server has checked the video; a tab switch, face or second-screen episode still open at "now" adds a "still going on
(N seconds)" tail. Since 01/12 a paste the FE did not tag as the editor's own (R3 after a tab switch, R4a into a
task that passed its tests) is high and alerts too. Every medium-only rule (shares, recording gaps, browser-only
looking away, a lone phone) must stay quiet, and phase 2 never alerts.
Design: docs/orchestrator/thiet-ke-canh-bao-hr.md.
"""
from app.proctor.risk import assess
from app.proctor.risk_models import AnswerWindow, FocusMark, RiskEvent, RiskRequest, TaskResult
from test.proctor.risk_helpers import T0, ev, marker, run

NOW = 600.0  # 10 minutes into the phase

TAB_1 = "Chuyển tab 1 lần, tổng 3 giây ở ngoài bài."
FACE_1 = "Có nhiều khuôn mặt trong khung hình 1 lần, tổng 4 giây."
POSTER = " (có thể là ảnh/poster phía sau, server chưa kiểm video)"


def live(events, phase="oa", **kw):
    base = dict(phase=phase, ended_at=T0 + NOW, server_checked=False, server_checking=True, live=True,
                recording_parts=[{"started_at": T0, "ended_at": T0 + NOW - 8}])  # the last 10 s chunk is not in yet
    base.update(kw)
    return run(events, **base)


def tabs(n, start=100.0, gap=30.0):
    return [ev("tab_switch", start + i * gap, 3, id=f"ts{i}") for i in range(n)]


def face(at=60.0, **kw):
    return ev("multiple_faces", at, 4, id=f"mf{int(at)}", **kw)  # at least MULTI_FACE_HIGH_S: high


def test_one_tab_switch_alerts_with_one_line():
    r = live(tabs(1))
    assert r.level == "high" and r.alert == TAB_1


def test_no_events_no_alert():
    assert live([]).alert == ""


def test_one_face_episode_alerts_with_the_poster_note_in_phase_3():
    r = live([face()], phase="interview")
    assert r.alert == FACE_1 + POSTER  # only the browser saw it (user 30/11)


def test_several_tab_switches_alert_with_their_count_and_total_time():
    r = live(tabs(3))  # 100-103, 130-133, 160-163
    assert r.alert == "Chuyển tab 3 lần, tổng 9 giây ở ngoài bài."


def test_medium_only_rules_never_alert():
    events = [ev("phone_detected", 50, 3, id="ph")]  # R1 medium: one phone
    events += [ev("device_change", 280, 0, id="dc")]  # R3 device change then looking away
    events += [ev("gaze_away", 300 + i * 20, 8, id="g%d" % i, details={"reason": "head_turned"}) for i in range(12)]  # R2/R5
    r = live(events, recording_parts=[{"started_at": T0 + 200, "ended_at": T0 + NOW}])  # R6: first 200 s missing
    assert {f.level for f in r.findings} == {"medium"} and {"R1", "R2", "R3", "R5", "R6"} <= {f.rule for f in r.findings}
    assert r.alert == ""


def test_browser_only_looking_away_stays_quiet_however_often():
    away = [ev("gaze_away", 100 + i * 20, 5, id=f"g{i}", details={"reason": "no_face"}) for i in range(15)]
    assert live(away).alert == ""


def test_alert_is_the_high_finding_not_an_earlier_medium_one():
    events = [ev("phone_detected", 20, 3, id="ph")] + tabs(1, start=200)  # R1 medium first, then R2 high
    r = live(events)
    assert [f.level for f in r.findings] == ["high", "medium"]
    assert r.alert == TAB_1 and r.reasons[0] == r.alert


def test_hr_dismissed_events_do_not_alert():
    events = [ev("tab_switch", 100 + i * 30, 3, id=f"ts{i}", review_status="dismissed") for i in range(6)]
    assert live(events).alert == ""
    assert live([face(review_status="dismissed")], phase="interview").alert == ""


def test_alert_in_english():
    assert live(tabs(2), language="en").alert == "Tab switches: 2, 6 seconds away in total."


def test_after_the_phase_there_is_no_alert_only_the_report():
    r = run(tabs(1))  # `live` false: the report call
    assert r.level == "high" and r.reasons[0] == TAB_1 and r.alert == ""
    assert run([]).alert == ""


def test_phase_2_never_alerts_even_at_high():
    # R7: tab switches while answering two questions is "high" in screening, but phase 2 has no live alert
    windows = [AnswerWindow(question_id=f"q{i}", asked_at=T0 + 100 + i * 100, start=T0 + 105 + i * 100,
                            end=T0 + 150 + i * 100) for i in range(2)]
    events = [ev("tab_switch", 110 + i * 100, 3, id=f"ts{i}") for i in range(2)]
    r = live(events, phase="screening", answer_windows=windows)
    assert r.level == "high" and r.alert == ""


def test_r1_high_in_phase_2_does_not_alert():
    r = live([face()], phase="screening")
    assert r.level == "high" and r.alert == ""


def test_faces_the_server_saw_alert_without_the_poster_note():
    faces = [face(details={"server_check": "seen"})]
    assert live(faces, phase="interview").alert == FACE_1


def test_faces_note_in_english():
    r = live([face()], language="en")
    assert r.alert == ("Episodes with more than one face in the frame: 1, 4 seconds in total."
                       " (may be a picture or poster behind the candidate; the server has not checked the video)")


def test_the_poster_note_is_not_added_once_the_server_checked_the_video():
    parts = [{"started_at": T0, "ended_at": T0 + NOW}]
    assert live([face()], server_checked=True, server_checking=False, recording_parts=parts).alert == FACE_1


def test_a_poster_the_server_marked_static_makes_no_alert():
    assert live([face(details={"server_check": "seen", "server_static": True})]).alert == ""
    assert live([face(details={"server_check": "not_seen"})]).alert == ""


def test_tab_and_faces_both_high_are_joined_in_time_order():
    r = live([face(300)] + tabs(1, start=50))  # tab switch first
    assert r.alert == TAB_1 + " " + FACE_1 + POSTER
    r = live([face(50)] + tabs(1, start=300))  # faces first
    assert r.alert == FACE_1 + POSTER + " " + TAB_1


def test_confirmed_suffix_reaches_the_alert():
    events = [ev("tab_switch", 100, 3, id="ts0", review_status="confirmed")]
    assert live(events).alert == TAB_1 + " (HR đã xác nhận)"


# ---- what the backend has mid-phase: open parts, open stations, open episodes, clock skew

def raw(phase="oa", **kw):
    """A request as JSON-ish dicts, the way the bridge receives it (open frames have no end)."""
    base = dict(phase=phase, language="vi", started_at=T0, ended_at=T0 + NOW, server_checking=True, server_checked=False,
                live=True, events=[marker()] + tabs(1), recording_parts=[{"started_at": T0, "ended_at": None}])
    base.update(kw)
    return RiskRequest(**base)


def test_open_station_runs_to_now_and_a_part_with_no_end_counts_as_empty():
    req = raw("interview", stations=[{"t0": T0, "t1": T0 + 200, "kind": "qa"}, {"t0": T0 + 200, "t1": None, "kind": "coding"}])
    assert req.stations[1].t1 == T0 + NOW
    assert req.recording_parts[0].ended_at == T0  # nothing proves any video: never hide a gap (accepted, not a 422)
    r = assess(req)
    assert r.alert == TAB_1  # R6 is medium-only: the alert is the same


def test_a_part_left_open_after_the_phase_does_not_hide_the_gap():
    # the browser died at minute 10 of 60 and the part was never closed: report the missing video, do not hide it
    req = RiskRequest(phase="oa", started_at=T0, ended_at=T0 + 3600, events=[marker()],
                      recording_parts=[{"started_at": T0, "ended_at": T0 + 600}, {"started_at": T0 + 600, "ended_at": None}])
    assert "R6" in [f.rule for f in assess(req).findings]


def test_an_open_tab_switch_adds_how_long_the_candidate_has_been_away():
    open_tab = RiskEvent(id="ts-open", kind="tab_switch", started_at=T0 + 400, ended_at=None)  # away since 400 s, now is 600 s
    r = assess(raw(events=[marker(), open_tab]))
    assert r.alert == "Chuyển tab 1 lần, tổng 200 giây ở ngoài bài. Đang ở tab khác (200 giây)."


def test_a_closed_and_an_open_tab_switch_count_together():
    open_tab = RiskEvent(id="ts-open", kind="tab_switch", started_at=T0 + 500, ended_at=None)
    r = assess(raw(events=[marker()] + tabs(1) + [open_tab]))  # 3 s closed + 100 s open
    assert r.alert == "Chuyển tab 2 lần, tổng 103 giây ở ngoài bài. Đang ở tab khác (100 giây)."


def test_an_open_face_episode_adds_how_long_it_has_been_going_on():
    open_face = RiskEvent(id="mf-open", kind="multiple_faces", started_at=T0 + 400, ended_at=None)
    r = assess(raw(events=[marker(), open_face]))
    assert r.alert == ("Có nhiều khuôn mặt trong khung hình 1 lần, tổng 200 giây." + POSTER
                       + " Đang có nhiều khuôn mặt (200 giây).")


def test_open_episodes_in_english():
    open_tab = RiskEvent(id="ts-open", kind="tab_switch", started_at=T0 + 400, ended_at=None)
    open_face = RiskEvent(id="mf-open", kind="multiple_faces", started_at=T0 + 500, ended_at=None)
    r = assess(raw(language="en", events=[marker(), open_tab, open_face], server_checked=True, server_checking=False,
                   recording_parts=[{"started_at": T0, "ended_at": T0 + NOW}]))
    assert r.alert == ("Tab switches: 1, 200 seconds away in total. In another tab right now (200 seconds)."
                       " Episodes with more than one face in the frame: 1, 100 seconds in total. More than one face right now (100 seconds).")


def test_a_closed_episode_adds_no_still_going_on_tail():
    assert "Đang" not in live(tabs(1)).alert and "Đang" not in live([face()]).alert


def test_an_event_a_little_after_now_from_clock_skew_still_counts():
    late = ev("tab_switch", NOW + 2, 0, id="late")
    assert live([late]).alert == "Chuyển tab 1 lần, tổng 0 giây ở ngoài bài."
    open_late = RiskEvent(id="late-open", kind="tab_switch", started_at=T0 + NOW + 2, ended_at=None)
    assert live([open_late]).alert == "Chuyển tab 1 lần, tổng 0 giây ở ngoài bài."  # no negative "still away" tail


def test_an_open_tab_switch_that_lost_its_end_is_not_going_on():
    # the page reloaded while in another tab: the first episode never got its end, a later one did
    events = [RiskEvent(id="lost", kind="tab_switch", started_at=T0 + 100, ended_at=None),
              ev("tab_switch", 300, 5, id="later")]
    r = live(events)
    assert r.alert == "Chuyển tab 2 lần, tổng 5 giây ở ngoài bài."  # the lost one counts 0 s and is not "đang ..."


def test_only_the_latest_open_episode_is_going_on():
    events = [RiskEvent(id="lost", kind="tab_switch", started_at=T0 + 100, ended_at=None),
              RiskEvent(id="now", kind="tab_switch", started_at=T0 + NOW - 30, ended_at=None)]
    assert live(events).alert == "Chuyển tab 2 lần, tổng 30 giây ở ngoài bài. Đang ở tab khác (30 giây)."


def test_an_open_tab_switch_from_before_a_page_reload_is_not_going_on():
    # a new browser run (start-of-run marker at 200 s) after the open episode: the reload lost its end
    events = [RiskEvent(id="lost", kind="tab_switch", started_at=T0 + 100, ended_at=None),
              ev("device_change", 200, id="run2", counted=False, details={"inventory": True})]
    assert live(events).alert == "Chuyển tab 1 lần, tổng 0 giây ở ngoài bài."


def test_a_dismissed_later_switch_does_not_revive_an_older_open_one():
    events = [RiskEvent(id="lost", kind="tab_switch", started_at=T0 + 100, ended_at=None),
              ev("tab_switch", 300, 5, id="later", review_status="dismissed")]
    assert live(events).alert == "Chuyển tab 1 lần, tổng 0 giây ở ngoài bài."


def test_a_server_dropped_later_face_does_not_revive_an_older_open_one():
    # confirmed, so it is high however short: the lost end counts 0 s (see the 3 s rule below)
    events = [RiskEvent(id="lost", kind="multiple_faces", started_at=T0 + 100, ended_at=None, review_status="confirmed"),
              ev("multiple_faces", 300, 5, id="poster", details={"server_static": True})]
    r = live(events)
    assert "Đang có nhiều khuôn mặt" not in r.alert
    assert r.alert.startswith("Có nhiều khuôn mặt trong khung hình 1 lần, tổng 0 giây.")


def test_a_face_episode_alerts_only_once_it_has_lasted_3_seconds():
    """(user 01/12) shorter episodes are medium: someone walking past, a browser flicker."""
    assert live([ev("multiple_faces", 60, 2.5, id="mf")]).alert == ""
    short_open = RiskEvent(id="mf", kind="multiple_faces", started_at=T0 + NOW - 2, ended_at=None)
    assert live([marker(), short_open]).alert == ""  # still going on, but only 2 s so far
    long_open = RiskEvent(id="mf", kind="multiple_faces", started_at=T0 + NOW - 3, ended_at=None)
    assert live([marker(), long_open]).alert == FACE_1.replace("4 giây", "3 giây") + POSTER + " Đang có nhiều khuôn mặt (3 giây)."


def test_a_face_episode_that_lost_its_end_is_short_and_does_not_alert():
    # its length is unknown (0 s, as in the total); if the person is still there, the next browser run opens a new one
    lost = RiskEvent(id="lost", kind="multiple_faces", started_at=T0 + 100, ended_at=None)
    r = live([lost, ev("device_change", 200, id="run2", counted=False, details={"inventory": True})])
    assert r.alert == "" and r.findings[0].level == "medium"


def test_confirmed_faces_get_no_poster_note_but_keep_the_live_part():
    events = [RiskEvent(id="mf", kind="multiple_faces", started_at=T0 + NOW - 20, ended_at=None, review_status="confirmed")]
    assert live(events).alert == ("Có nhiều khuôn mặt trong khung hình 1 lần, tổng 20 giây. (HR đã xác nhận)"
                                  " Đang có nhiều khuôn mặt (20 giây).")


def test_a_tab_switch_just_before_its_own_run_marker_is_still_going_on():
    # the device snapshot is posted after enumerateDevices() resolves: an episode can start a moment before it
    events = [ev("device_change", NOW - 58, id="run2", counted=False, details={"inventory": True}),
              RiskEvent(id="now", kind="tab_switch", started_at=T0 + NOW - 60, ended_at=None)]
    assert live(events).alert == "Chuyển tab 1 lần, tổng 60 giây ở ngoài bài. Đang ở tab khác (60 giây)."


def test_an_open_second_screen_alerts_with_how_long_it_has_been_going_on():
    """(user 01/12) a second screen is high and alerts live; the check starts it right at the start of the run, a few
    seconds before the start-of-run marker."""
    open_sm = RiskEvent(id="sm-open", kind="secondary_monitor", started_at=T0 + 100, ended_at=None,
                        details={"extended": True})
    run_marker = RiskEvent(id="usb", kind="detection_unsupported", started_at=T0 + 103, ended_at=T0 + 103, counted=False,
                           details={"detector": "usb"})
    r = live([open_sm, run_marker], browser=False)
    assert r.alert == "Có màn hình phụ 1 lần, tổng 500 giây. Đang có màn hình phụ (500 giây)."


def test_a_second_screen_open_before_the_page_reloaded_runs_to_the_reload():
    """A screen stays plugged in: an episode that lost its end runs to the next browser run, never 0 s. Unplugged during
    the reload (no new episode): no still-going-on tail."""
    lost = RiskEvent(id="sm-lost", kind="secondary_monitor", started_at=T0 + 100, ended_at=None)
    reload_marker = ev("device_change", 300, id="inv2", counted=False, details={"inventory": True})
    r = live([lost, reload_marker])
    assert r.alert == "Có màn hình phụ 1 lần, tổng 200 giây."


def test_a_second_screen_still_plugged_in_after_a_reload_is_one_period():
    lost = RiskEvent(id="sm-lost", kind="secondary_monitor", started_at=T0 + 100, ended_at=None)
    again = RiskEvent(id="sm-again", kind="secondary_monitor", started_at=T0 + 298, ended_at=None)  # checked before the marker
    reload_marker = ev("device_change", 300, id="inv2", counted=False, details={"inventory": True})
    r = live([lost, again, reload_marker])
    assert r.alert == "Có màn hình phụ 1 lần, tổng 500 giây. Đang có màn hình phụ (500 giây)."


def test_an_open_second_screen_with_tab_and_faces_alerts_all_three_in_time_order():
    open_sm = RiskEvent(id="sm-open", kind="secondary_monitor", started_at=T0 + 10, ended_at=None)
    r = live([open_sm] + tabs(1) + [face(200)], server_checked=True, server_checking=False)
    assert r.alert == ("Có màn hình phụ 1 lần, tổng 590 giây. Đang có màn hình phụ (590 giây). " + TAB_1 + " " + FACE_1)


def test_a_second_screen_never_alerts_in_phase_2():
    r = live([ev("secondary_monitor", 100, 30, id="sm")], phase="screening")
    assert r.level == "high" and r.alert == ""


def test_a_tab_switch_then_a_paste_alerts_both_in_time_order():
    r = live(tabs(1) + [ev("paste_large", 120, 0, id="p")])  # 17 s after the tab came back
    assert r.alert == TAB_1 + " Chuyển tab rồi dán nội dung lớn trong vòng 60 giây (1 lần)."


def test_a_paste_into_a_task_that_already_passed_alerts_but_the_editors_own_paste_does_not():
    kw = dict(focus=[FocusMark(task_id="code", at=T0)], task_results=[TaskResult(task_id="code", all_passed=True)])
    r = live([ev("paste_large", 300, 0, id="p")], **kw)
    assert r.alert == "Dán nội dung lớn vào bài code đã qua hết test (1 lần)."
    assert live([ev("paste_large", 300, 0, id="p", details={"internal": True})], **kw).alert == ""
