"""cost.py: giá STT/LLM và sổ chi phí chặn trần."""
import json

import pytest

import cost
from cost import CAP_USD, guard_budget, llm_cost, record, spent, stt_cost


def test_stt_cost_uses_min_billed():
    assert stt_cost([3.0, 12.0]) == pytest.approx(22 / 3600 * 0.111)


def test_llm_cost_per_call_tokens():
    # 10 lần gọi, mỗi lần 1000 vào + 200 ra, giá 0,15 / 0,60 USD mỗi triệu token
    assert llm_cost(10, 1000, 200, 0.15, 0.60) == pytest.approx(10 * (1000 * 0.15 + 200 * 0.60) / 1e6)


def test_constants():
    assert CAP_USD == 2.0 and cost.MIN_BILLED_S == 10.0 and cost.GROQ_PRICE_CHECKED == "2026-11-02"
    assert cost.LEDGER.name == "cost-ledger.jsonl" and cost.LEDGER.parent.name == "runs"


def test_budget_cap(tmp_path):  # sổ đã ghi 1.9 USD
    ledger = tmp_path / "l.jsonl"
    record("stt", "vong-1", estimate=1.9, actual=1.9, ledger=ledger)
    with pytest.raises(SystemExit):
        guard_budget(0.2, ledger=ledger)
    guard_budget(0.05, ledger=ledger)


def test_spent_prefers_actual_over_estimate(tmp_path):
    ledger = tmp_path / "l.jsonl"
    record("stt", "a", estimate=0.5, actual=0.3, ledger=ledger)
    record("llm", "b", estimate=0.2, actual=None, ledger=ledger)
    assert spent(ledger=ledger) == pytest.approx(0.5)


def test_spent_of_missing_ledger_is_zero(tmp_path):
    assert spent(ledger=tmp_path / "none" / "l.jsonl") == 0.0
    guard_budget(CAP_USD, ledger=tmp_path / "none" / "l.jsonl")


def test_one_row_per_spend_cannot_double_count(tmp_path):
    ledger = tmp_path / "l.jsonl"
    record("stt", "vong-1", estimate=0.5, actual=0.4, ledger=ledger)
    with pytest.raises(ValueError):
        record("stt", "vong-1", estimate=0.5, actual=0.4, ledger=ledger)  # cùng lượt chi: không ghi dòng thứ hai
    record("llm", "vong-1", estimate=0.1, actual=None, ledger=ledger)  # kind khác là lượt chi khác
    assert spent(ledger=ledger) == pytest.approx(0.5)
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2


def test_record_appends_one_json_line_per_call(tmp_path):
    ledger = tmp_path / "sub" / "l.jsonl"
    record("stt", "a", 0.1, 0.1, ledger=ledger)
    record("llm", "b", 0.2, None, ledger=ledger)
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert [r["kind"] for r in rows] == ["stt", "llm"] and rows[1]["actual"] is None and "at" in rows[0]
