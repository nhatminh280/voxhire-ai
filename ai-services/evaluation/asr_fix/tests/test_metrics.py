"""metrics.py: chuẩn hoá, ghép mảnh thuật ngữ, đếm thuật ngữ, vi phạm chống đổi nghĩa."""
import math

import pytest

from metrics import (compact, cs_stats, join_terms, normalize, percentile, scored_wer, term_counts, violations,
                     wer)


def test_normalize_keeps_tone_marks_and_drops_punctuation():
    assert normalize("Em dùng FastAPI, API's!") == "em dùng fastapi apis"


def test_compact_removes_spaces():
    assert compact("Fast API") == "fastapi" and compact("Next.js") == "nextjs"


def test_join_terms_merges_split_terms():
    assert join_terms("em dùng fast api và next js", ["FastAPI", "Next.js"]) == "em dùng fastapi và nextjs"


def test_join_terms_prefers_longest_run_and_leaves_other_words():
    assert join_terms("rest api và api", ["REST API", "API"]) == "restapi và api"


def test_term_counts_ignore_case_and_spacing():
    assert term_counts("Em dùng FastAPI", "em dùng fast api", ["FastAPI"]) == {"total": 1, "hit": 1, "extra": 0}
    assert term_counts("Em dùng pandas", "em dùng bản đồ", ["pandas"])["hit"] == 0


def test_term_counts_hit_is_capped_by_reference_count_and_counts_extra():
    got = term_counts("em dùng redis", "redis redis và redis", ["Redis"])
    assert got == {"total": 1, "hit": 1, "extra": 2}


def test_scored_wer_does_not_charge_split_terms():
    assert scored_wer(["Em dùng FastAPI"], ["em dùng fast api"], [["FastAPI"]]) == 0.0
    assert wer(["em dùng fastapi"], ["em dùng fast api"]) > 0


def test_scored_wer_counts_real_errors():
    assert scored_wer(["em dùng pandas"], ["em dùng bản đồ"], [["pandas"]]) == pytest.approx(2 / 3)


def test_violations():
    assert violations("em không dùng ORM", "em dùng ORM")["negation"] == 1
    assert violations("hết hạn sau mười phút", "hết hạn sau Redis phút")["number"] == 1
    assert violations("chuyên bán cát và đá", "chuyên bán cache và đá")["trap"] == 1
    assert violations("em dùng pandas", "em dùng panda", ref="em dùng pandas")["broke_correct"] == 1
    assert violations("em dùng pandas", "em dùng Pandas", ref="em dùng pandas")["broke_correct"] == 0


def test_violations_khong_counts_in_both_negation_and_number():
    # plan quy định: `không` vừa là phủ định vừa là chữ chỉ số, nên hai cột cùng tăng
    v = violations("em không dùng ORM", "em dùng ORM")
    assert v["negation"] == 1 and v["number"] == 1


def test_violations_clean_when_nothing_changes():
    text = "em chưa từng dùng 3 phiên bản, không phải cát"
    assert violations(text, text, ref=text) == {"negation": 0, "number": 0, "trap": 0, "broke_correct": 0}


def test_violations_negation_phrase_counts_once_and_digits_count():
    assert violations("em không phải dev", "em phải dev")["negation"] == 1
    assert violations("em dùng Python 3 12", "em dùng Python")["number"] == 2


def test_violations_trap_only_counts_decrease():
    assert violations("em bán cache", "em bán cát")["trap"] == 0
    assert violations("bản đồ và cà phê", "bản đồ và cafe")["trap"] == 1


def test_violations_broke_correct_needs_ref():
    assert violations("em dùng pandas", "em dùng panda")["broke_correct"] == 0


def test_percentile():
    assert percentile([1, 2, 3, 4], 50) == pytest.approx(2.5)
    assert percentile([10.0], 95) == 10.0
    assert math.isnan(percentile([], 50))


def test_cs_stats_is_copied_and_finds_terms():
    got = cs_stats("em dùng FastAPI", "em dùng fastapi", ["FastAPI"])
    assert got["terms"] == 1 and got["terms_hit"] == 1
