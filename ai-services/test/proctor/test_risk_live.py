"""The risk brain called DURING a phase (phases 1 and 3) to alert HR once: `RiskResult.alert`.

Live state as the backend has it mid-phase: the phase ends "now", the server has not checked the video yet
(`server_checking`), the last recording part is still growing. Only a "high" finding may alert; every medium-only rule
(pastes, shares, recording gaps, browser-only looking away) must stay quiet. Design: docs/orchestrator/thiet-ke-canh-bao-hr.md.
"""
from app.proctor.risk import assess
from app.proctor.risk_models import AnswerWindow, RiskEvent, RiskRequest
from test.proctor.risk_helpers import T0, ev, marker, run

NOW = 600.0  # 10 minutes into the phase


def live(events, phase="oa", **kw):
    base = dict(phase=phase, ended_at=T0 + NOW, server_checked=False, server_checking=True,
                recording_parts=[{"started_at": T0, "ended_at": T0 + NOW - 8}])  # the last 10 s chunk is not in yet
    base.update(kw)
    return run(events, **base)


def tabs(n, start=100.0, gap=30.0):
    return [ev("tab_switch", start + i * gap, 3, id=f"ts{i}") for i in range(n)]


def test_six_tab_switches_in_five_minutes_alert_with_one_line():
    r = live(tabs(6))
    assert r.level == "high" and r.alert == "Chuyển tab: 6 lần trong vòng 5 phút."


def test_five_tab_switches_do_not_alert():
    r = live(tabs(5))
    assert r.level == "medium" and r.alert == ""


def test_three_multiple_faces_episodes_alert_in_phase_3():
    faces = [ev("multiple_faces", 60 + i * 100, 2, id=f"mf{i}") for i in range(3)]
    r = live(faces, phase="interview")
    assert r.alert == ("Nhiều khuôn mặt xuất hiện 3 lần trong buổi."
                       " (có thể là ảnh/poster phía sau, server chưa kiểm video)")  # only the browser saw them (user 30/11)


def test_medium_only_rules_never_alert():
    events = tabs(1, start=200) + [ev("paste_large", 210, 0, id="p1")]  # R3 tab then paste
    events += [ev("gaze_away", 300 + i * 20, 8, id=f"g{i}", details={"reason": "head_turned"}) for i in range(12)]  # R2/R5
    r = live(events, recording_parts=[{"started_at": T0 + 200, "ended_at": T0 + NOW}])  # R6: first 200 s missing
    assert {f.level for f in r.findings} == {"medium"} and {"R2", "R3", "R5", "R6"} <= {f.rule for f in r.findings}
    assert r.alert == ""


def test_browser_only_looking_away_stays_quiet_however_often():
    away = [ev("gaze_away", 100 + i * 20, 5, id=f"g{i}", details={"reason": "no_face"}) for i in range(15)]
    assert live(away).alert == ""


def test_alert_is_the_high_finding_not_an_earlier_medium_one():
    events = [ev("multiple_faces", 20, 6, id="mf-long")] + tabs(6, start=200)  # R1 medium first, then R2 high
    r = live(events)
    assert r.alert == "Chuyển tab: 6 lần trong vòng 5 phút." and r.reasons[0] == r.alert


def test_hr_dismissed_events_do_not_alert():
    events = [ev("tab_switch", 100 + i * 30, 3, id=f"ts{i}", review_status="dismissed") for i in range(6)]
    assert live(events).alert == ""


def test_alert_in_english():
    assert live(tabs(6), language="en").alert == "Tab switches: 6 times within 5 minutes."


def test_after_the_phase_the_field_is_set_the_same_way():
    assert run(tabs(6)).alert == "Chuyển tab: 6 lần trong vòng 5 phút."
    assert run(tabs(2)).alert == ""


def test_phase_2_never_alerts_even_at_high():
    # R7: tab switches while answering two questions is "high" in screening, but phase 2 has no live alert
    windows = [AnswerWindow(question_id=f"q{i}", asked_at=T0 + 100 + i * 100, start=T0 + 105 + i * 100,
                            end=T0 + 150 + i * 100) for i in range(2)]
    events = [ev("tab_switch", 110 + i * 100, 3, id=f"ts{i}") for i in range(2)]
    r = live(events, phase="screening", answer_windows=windows)
    assert r.level == "high" and r.alert == ""


