"""Integrity section of the v2 report (contract 8.2), built by code."""

import json

from app.contracts import ProctorCheckpoint
from app.skills.inspector_report import integrity_block, integrity_markdown


def _cp(kind, start_s, end_s, n=1, superseded_by=None, note=""):
    return ProctorCheckpoint(
        checkpoint_id=f"s1:{kind}:{start_s}",
        kind=kind,
        start_ts=1e9 + start_s,
        end_ts=1e9 + end_s,
        start_s=start_s,
        end_s=end_s,
        n_signals=n,
        note=note,
        session_id="s1",
        superseded_by=superseded_by,
    )


def test_block_skips_superseded_and_sorts():
    cps = [
        _cp("tab_switch", 900, 905),
        _cp("gaze_away", 100, 104),
        _cp("tab_switch", 50, 52, superseded_by="s1:tab_switch:900"),
    ]
    block = integrity_block(cps)
    assert [c["start_s"] for c in block["checkpoints"]] == [100, 900]


def test_block_counts_sum_n_signals():
    cps = [
        _cp("tab_switch", 10, 12, n=3),
        _cp("tab_switch", 200, 210, n=2),
        _cp("gaze_away", 300, 303, n=2),
    ]
    assert integrity_block(cps)["counts"] == {"tab_switch": 5, "gaze_away": 2}


def test_block_review_pending_until_all_decided():
    a, b = _cp("tab_switch", 10, 12), _cp("gaze_away", 30, 33)
    gone = _cp("tab_switch", 5, 6, superseded_by=a.checkpoint_id)
    cps = [a, b, gone]
    one = {a.checkpoint_id: "confirmed", "s1:unknown:1": "dismissed"}
    block = integrity_block(cps, one)
    assert block["review"] == "pending"
    assert "s1:unknown:1" not in json.dumps(block)
    # A decision on a superseded mark does not count.
    assert integrity_block(cps, {**one, gone.checkpoint_id: "dismissed"})[
        "review"
    ] == "pending"
    both = {a.checkpoint_id: "confirmed", b.checkpoint_id: "dismissed"}
    assert integrity_block(cps, both)["review"] == "done"


def test_block_no_checkpoints_is_done():
    only_gone = [_cp("tab_switch", 5, 6, superseded_by="s1:x")]
    for cps in ([], only_gone):
        block = integrity_block(cps)
        assert block["review"] == "done"
        assert block["counts"] == {}
        assert block["checkpoints"] == []


def test_block_shape_matches_8_2():
    a, b = _cp("tab_switch", 10, 12), _cp("gaze_away", 30, 33)
    block = integrity_block([a, b], {a.checkpoint_id: "confirmed"})
    assert set(block) == {
        "review", "reviewed_by", "reviewed_at", "counts", "checkpoints",
        "affects_score",
    }
    assert block["reviewed_by"] is None and block["reviewed_at"] is None
    assert block["affects_score"] is False
    assert set(block["checkpoints"][0]) == {
        "checkpoint_id", "kind", "start_s", "end_s", "note", "n_signals",
        "decision",
    }
    assert [c["decision"] for c in block["checkpoints"]] == ["confirmed", None]
    json.dumps(block)


def _two():
    a = _cp("tab_switch", 754.0, 768.0, n=3)
    b = _cp("gaze_away", 902.0, 906.0, n=2)
    return integrity_block([a, b], {a.checkpoint_id: "confirmed"})


def test_markdown_vi_table():
    md = integrity_markdown(_two(), "vi")
    assert "## Liêm chính buổi phỏng vấn" in md
    assert "không ảnh hưởng điểm năng lực" in md
    assert "Chờ HR xem lại (1/2 mốc đã quyết)" in md
    assert "| 1 | 12:34 | 14 s | Chuyển tab | 3 | Xác nhận |" in md
    assert "Chưa xem" in md


def test_markdown_en_labels():
    md = integrity_markdown(_two(), "en")
    assert "## Interview Integrity" in md
    assert "Tab switch" in md
    assert "Not reviewed" in md
    assert "Pending HR review" in md


def test_markdown_time_format():
    md = integrity_markdown(
        integrity_block([_cp("tab_switch", 59.6, 61), _cp("gaze_away", 3725, 3730)])
    )
    assert "| 0:59 |" in md
    assert "| 1:02:05 |" in md


def test_markdown_unknown_kind_escaped():
    md = integrity_markdown(integrity_block([_cp("weird|kind", 10, 12)]))
    row = next(x for x in md.splitlines() if x.startswith("| 1 |"))
    assert "weird\\|kind" in row
    assert row.replace("\\|", "").count("|") == 7


def test_markdown_empty():
    vi = integrity_markdown(integrity_block([]), "vi-VN")
    assert "Không ghi nhận dấu hiệu bất thường." in vi
    assert "| # |" not in vi
    en = integrity_markdown(integrity_block([]), None)
    assert "## Interview Integrity" in en


def test_block_ignores_invalid_decisions():
    a = _cp("tab_switch", 10, 12)
    for bad in ("Confirmed", "pending", ""):
        block = integrity_block([a], {a.checkpoint_id: bad})
        assert block["review"] == "pending"
        assert block["checkpoints"][0]["decision"] is None


def test_block_same_id_keeps_last_copy_and_ties_sort_by_id():
    old, grown = _cp("tab_switch", 10, 12, n=2), _cp("tab_switch", 10, 20, n=5)
    block = integrity_block([old, grown])
    assert block["counts"] == {"tab_switch": 5}
    assert [c["end_s"] for c in block["checkpoints"]] == [20]
    q1, q2 = _cp("gaze_away", 5, 6), _cp("code_paste", 5, 6)
    ids = [c["checkpoint_id"] for c in integrity_block([q1, q2])["checkpoints"]]
    assert ids == sorted(ids)


def test_markdown_done_status_and_totals():
    a, b = _cp("tab_switch", 10, 12, n=1), _cp("gaze_away", 30, 33, n=2)
    both = {a.checkpoint_id: "confirmed", b.checkpoint_id: "dismissed"}
    vi = integrity_markdown(integrity_block([a, b], both), "vi")
    assert vi.startswith("## Liêm chính buổi phỏng vấn\n")
    assert "**Trạng thái:** Đã xem lại xong" in vi
    assert (
        "**Tổng:** 2 mốc · Chuyển tab: 1 tín hiệu · "
        "Nhìn ra ngoài màn hình: 2 tín hiệu" in vi
    )
    en = integrity_markdown(integrity_block([a], {a.checkpoint_id: "confirmed"}), "en")
    assert "**Status:** Review complete" in en
    assert "**Total:** 1 checkpoint · Tab switch: 1 signal" in en


def test_markdown_kind_newline_stays_on_one_row():
    md = integrity_markdown(integrity_block([_cp("a\nb", 10, 12)]))
    assert "| a b |" in md
    assert not any(line == "b |" or line.startswith("b ") for line in md.splitlines())


def test_markdown_omits_note():
    block = integrity_block([_cp("tab_switch", 10, 12, note="bí mật")])
    assert "bí mật" not in integrity_markdown(block, "vi")
