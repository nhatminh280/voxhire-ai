"""Call log writer and spending cap of the LLM layer."""

import threading
import time
from pathlib import Path

import pytest

from app.contracts import LlmCallLog
from app.llm.budget import Budget, worst_case_usd
from app.llm.calllog import CallLogger
from app.llm.errors import LlmBudgetExceeded
from app.llm.settings import Price


def make_entry(**over) -> LlmCallLog:
    data = dict(
        ts=1.0,
        interview_id="iv1",
        agent="interview",
        base_url="https://example.test/v1",
        model="m",
        result_type="InterviewTurn",
        ttft_s=0.1,
        total_s=0.5,
        input_tokens=10,
        output_tokens=5,
        cost_usd=0.001,
        cost_source="provider",
        ok=True,
        error_type=None,
        error=None,
        request_messages=[{"role": "user", "content": "Chào"}],
        response_text="Bạn đặt index trên cột nào?",
    )
    data.update(over)
    return LlmCallLog(**data)


def test_log_line_keeps_vietnamese_readable(tmp_path: Path):
    p = tmp_path / "sub" / "calls.jsonl"
    entry = make_entry()
    CallLogger(p, log_content=True).write(entry)
    line = p.read_text(encoding="utf-8").splitlines()[0]
    assert "Bạn đặt index trên cột nào?" in line
    assert "\\u" not in line
    assert LlmCallLog.model_validate_json(line) == entry


def test_log_content_off_drops_prompt_and_answer(tmp_path: Path):
    p = tmp_path / "calls.jsonl"
    CallLogger(p, log_content=False).write(make_entry())
    row = LlmCallLog.model_validate_json(p.read_text(encoding="utf-8"))
    assert row.request_messages is None
    assert row.response_text is None
    assert row.total_s == 0.5
    assert row.input_tokens == 10
    assert row.cost_usd == 0.001


class _SplitWriteFile:
    """File wrapper that emits each write in two chunks with a yield between."""

    def __init__(self, f):
        self._f = f

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._f.close()

    def write(self, text: str) -> None:
        half = len(text) // 2
        self._f.write(text[:half])
        self._f.flush()
        time.sleep(0.001)
        self._f.write(text[half:])
        self._f.flush()


def test_concurrent_writes_do_not_interleave(tmp_path: Path, monkeypatch):
    p = tmp_path / "calls.jsonl"
    real_open = Path.open
    monkeypatch.setattr(
        Path, "open", lambda self, *a, **k: _SplitWriteFile(real_open(self, *a, **k))
    )
    logger = CallLogger(p, log_content=True)
    entry = make_entry()

    def work():
        for _ in range(50):
            logger.write(entry)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = open(p, encoding="utf-8").read().splitlines()
    assert len(lines) == 400
    for line in lines:
        LlmCallLog.model_validate_json(line)


class _SlowBudget(Budget):
    """Budget whose reads of `_spent` yield, exposing any missing lock."""

    @property
    def _spent(self) -> float:
        value = self.__dict__["_v"]
        time.sleep(0.0005)
        return value

    @_spent.setter
    def _spent(self, value: float) -> None:
        self.__dict__["_v"] = value


def test_budget_refuses_a_call_that_could_cross_the_cap():
    b = Budget(5.0)
    b.reserve(4.9)
    with pytest.raises(LlmBudgetExceeded) as err:
        b.reserve(0.2)
    assert "5.00" in str(err.value)
    b.reserve(0.05)


def test_settle_replaces_reservation_by_actual_cost():
    b = Budget(5.0)
    b.reserve(1.0)
    b.settle(1.0, 0.25)
    assert b.spent_usd == pytest.approx(0.25)


def test_budget_rejects_invalid_numbers():
    for bad in (-1.0, float("nan")):
        with pytest.raises(ValueError):
            Budget(bad)
        with pytest.raises(ValueError):
            Budget(5.0).reserve(bad)
        with pytest.raises(ValueError):
            Budget(5.0).settle(0.0, bad)


def test_worst_case_cost():
    price = Price(input_per_m=0.2, output_per_m=0.4)
    assert worst_case_usd(price, 1_000, 500) == pytest.approx(0.0004)


def test_budget_is_thread_safe():
    b = _SlowBudget(100.0)

    def work():
        for _ in range(20):
            b.reserve(0.002)
            b.settle(0.002, 0.001)

    threads = [threading.Thread(target=work) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert b.spent_usd == pytest.approx(10 * 20 * 0.001)


def test_two_concurrent_reserves_near_cap_cannot_both_succeed():
    b = _SlowBudget(1.0)
    barrier = threading.Barrier(8)
    results: list[bool] = []

    def work():
        barrier.wait()
        try:
            b.reserve(0.6)
            results.append(True)
        except LlmBudgetExceeded:
            results.append(False)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1
    assert b.spent_usd == pytest.approx(0.6)


def test_log_content_off_keeps_only_the_error_type(tmp_path: Path):
    p = tmp_path / "calls.jsonl"
    entry = make_entry(ok=False, error_type="LlmOutputError", error="answer is not valid; first 200 chars: 'từ của ứng viên'")
    CallLogger(p, log_content=False).write(entry)
    line = p.read_text(encoding="utf-8")
    assert "ứng viên" not in line and '"error":"LlmOutputError"' in line.replace(" ", "")
    CallLogger(p, log_content=True).write(entry)
    assert "ứng viên" in p.read_text(encoding="utf-8").splitlines()[1]
    ok = tmp_path / "ok.jsonl"
    CallLogger(ok, log_content=False).write(make_entry())
    assert '"error":null' in ok.read_text(encoding="utf-8").replace(" ", "")
