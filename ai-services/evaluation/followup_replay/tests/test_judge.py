import json
import re

from evaluation.followup_replay import judge as J
from evaluation.followup_replay import points as P
from evaluation.followup_replay.tests.helpers import MAIN, make_context


def _point(n, iid="s1", human=True):
    ctx = make_context(k=2, turns=[("agent", MAIN), ("cand", f"Câu trả lời số {n} của ứng viên giả."),
                                   ("fu1", f"Hỏi tiếp số {n} có <b>thẻ</b>?"), ("cand", f"Trả lời tiếp số {n}.")])
    return P.Point(id=f"p{n}", interview_id=iid, ts=float(n), human=human, user_message=ctx, logged_move="dig",
                   logged_question="x", main_number=2, earlier=[], parsed=P.parse_context(ctx))


PICKS = {f"p{n}": {"v7": f"Câu bên A số {n}?", "v8": f"Câu bên B số {n}?"} for n in range(1, 7)}


def test_spread_round_robins_sessions_human_first():
    pts = [_point(1, "a"), _point(2, "a"), _point(3, "a"), _point(4, "b"), _point(5, "c", human=False),
           _point(6, "c", human=False)]
    order = [p.id for p in J.spread(pts)]
    assert order == ["p1", "p4", "p2", "p3", "p5", "p6"]
    assert [p.id for p in J.spread(pts, limit=3)] == ["p1", "p4", "p2"]


def test_spread_is_round_robin_before_non_human():
    pts = [_point(1, "a"), _point(2, "b", human=False), _point(3, "a")]
    assert [p.id for p in J.spread(pts)] == ["p1", "p3", "p2"]


def test_assign_shuffles_with_a_seed_and_returns_the_key():
    pts = [_point(n) for n in range(1, 7)]
    items, key = J.assign(pts, PICKS, seed=3)
    assert len(items) == 6 and set(key) == {i["id"] for i in items}
    for it in items:
        assert sorted(key[it["id"]].values()) == ["v7", "v8"]
        want = {slot: PICKS[it["id"]][v] for slot, v in key[it["id"]].items()}
        assert (it["first"], it["second"]) == (want["1"], want["2"])
    assert {key[i["id"]]["1"] for i in items} == {"v7", "v8"}  # both orders occur
    items2, key2 = J.assign(pts, PICKS, seed=3)
    assert key2 == key and items2 == items
    assert J.assign(pts, PICKS, seed=4)[1] != key


def test_assign_skips_points_without_both_versions():
    pts = [_point(1), _point(2)]
    items, key = J.assign(pts, {"p1": {"v7": "a?", "v8": "b?"}, "p2": {"v7": "c?"}}, seed=1)
    assert [i["id"] for i in items] == ["p1"]


def test_item_ids_are_opaque_and_shows_the_context_not_the_versions():
    items, _ = J.assign([_point(1)], PICKS, seed=1)
    it = items[0]
    assert it["main"] == MAIN and it["answer"] == "Trả lời tiếp số 1."
    assert it["said"] == ["Hỏi tiếp số 1 có <b>thẻ</b>?"]  # follow-ups already said under the main question


def test_html_hides_versions_and_the_key_and_escapes():
    items, key = J.assign([_point(n) for n in range(1, 4)], PICKS, seed=2)
    html = J.build_html(items, title="Chấm mù")
    low = html.lower()
    assert "v7" not in low and "v8" not in low
    assert "<b>thẻ</b>" not in html and "&lt;b&gt;th" in html
    assert json.dumps(key) not in html
    for it in items:
        assert it["first"] in html and it["second"] in html and it["main"] in html
    # one card per point, with the three radio groups and a note box
    assert len(re.findall(r'class="card"', html)) == 3
    for group in ("natural", "grounded", "leak"):
        assert html.count(f'name="{group}-') >= 9
    assert html.count("<textarea") == 3
    assert "localStorage" in html and "Xuất kết quả" in html and "download" in html
    assert "prefers-color-scheme" in html and "viewport" in html
    assert "http://" not in html.replace("http://www.w3.org", "") and "https://" not in html  # self-contained


