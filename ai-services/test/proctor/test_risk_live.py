"""The risk brain called DURING a phase (phases 1 and 3) to alert HR once: `RiskResult.alert`.

Live state as the backend has it mid-phase: the phase ends "now", the server has not checked the video yet
(`server_checking`), the last recording part is still growing. Only a "high" finding may alert; every medium-only rule
(pastes, shares, recording gaps, browser-only looking away) must stay quiet. Design: docs/orchestrator/thiet-ke-canh-bao-hr.md.
"""
from test.proctor.risk_helpers import T0, ev, run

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
    assert r.alert == "Nhiều khuôn mặt xuất hiện 3 lần trong buổi."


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
