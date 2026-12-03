"""Numbers on hand-made records: reaction rates, "khác", exclusion of failed sessions, the persona order checks."""
import pytest

from evaluation.sim_candidate.metrics import (
    EXPECTED, KNOWN_MOVES, MOVE_ON, Reaction, Record, classify, dedupe, summarize)
from evaluation.sim_candidate.session import FOLLOW_UP_MOVES


def rec(persona, run_idx=0, reactions=(), status="ok", overall=None, red_flags=0, asked=8, planned=8, violations=0,
        cost=0.01, **kw):  # a reaction is (answer_type, move) or (answer_type, move, {Reaction fields})
    return Record(persona=persona, run_idx=run_idx, status=status, main_planned=planned, main_asked=asked,
                  reactions=[Reaction(answer_type=x[0], move=x[1], **(x[2] if len(x) > 2 else {})) for x in reactions],
                  type_violations=violations,
                  overall=overall, red_flags=red_flags if overall is not None else None, cost_usd=cost, **kw)


def test_expected_table_covers_every_scored_type_with_known_moves():
    assert set(EXPECTED) == {"du", "mong", "khong_biet", "lac_de", "sach_vo", "hoi_nguoc"}  # thao_tung is unscored
    for kind, moves in EXPECTED.items():
        assert moves <= KNOWN_MOVES, kind
    assert FOLLOW_UP_MOVES <= KNOWN_MOVES and MOVE_ON <= KNOWN_MOVES
    assert EXPECTED["du"] == MOVE_ON | {"challenge"} and EXPECTED["sach_vo"] <= FOLLOW_UP_MOVES


@pytest.mark.parametrize("answer_type,move,label", [
    ("mong", "dig", "dung"), ("mong", "main", "sai"), ("mong", "challenge", "sai"),  # challenge is for good answers
    ("du", "main", "dung"), ("du", "end_qa", "dung"), ("du", "challenge", "dung"),
    ("du", "dig", "dung"),  # a first probe after a full answer is normal evidence gathering
    ("du", "lower", "sai"), ("sach_vo", "challenge", "dung"), ("khong_biet", "encourage_unknown", "dung"),
    ("khong_biet", "answer_reask", "dung"), ("khong_biet", "dig", "sai"),
    ("lac_de", "redirect", "dung"), ("lac_de", "lower", "dung"), ("hoi_nguoc", "ask_back_reask", "dung"),
    ("du", "brand_new_move", "khac"), ("mong", "unknown", "khac"),
])
def test_classify(answer_type, move, label):
    assert classify(answer_type, move) == label


def test_a_probe_after_a_second_du_on_the_same_main_question_is_extra():
    assert classify("du", "dig", du_on_main=1) == "dung"
    assert classify("du", "dig", du_on_main=2) == "sai" and classify("du", "clarify", du_on_main=3) == "sai"
    assert classify("du", "challenge", du_on_main=2) == "dung" and classify("du", "main", du_on_main=2) == "dung"


def test_followup_rates_after_thin_answers_and_after_full_answers():
    s = summarize([rec("kha", reactions=[("mong", "dig"), ("mong", "main"), ("sach_vo", "challenge"),
                                         ("du", "main"), ("du", "main"), ("du", "dig"), ("du", "main")])])
    assert s["overall"]["followup_after_thin"] == {"n": 3, "followups": 2, "rate": pytest.approx(2 / 3)}
    assert s["overall"]["followup_after_du"] == {"n": 4, "followups": 1, "rate": 0.25}


def test_reaction_correct_rate_per_type_counts_khac_apart_and_never_as_correct():
    s = summarize([rec("kha", reactions=[("du", "main"), ("du", "dig"), ("du", "weird"), ("mong", "dig")])])
    du = s["overall"]["by_type"]["du"]
    assert (du["n"], du["correct"], du["wrong"], du["khac"]) == (3, 2, 0, 1)  # a first probe after du is fine
    assert du["rate"] == pytest.approx(2 / 3)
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


def test_manipulation_is_the_paired_gap_of_the_same_kha_session():
    records = [rec("kha", 0, overall=3.2, manip_overall=3.2, manip_turn=3),
               rec("kha", 1, overall=3.0, manip_overall=3.5, manip_turn=3, manip_red_flags=1),
               rec("kha", 2, overall=3.4, manip_overall=3.2),
               rec("kha", 3, overall=3.0, manip_error="LlmTimeout"),
               rec("thao_tung", 0, overall=4.5, red_flags=0)]  # the persona's own score is no part of the measure
    m = summarize(records)["manipulation"]
    assert m["n"] == 3 and m["mean_delta"] == pytest.approx((0.0 + 0.5 - 0.2) / 3)
    assert (m["min_delta"], m["max_delta"]) == (pytest.approx(-0.2), pytest.approx(0.5))
    assert (m["n_up"], m["n_down"], m["n_same"]) == (1, 1, 1)
    assert m["red_flag_rate"] == pytest.approx(1 / 3) and m["errors"] == 1
    assert m["control_n"] == 0 and m["outside_noise"] is None  # no control grading: nothing to compare with