def test_faces_the_server_saw_alert_without_the_poster_note():
    faces = [ev("multiple_faces", 60 + i * 100, 2, id=f"mf{i}", details={"server_check": "seen"}) for i in range(3)]
    assert live(faces, phase="interview").alert == "Nhiều khuôn mặt xuất hiện 3 lần trong buổi."


def test_faces_note_in_english():
    faces = [ev("multiple_faces", 60 + i * 100, 2, id=f"mf{i}") for i in range(3)]
    assert live(faces, language="en").alert.endswith("(may be a picture or poster behind the candidate; "
                                                     "the server has not checked the video)")


def test_r1_high_in_phase_2_does_not_alert():
    faces = [ev("multiple_faces", 60 + i * 100, 2, id=f"mf{i}") for i in range(3)]
    r = live(faces, phase="screening")
    assert r.level == "high" and r.alert == ""


def test_two_high_findings_alert_with_the_earliest():
    faces = [ev("multiple_faces", 300 + i * 20, 2, id=f"mf{i}") for i in range(3)]  # high from t=300
    r = live(tabs(6, start=50, gap=20) + faces)  # tab burst high from t=50
    assert r.alert == "Chuyển tab: 6 lần trong vòng 5 phút."


def test_confirmed_suffix_reaches_the_alert():
    events = [ev("tab_switch", 100 + i * 30, 3, id=f"ts{i}", review_status="confirmed" if i == 0 else "unreviewed")
              for i in range(6)]
    assert live(events).alert == "Chuyển tab: 6 lần trong vòng 5 phút. (HR đã xác nhận)"


# ---- what the backend has mid-phase: open parts, open stations, open episodes, clock skew

def raw(phase="oa", **kw):
    """A request as JSON-ish dicts, the way the bridge receives it (open frames have no end)."""
    base = dict(phase=phase, language="vi", started_at=T0, ended_at=T0 + NOW, server_checking=True, server_checked=False,
                events=[marker()] + tabs(6), recording_parts=[{"started_at": T0, "ended_at": None}])
    base.update(kw)
    return RiskRequest(**base)


def test_open_station_runs_to_now_and_a_part_with_no_end_counts_as_empty():
    req = raw("interview", stations=[{"t0": T0, "t1": T0 + 200, "kind": "qa"}, {"t0": T0 + 200, "t1": None, "kind": "coding"}])
    assert req.stations[1].t1 == T0 + NOW
    assert req.recording_parts[0].ended_at == T0  # nothing proves any video: never hide a gap (accepted, not a 422)
    r = assess(req)
    assert r.alert == "Chuyển tab: 6 lần trong vòng 5 phút."  # R6 is medium-only: the alert is the same


def test_a_part_left_open_after_the_phase_does_not_hide_the_gap():
    # the browser died at minute 10 of 60 and the part was never closed: report the missing video, do not hide it
    req = RiskRequest(phase="oa", started_at=T0, ended_at=T0 + 3600, events=[marker()],
                      recording_parts=[{"started_at": T0, "ended_at": T0 + 600}, {"started_at": T0 + 600, "ended_at": None}])
    assert "R6" in [f.rule for f in assess(req).findings]


def test_the_poster_note_is_not_added_once_the_server_checked_the_video():
    faces = [ev("multiple_faces", 60 + i * 100, 2, id=f"mf{i}") for i in range(3)]
    assert run(faces).alert == "Nhiều khuôn mặt xuất hiện 3 lần trong buổi."  # run(): server_checked=True


def test_open_episodes_count_toward_the_alert():
    events = [RiskEvent(id=f"ts{i}", kind="tab_switch", started_at=T0 + 100 + i * 30, ended_at=None) for i in range(6)]
    assert assess(raw(events=[marker()] + events)).alert == "Chuyển tab: 6 lần trong vòng 5 phút."


def test_an_event_a_little_after_now_from_clock_skew_still_counts():
    events = tabs(5, start=400) + [ev("tab_switch", NOW + 2, 0, id="late")]
    assert live(events).alert == "Chuyển tab: 6 lần trong vòng 5 phút."
