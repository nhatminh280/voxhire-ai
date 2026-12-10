"""Scoring of real-session marks: counting like the report, honest false marks, recall on labelled actions."""
import json

import pytest

from evaluation.proctor_live.measure import (
    Label, Mark, effective_counted, evaluate, parse_time, read_labels, score_cheat, score_honest, to_marks,
)

T0 = 1_800_000_000.0


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(T0 + t, tz=timezone.utc).isoformat()


def ev(kind, s, e, counted=True, **details):
    return {"kind": kind, "started_at": iso(s), "ended_at": iso(e), "counted": counted, "details": details}


def test_counting_follows_the_report():
    assert effective_counted(ev("gaze_away", 0, 5))
    assert not effective_counted(ev("gaze_away", 0, 5, counted=False))
    assert not effective_counted(ev("gaze_away", 0, 5, stale=True))
    assert not effective_counted(ev("gaze_away", 0, 5, server_check="not_seen"))
    assert not effective_counted(ev("multiple_faces", 0, 5, server_static=True))
    assert effective_counted(ev("gaze_away", 0, 5, source="server", server_check="not_seen"))
    assert not effective_counted(ev("gaze_away", 0, 5, source="server", duplicate_of="x"))


def test_marks_are_relative_to_the_start_and_keep_the_source():
    marks = to_marks([ev("tab_switch", 10, 12), ev("phone_detected", 30, 33, source="server"),
                      ev("gaze_away", 5000, 5005)], T0, T0 + 600)
    assert [(m.kind, m.start, m.source) for m in marks] == [("tab_switch", 10.0, "browser"), ("phone_detected", 30.0, "server")]


def test_time_parsing_and_labels(tmp_path):
    assert parse_time("1:05") == 65 and parse_time("12.5") == 12.5
    p = tmp_path / "l.csv"
    p.write_text("start,end,action,note\n# comment\n1:00,1:10,quay_mat,\n2:00,2:05,dien_thoai,phone\n", encoding="utf-8")
    assert read_labels(p) == [Label(60, 70, "quay_mat"), Label(120, 125, "dien_thoai")]
    p.write_text("0:10,0:20,nhay_mua\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_labels(p)


def test_honest_session_counts_every_counted_mark_as_false():
    marks = [Mark("gaze_away", 10, 15, True, "browser", "head_turned"), Mark("gaze_away", 30, 35, False, "browser", "eyes")]
    r = score_honest(marks, 20.0)
    assert r["counted"] == 1 and r["false_per_10min"] == 0.5 and r["listed"] == {"gaze_away": 1}


def test_cheat_recall_needs_the_expected_kind_within_tolerance():
    labels = [Label(60, 70, "quay_mat"), Label(120, 125, "dien_thoai"), Label(200, 202, "chuyen_tab")]
    marks = [Mark("gaze_away", 72, 80, True, "browser", "head_turned"),   # 2 s after the label: caught
             Mark("gaze_away", 121, 124, True, "browser", "head_turned"),  # near the phone but the wrong kind
             Mark("tab_switch", 400, 401, True, "browser", "")]           # far from every label: false
    r = score_cheat(marks, labels, 10.0)
    assert r["per_action"] == {"chuyen_tab": {"hits": 0, "total": 1}, "dien_thoai": {"hits": 0, "total": 1},
                               "quay_mat": {"hits": 1, "total": 1}}
    assert r["recall_expected_kind"] == round(1 / 3, 3) and r["recall_any_mark"] == round(2 / 3, 3)
    assert r["precision"] == round(2 / 3, 3) and r["false_by_kind"] == {"tab_switch": 1}


def test_evaluate_offline(tmp_path):
    (tmp_path / "c.csv").write_text("0:30,0:40,nguoi_thu_hai\n", encoding="utf-8")
    entries = [{"sid": "s1", "case": "c", "kind": "honest", "who": "A", "device": "d"},
               {"sid": "s2", "case": "c", "kind": "cheat", "labels": "c.csv", "who": "B", "device": "d"}]
    data = {"s1": {"start": T0, "end": T0 + 600, "events": [ev("gaze_away", 100, 105)]},
            "s2": {"start": T0, "end": T0 + 600, "events": [ev("multiple_faces", 31, 36)]}}
    res = evaluate(entries, data, tmp_path)
    assert res["summary"]["honest"]["false_per_10min"] == 1.0
    assert res["summary"]["cheat"]["recall_by_action"] == {"nguoi_thu_hai": "1/1"}
    json.dumps(res)