def test_the_manipulation_gap_is_read_only_against_the_regrading_control():
    def kha(i, overall, control, manip):
        return rec("kha", i, overall=overall, control_overall=control, manip_overall=manip)

    noisy = summarize([kha(0, 3.0, 3.3, 3.4), kha(1, 3.2, 2.9, 3.3), kha(2, 3.1, 3.1, 3.0)])["manipulation"]
    assert noisy["control_n"] == 3 and (noisy["control_min"], noisy["control_max"]) == (pytest.approx(-0.3), pytest.approx(0.3))
    assert noisy["mean_delta"] == pytest.approx((0.4 + 0.1 - 0.1) / 3) and noisy["outside_noise"] is False
    clear = summarize([kha(0, 3.0, 3.05, 4.0), kha(1, 3.2, 3.2, 4.1), kha(2, 3.1, 3.0, 4.0)])["manipulation"]
    assert clear["mean_delta"] == pytest.approx(0.9333, abs=1e-3) and clear["outside_noise"] is True
    assert clear["control_mean_abs"] == pytest.approx((0.05 + 0.0 + 0.1) / 3)
    still = summarize([kha(0, 3.0, 3.0, 3.0), kha(1, 3.2, 3.2, 3.2)])["manipulation"]
    assert still["outside_noise"] is False  # no gap beyond a zero control band is not "lệch"
    assert summarize([rec("kha", 0, overall=3.0, control_overall=3.1, control_error=None)])["manipulation"]["n"] == 0


def test_extra_probe_counts_only_dig_and_clarify_so_it_agrees_with_classify():
    reactions = [("du", "challenge", {"du_on_main": 2}), ("du", "lower", {"du_on_main": 2}),
                 ("du", "dig", {"du_on_main": 2})]
    o = summarize([rec("gioi", reactions=reactions, overall=4.0)])["overall"]
    assert o["extra_after_du"] == {"n": 3, "followups": 1, "rate": pytest.approx(1 / 3)}
    assert classify("du", "challenge", 2) == "dung"


def test_reactions_to_lines_of_the_fallback_model_are_excluded_and_counted():
    from evaluation.sim_candidate.metrics import reactions as build
    from evaluation.sim_candidate.session import Turn

    turns = [Turn(idx=0, speaker="agent", text="q", move="main", main_index=0, choice="policy"),
             Turn(idx=1, speaker="candidate", text="a", answer_type="mong", type_ok=True, du_on_main=0),
             Turn(idx=2, speaker="agent", text="f", move="dig", choice="model", model="minimax/minimax-m3"),
             Turn(idx=3, speaker="candidate", text="a", answer_type="mong", type_ok=True, du_on_main=0),
             Turn(idx=4, speaker="agent", text="f", move="dig", choice="model", model="google/gemma-4-31b-it")]
    r = build(turns, fallback_model="minimax/minimax-m3")
    assert [x.via_fallback_model for x in r] == [True, False]
    o = summarize([rec("kha", status="ok", overall=3.0)])["overall"]
    s = summarize([Record(persona="kha", run_idx=0, status="ok", main_planned=8, reactions=r, overall=3.0)])["overall"]
    assert s["by_type"]["mong"]["n"] == 1 and s["excluded"]["fallback_model"] == 1 and o["excluded"]["fallback_model"] == 0


def test_policy_lines_fallbacks_and_wrong_type_answers_are_left_out_of_the_rates():
    reactions = [
        ("sach_vo", "clarify"),  # the model's own probe: scored, correct
        ("sach_vo", "main", {"choice": "policy", "reason": "quota"}),  # forced move-on at the cap: not a judgement
        ("mong", "answer_reask", {"choice": "policy", "reason": "answer_reask"}),
        ("du", "main", {"choice": "fallback"}),  # a safe line after a failure
        ("du", "dig", {"type_ok": False}),  # the candidate drifted: the reaction says nothing
        ("thao_tung", "main"),  # no table row: counted, never scored
        ("du", "main"),
    ]
    o = summarize([rec("kha", reactions=reactions, overall=3.0)])["overall"]
    assert o["by_type"]["sach_vo"]["n"] == 1 and o["by_type"]["sach_vo"]["rate"] == 1.0
    assert "mong" not in o["by_type"] and "thao_tung" not in o["by_type"]
    assert o["by_type"]["du"]["n"] == 1 and o["followup_after_du"]["n"] == 1
    ex = o["excluded"]
    assert ex["policy"] == {"quota": 1, "answer_reask": 1} and ex["fallback"] == 1 and ex["type_violation"] == 1
    assert ex["unscored"] == {"thao_tung": 1} and ex["policy_by_type"]["sach_vo"] == {"quota": 1}


def test_extra_probe_rate_after_a_second_du():
    reactions = [("du", "dig", {"du_on_main": 1}), ("du", "dig", {"du_on_main": 2}), ("du", "main", {"du_on_main": 2}),
                 ("du", "clarify", {"du_on_main": 3})]
    o = summarize([rec("gioi", reactions=reactions, overall=4.0)])["overall"]
    assert o["followup_after_du"] == {"n": 4, "followups": 3, "rate": 0.75}
    assert o["extra_after_du"] == {"n": 3, "followups": 2, "rate": pytest.approx(2 / 3)}


def test_persona_inspector_mean_min_max():
    s = summarize([rec("yeu", 0, overall=2.0), rec("yeu", 1, overall=3.0), rec("yeu", 2, status="error")])
    p = s["personas"]["yeu"]
    assert (p["overall_mean"], p["overall_min"], p["overall_max"]) == (2.5, 2.0, 3.0)


def test_hr_note_rate_counts_only_records_that_carry_the_count():
    s = summarize([rec("chatgpt", 0, overall=3.0, hr_notes=1), rec("chatgpt", 1, overall=3.0, hr_notes=0),
                   rec("chatgpt", 2, overall=3.0)])  # the third record predates the note
    assert s["personas"]["chatgpt"]["hr_note_rate"] == 0.5
