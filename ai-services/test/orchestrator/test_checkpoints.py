"""The checkpoint book groups high signals into HR checkpoints (silent proctoring)."""

from app.proctor.checkpoints import CheckpointBook, note_for
from app.proctor.episodes import EPISODE_GAP_S

T0 = 1000.0


def _book():
    return CheckpointBook("iv", T0)


def test_high_signals_group_per_kind():
    b = _book()
    for t in (0, 3, 6):
        b.add("gaze_away", "high", T0 + t, T0 + t)
    b.add("tab_switch", "high", T0 + 4, T0 + 4)
    cps = b.all()
    assert b.count() == 2
    gaze = next(c for c in cps if c.kind == "gaze_away")
    assert (gaze.n_signals, gaze.end_s) == (3, 6.0)
    assert gaze.checkpoint_id == f"iv:gaze_away:{T0:.3f}"
    tab = next(c for c in cps if c.kind == "tab_switch")
    assert tab.checkpoint_id == f"iv:tab_switch:{T0 + 4:.3f}"


def test_gap_opens_a_new_checkpoint():
    b = _book()
    first = b.add("gaze_away", "high", T0, T0)
    second = b.add("gaze_away", "high", T0 + EPISODE_GAP_S + 1, T0 + 11)
    assert first.n_signals == 1 and second.n_signals == 1
    assert b.count() == 2


def test_info_signals_are_ignored():
    b = _book()
    assert b.add("tab_switch", "info", T0, T0) is None
    assert b.add("tab_switch", "banana", T0, T0) is None
    assert b.count() == 0 and b.take_dirty() == []


def test_missing_ts_uses_now():
    b = _book()
    cp = b.add("tab_switch", "high", None, T0 + 5)
    assert cp.start_s == 5.0 and cp.start_ts == T0 + 5


def test_out_of_order_signal_still_merges():
    b = _book()
    b.add("gaze_away", "high", T0 + 5, T0 + 6)
    cp = b.add("gaze_away", "high", T0 + 3, T0 + 6)
    assert b.count() == 1
    assert (cp.start_s, cp.end_s, cp.n_signals) == (3.0, 5.0, 2)


def test_start_s_is_relative_and_never_negative():
    b = CheckpointBook("iv", 100.0)
    cp = b.add("tab_switch", "high", 99.0, 100.0)
    assert cp.start_s == 0.0 and cp.end_s == 0.0


def test_take_dirty_and_put_back():
    b = _book()
    b.add("gaze_away", "high", T0, T0)
    b.add("tab_switch", "high", T0 + 1, T0 + 1)
    first = b.take_dirty()
    assert len(first) == 2
    assert b.take_dirty() == []
    b.add("gaze_away", "high", T0 + 2, T0 + 2)
    again = b.take_dirty()
    assert len(again) == 1 and again[0].n_signals == 2
    b.put_back(again)
    assert len(b.take_dirty()) == 1


def test_note_never_contains_detail_text():
    # no detail input exists: notes are fixed templates over kind, count and time
    assert note_for("tab_switch", 1, 0) == "Chuyển tab (1 tín hiệu)"
    assert note_for("gaze_away", 3, 14.2) == "Nhìn ra ngoài màn hình (3 tín hiệu trong khoảng 14 giây)"
    assert note_for("phone_detected", 2, 5) == "Phát hiện điện thoại (2 tín hiệu trong khoảng 5 giây)"
    assert note_for("brand_new", 1, 0) == "Tín hiệu giám sát: brand_new (1 tín hiệu)"
    b = _book()
    for t in (0, 3, 6, 14):
        cp = b.add("gaze_away", "high", T0 + t, T0 + t)
    assert cp.note == "Nhìn ra ngoài màn hình (4 tín hiệu trong khoảng 14 giây)"


def test_put_back_of_an_older_snapshot_sends_the_latest_state():
    b = _book()
    b.add("gaze_away", "high", T0 + 1, T0 + 1)
    sent = b.take_dirty()  # push in flight with n_signals 1
    b.add("gaze_away", "high", T0 + 2, T0 + 2)  # the checkpoint grows meanwhile
    b.put_back(sent)  # the push failed
    again = b.take_dirty()
    assert len(again) == 1 and again[0].n_signals == 2


def test_nan_ts_uses_now():
    b = _book()
    cp = b.add("tab_switch", "high", float("nan"), T0 + 7)
    assert cp is not None and cp.start_s == 7.0


def test_an_id_merged_away_by_a_reorder_is_not_pushed():
    b = _book()
    b.add("gaze_away", "high", T0 + 5, T0 + 5)
    b.add("gaze_away", "high", T0 + 3, T0 + 6)  # arrives late, earlier ts: the start moves to 3
    ids = [c.checkpoint_id for c in b.take_dirty()]
    assert ids == [f"iv:gaze_away:{T0 + 3:.3f}"]


def test_absurd_ts_uses_now():
    b = _book()
    cp = b.add("tab_switch", "high", 1e300, T0 + 4)
    assert cp is not None and cp.start_s == 4.0 and len(cp.checkpoint_id) < 80