def test_html_labels_are_in_vietnamese_with_the_requested_choices():
    items, _ = J.assign([_point(1)], PICKS, seed=2)
    html = J.build_html(items, title="Chấm mù")
    for text in ("tự nhiên hơn", "bám câu trả lời", "lộ ý / gợi ý đáp án", "ngang nhau", "cả hai"):
        assert text in html


def test_assign_balances_which_version_is_line_one():
    pts = [_point(n) for n in range(1, 7)]
    picks = {f"p{n}": {"v7": f"Câu bên A số {n}?", "v8": f"Câu bên B số {n}?"} for n in range(1, 7)}
    for seed in (1, 2, 3, 4):
        _, key = J.assign(pts, picks, seed=seed)
        assert sum(k["1"] == "v7" for k in key.values()) == 3
    _, key = J.assign(pts[:5], {k: picks[k] for k in ("p1", "p2", "p3", "p4", "p5")}, seed=1)
    assert sum(k["1"] == "v7" for k in key.values()) in (2, 3)


def test_long_answer_keeps_its_end():
    long_ctx = make_context(k=2, turns=[("agent", MAIN), ("cand", "ĐẦU " + "x " * 600 + "CUỐI cùng")])
    pt = P.Point(id="pl", interview_id="s", ts=1.0, human=True, user_message=long_ctx, logged_move="dig",
                 logged_question="x", main_number=2, earlier=[], parsed=P.parse_context(long_ctx))
    items, _ = J.assign([pt], {"pl": {"v7": "A?", "v8": "B?"}}, seed=1)
    html = J.build_html(items, title="t")
    assert "CUỐI cùng" in html and "ĐẦU" not in html and "…" in html


def test_store_key_changes_when_the_lines_change():
    a, _ = J.assign([_point(1)], PICKS, seed=2)
    other = {"p1": {"v7": "Câu khác hẳn 1?", "v8": "Câu khác hẳn 2?"}}
    b, _ = J.assign([_point(1)], other, seed=2)
    key = lambda items: re.search(r"var ID='([0-9a-f]+)'", J.build_html(items, "t")).group(1)
    assert key(a) != key(b)
    assert key(a) == key(J.assign([_point(1)], PICKS, seed=2)[0])


def test_pairs_follow_the_page_lines_and_hold_no_version():
    pts = [_point(n) for n in range(1, 5)]
    long_ctx = make_context(k=2, turns=[("agent", MAIN), ("cand", "ĐẦU " + "x " * 600 + "CUỐI cùng")])
    pts.append(P.Point(id="p5", interview_id="s", ts=9.0, human=True, user_message=long_ctx, logged_move="dig",
                       logged_question="x", main_number=2, earlier=[], parsed=P.parse_context(long_ctx)))
    items, key = J.assign(pts, PICKS, seed=5)
    pairs = J.pairs(items)
    assert [p["point_id"] for p in pairs] == [i["id"] for i in items]
    for p, it in zip(pairs, items):
        assert set(p) == {"point_id", "main_question", "last_answer", "earlier_follow_ups", "A", "B"}
        assert (p["A"], p["B"]) == (it["first"], it["second"])   # A is line 1 of the page, B line 2
        assert p["main_question"] == MAIN
        assert PICKS[p["point_id"]][key[p["point_id"]]["1"]] == p["A"]
    last = pairs[-1]["last_answer"]
    assert last.startswith("…") and last.endswith("CUỐI cùng") and "ĐẦU" not in last and len(last) <= J.ANSWER_CHARS + 1
    assert "v7" not in json.dumps(pairs) and "v8" not in json.dumps(pairs)


def test_assign_uses_the_given_version_names():
    pts = [_point(n) for n in range(1, 5)]
    picks = {f"p{n}": {"v7": f"A{n}?", "v9": f"B{n}?"} for n in range(1, 5)}
    items, key = J.assign(pts, picks, seed=2, versions=("v7", "v9"))
    assert len(items) == 4 and all(sorted(k.values()) == ["v7", "v9"] for k in key.values())
    assert sum(k["1"] == "v7" for k in key.values()) == 2
    assert J.assign(pts, picks, seed=2)[0] == []  # default pair v7/v8: no point has both
