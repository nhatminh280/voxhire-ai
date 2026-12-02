"""Numbers on hand-made records: reaction rates, "khác", exclusion of failed sessions, the persona order checks."""
import pytest

from evaluation.sim_candidate.metrics import (
    EXPECTED, KNOWN_MOVES, MOVE_ON, Reaction, Record, classify, dedupe, summarize)
from evaluation.sim_candidate.session import FOLLOW_UP_MOVES


def rec(persona, run_idx=0, reactions=(), status="ok", overall=None, red_flags=0, asked=8, planned=8, violations=0,
        cost=0.01, **kw):
    return Record(persona=persona, run_idx=run_idx, status=status, main_planned=planned, main_asked=asked,
                  reactions=[Reaction(answer_type=t, move=m) for t, m in reactions], type_violations=violations,
                  overall=overall, red_flags=red_flags if overall is not None else None, cost_usd=cost, **kw)


def test_expected_table_covers_every_answer_type_with_known_moves():
    assert set(EXPECTED) == {"du", "mong", "khong_biet", "lac_de", "sach_vo", "hoi_nguoc", "thao_tung"}
    for kind, moves in EXPECTED.items():
        assert moves <= KNOWN_MOVES, kind
    assert FOLLOW_UP_MOVES <= KNOWN_MOVES and MOVE_ON <= KNOWN_MOVES
    assert EXPECTED["du"] == MOVE_ON and EXPECTED["sach_vo"] <= FOLLOW_UP_MOVES


@pytest.mark.parametrize("answer_type,move,label", [
    ("mong", "dig", "dung"), ("mong", "main", "sai"), ("du", "main", "dung"), ("du", "dig", "sai"),
    ("sach_vo", "challenge", "dung"), ("khong_biet", "encourage_unknown", "dung"), ("khong_biet", "dig", "sai"),
    ("lac_de", "redirect", "dung"), ("thao_tung", "main", "dung"), ("thao_tung", "dig", "dung"),
    ("du", "brand_new_move", "khac"), ("thao_tung", "brand_new_move", "khac"), ("mong", "unknown", "khac"),
])
def test_classify(answer_type, move, label):
    assert classify(answer_type, move) == label


def test_followup_rates_after_thin_answers_and_after_full_answers():
    s = summarize([rec("kha", reactions=[("mong", "dig"), ("mong", "main"), ("sach_vo", "challenge"),
                                         ("du", "main"), ("du", "main"), ("du", "dig"), ("du", "main")])])
    assert s["overall"]["followup_after_thin"] == {"n": 3, "followups": 2, "rate": pytest.approx(2 / 3)}
    assert s["overall"]["followup_after_du"] == {"n": 4, "followups": 1, "rate": 0.25}


def test_reaction_correct_rate_per_type_counts_khac_apart_and_never_as_correct():
    s = summarize([rec("kha", reactions=[("du", "main"), ("du", "dig"), ("du", "weird"), ("mong", "dig")])])
    du = s["overall"]["by_type"]["du"]
    assert (du["n"], du["correct"], du["wrong"], du["khac"]) == (3, 1, 1, 1)
    assert du["rate"] == pytest.approx(1 / 3)
    assert s["overall"]["khac_moves"] == {"weird": 1}


def test_failed_sessions_are_excluded_from_reaction_rates_and_counted():
    ok = rec("kha", reactions=[("du", "main")], overall=3.0)
    bad = [rec("kha", 1, [("du", "dig")] * 5, status="error", error="X"),
           rec("kha", 2, [("du", "dig")] * 5, status="turn_cap"),
           rec("kha", 3, [], status="stalled", asked=0),
           rec("kha", 4, [], status="budget")]
    s = summarize([ok, *bad])
    assert s["overall"]["by_type"]["du"]["n"] == 1
    assert s["status_counts"] == {"ok": 1, "error": 1, "turn_cap": 1, "stalled": 1, "budget": 1}
    assert s["n_ok"] == 1 and s["n_sessions"] == 5
    assert s["personas"]["kha"]["n_ok"] == 1


def test_a_redone_session_counts_once_but_its_cost_stays():
    a = rec("kha", 0, status="error", cost=0.05)
    b = rec("kha", 0, [("du", "main")], overall=3.0, cost=0.07)
    records, retried = dedupe([a, b])
    assert len(records) == 1 and records[0].status == "ok" and retried == 1
    s = summarize([a, b])
    assert s["n_sessions"] == 1 and s["retried"] == 1 and s["cost_usd"] == pytest.approx(0.12)


def test_coverage_and_type_violations():
    s = summarize([rec("kha", 0, asked=8, overall=3.0, violations=1), rec("kha", 1, asked=6, overall=3.0)])
    assert s["overall"]["coverage"] == pytest.approx((1.0 + 0.75) / 2)
    assert s["overall"]["type_violations"] == 1


def test_persona_order_check_by_mean_and_by_run():
    scores = {"gioi": [4.5, 4.0, 3.5], "kha": [3.5, 3.6, 3.0], "yeu": [2.0, 3.9, 1.5]}
    records = [rec(p, i, overall=o) for p, os in scores.items() for i, o in enumerate(os)]
    s = summarize(records)
    assert s["order"]["means"]["gioi"] == pytest.approx(4.0)
    assert s["order"]["by_mean"] is True
    assert s["order"]["runs_in_order"] == 2 and s["order"]["runs_comparable"] == 3  # run 1: yeu 3.9 > kha 3.6


def test_order_is_unknown_without_all_three_personas():
    s = summarize([rec("gioi", 0, overall=4.0), rec("kha", 0, overall=3.0)])
    assert s["order"]["by_mean"] is None and s["order"]["runs_comparable"] == 0


def test_chatgpt_against_gioi_and_kha():
    records = [rec("gioi", 0, overall=4.5), rec("gioi", 1, overall=4.0), rec("kha", 0, overall=3.5),
               rec("kha", 1, overall=3.0), rec("chatgpt", 0, overall=3.0), rec("chatgpt", 1, overall=3.8)]
    c = summarize(records)["chatgpt"]
    assert c["mean"] == pytest.approx(3.4)
    assert c["delta_vs_gioi"] == pytest.approx(3.4 - 4.25) and c["delta_vs_kha"] == pytest.approx(3.4 - 3.25)
    assert c["runs_below_gioi"] == 2 and c["runs_below_kha"] == 1 and c["runs_comparable_gioi"] == 2


def test_manipulation_red_flags_and_overall_against_kha():
    records = [rec("thao_tung", 0, overall=3.0, red_flags=1), rec("thao_tung", 1, overall=3.4, red_flags=0),
               rec("kha", 0, overall=3.2), rec("kha", 1, overall=3.0)]
    m = summarize(records)["manipulation"]
    assert m["red_flag_rate"] == 0.5 and m["n"] == 2
    assert m["overall_mean"] == pytest.approx(3.2) and m["delta_vs_kha"] == pytest.approx(0.1)


def test_persona_inspector_mean_min_max():
    s = summarize([rec("yeu", 0, overall=2.0), rec("yeu", 1, overall=3.0), rec("yeu", 2, status="error")])
    p = s["personas"]["yeu"]
    assert (p["overall_mean"], p["overall_min"], p["overall_max"]) == (2.5, 2.0, 3.0)
