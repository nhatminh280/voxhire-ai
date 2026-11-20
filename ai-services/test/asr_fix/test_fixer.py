"""AsrFixer: lớp 2 (+ móc lớp 3) dưới trần thời gian, không bao giờ raise, đếm lời gọi đang chạy."""
import asyncio
import re
import time

import pytest

from app.asr_fix import fixer as fixer_mod
from app.asr_fix.fixer import TOTAL_CAP_S, AsrFixer, FixResult
from app.contracts import AsrReplacement, AsrSegment

SENTENCE = "xử lý bằng bản đồ trước"  # vocab ["pandas"]: lớp 2 không đổi, có một Suspect


class FakeCorrector:
    def __init__(self, result=None, *, sleep: float = 0.0, error: Exception | None = None) -> None:
        self.result = result or []
        self.sleep = sleep
        self.error = error
        self.calls: list[dict] = []

    async def propose(self, text, *, suspects, vocabulary, question, earlier):
        self.calls.append({"text": text, "suspects": list(suspects), "vocabulary": list(vocabulary),
                           "question": question, "earlier": list(earlier)})
        if self.sleep:
            await asyncio.sleep(self.sleep)
        if self.error:
            raise self.error
        return self.result


async def _fixer(terms, **kw) -> AsrFixer:
    f = AsrFixer(**kw)
    await f.set_vocabulary(terms)
    return f


def _llm_fix(original: str, replacement: str) -> AsrReplacement:
    return AsrReplacement(original=original, replacement=replacement, layer="llm")


def test_total_cap_default():
    assert TOTAL_CAP_S == 1.0


async def test_fixer_without_vocabulary_passes_text_through():
    r = await AsrFixer().fix("em dùng phát a pi")
    assert r.text == "em dùng phát a pi" and r.segment.replacements == [] and r.llm == "off" and not r.failed


async def test_fixer_applies_layer_2_and_logs_counts():
    f = await _fixer(["FastAPI"])
    r = await f.fix("em dùng phát a pi")
    assert r.text == "em dùng FastAPI" and r.segment.raw == "em dùng phát a pi"
    assert [(x.original, x.replacement, x.layer) for x in r.segment.replacements] == [("phát a pi", "FastAPI", "match")]
    assert re.fullmatch(r"asr fix: 1 replaced, 0 suspect, llm off, \d+ ms total", r.log_line())


async def test_set_vocabulary_replaces_the_old_one_and_exposes_terms():
    f = await _fixer(["FastAPI"])
    assert f.terms == ("FastAPI",)
    await f.set_vocabulary(["pandas"])
    assert f.terms == ("pandas",)
    assert (await f.fix("em dùng phát a pi")).text == "em dùng phát a pi"


async def test_slow_corrector_times_out_and_keeps_layer_2_text():
    corrector = FakeCorrector(sleep=2)
    f = await _fixer(["pandas"], corrector=corrector, llm_timeout_s=0.05)
    r = await f.fix(SENTENCE)
    assert r.llm == "timeout" and r.total_ms < 500 and r.text == SENTENCE and not r.failed
    assert r.suspects == 1 and len(corrector.calls) == 1
    assert r.log_line().startswith("asr fix: 0 replaced, 1 suspect, llm timeout,")


async def test_corrector_error_is_swallowed():
    f = await _fixer(["pandas"], corrector=FakeCorrector(error=RuntimeError("boom")))
    r = await f.fix(SENTENCE)
    assert r.llm == "error" and r.text == SENTENCE and not r.failed


async def test_short_answer_never_calls_corrector():
    corrector = FakeCorrector()
    f = await _fixer(["pandas"], corrector=corrector)
    r = await f.fix("Có ạ")
    assert r.llm == "skipped" and corrector.calls == []


async def test_no_suspect_never_calls_corrector():
    corrector = FakeCorrector()
    f = await _fixer(["Kubernetes"], corrector=corrector)
    r = await f.fix("hôm nay trời đẹp quá nhỉ")
    assert r.llm == "skipped" and corrector.calls == []


async def test_corrector_fix_applied_when_placeable():
    corrector = FakeCorrector([_llm_fix("bản đồ", "pandas"), _llm_fix("bàn đồ", "pandas")])
    f = await _fixer(["pandas"], corrector=corrector)
    r = await f.fix(SENTENCE, question="Bạn xử lý dữ liệu thế nào?", earlier=["đoạn trước"])
    assert r.text == "xử lý bằng pandas trước" and r.llm == "ok" and r.llm_ms is not None
    assert [x.original for x in r.segment.replacements] == ["bản đồ"]
    assert r.segment.replacements[0].layer == "llm" and r.segment.raw == SENTENCE
    call = corrector.calls[0]
    assert call["question"] == "Bạn xử lý dữ liệu thế nào?" and call["earlier"] == ["đoạn trước"]
    assert call["vocabulary"] == ["pandas"] and call["text"] == SENTENCE
    assert re.fullmatch(r"asr fix: 1 replaced, 1 suspect, llm \d+ ms, \d+ ms total", r.log_line())


async def test_corrector_replacement_breaking_a_rule_is_dropped():
    corrector = FakeCorrector([_llm_fix("bản đồ", "không pandas")])  # thêm phủ định
    f = await _fixer(["pandas"], corrector=corrector)
    r = await f.fix(SENTENCE)
    assert r.text == SENTENCE and r.segment.replacements == [] and r.llm == "ok"


@pytest.mark.parametrize("score", [float("nan"), float("inf"), float("-inf")])
async def test_corrector_proposal_with_a_non_finite_score_is_dropped(score):
    bad = AsrReplacement(original="bản đồ", replacement="pandas", layer="llm", score=score)
    f = await _fixer(["pandas"], corrector=FakeCorrector([bad]))
    r = await f.fix(SENTENCE)
    assert r.text == SENTENCE and r.segment.replacements == [] and r.llm == "ok"


async def test_corrector_proposal_with_a_finite_or_no_score_is_kept():
    ok = AsrReplacement(original="bản đồ", replacement="pandas", layer="llm", score=0.9)
    f = await _fixer(["pandas"], corrector=FakeCorrector([ok]))
    assert (await f.fix(SENTENCE)).text == "xử lý bằng pandas trước"


async def test_fix_total_time_is_capped(monkeypatch):
    def slow_match(*a, **k):
        time.sleep(0.5)  # chạy trong thread: bị bỏ lại, `fix` không chờ

    monkeypatch.setattr(fixer_mod, "match", slow_match)
    f = await _fixer(["FastAPI"], total_cap_s=0.1)
    r = await f.fix("em dùng phát a pi")
    assert r.failed and r.text == "em dùng phát a pi" and r.segment.replacements == [] and r.total_ms < 400
    assert r.log_line().startswith("asr fix: failed, ") and r.log_line().endswith(" ms total")
    assert f.in_flight == 0


async def test_unexpected_error_returns_raw_text_failed(monkeypatch):
    def broken(*a, **k):
        raise ValueError("bug")

    monkeypatch.setattr(fixer_mod, "match", broken)
    f = await _fixer(["FastAPI"])
    r = await f.fix("em dùng phát a pi")
    assert r.failed and r.text == "em dùng phát a pi" and r.llm == "error"


async def test_overlong_text_still_returns_a_result():
    f = await _fixer(["FastAPI"])
    r = await f.fix("a " * 3000)  # raw dài hơn trần 4000 của AsrSegment: không raise
    assert isinstance(r, FixResult) and len(r.segment.raw) <= 4000


async def test_in_flight_counts_running_fixes_and_resets_on_cancel():
    f = await _fixer(["pandas"], corrector=FakeCorrector(sleep=5), llm_timeout_s=5, total_cap_s=10)
    a = asyncio.create_task(f.fix(SENTENCE))
    b = asyncio.create_task(f.fix(SENTENCE))
    for _ in range(100):
        if f.in_flight == 2:
            break
        await asyncio.sleep(0.01)
    assert f.in_flight == 2
    a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await a
    assert f.in_flight == 1
    b.cancel()
    with pytest.raises(asyncio.CancelledError):
        await b
    assert f.in_flight == 0


async def test_an_uncounted_fix_never_shows_in_flight():
    # bản cả lượt sửa chữ ở nền, trước lúc LiveKit giao lượt: không được tính là "STT đang chạy" (review cuối 20/11)
    f = await _fixer(["pandas"], corrector=FakeCorrector(sleep=5), llm_timeout_s=5, total_cap_s=10)
    t = asyncio.create_task(f.fix(SENTENCE, count_in_flight=False))
    await asyncio.sleep(0.05)
    assert not t.done() and f.in_flight == 0
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert f.in_flight == 0
    r = await (await _fixer(["FastAPI"])).fix("em dùng phát a pi", count_in_flight=False)
    assert r.text == "em dùng FastAPI"


async def test_in_flight_is_zero_after_a_normal_fix():
    f = await _fixer(["FastAPI"])
    await f.fix("em dùng phát a pi")
    assert f.in_flight == 0


async def test_thresholds_can_be_overridden():
    # 0,857 >= 0,85 thay được; ngưỡng 0,95 thì chỉ còn là chỗ đáng ngờ
    f = await _fixer(["FastAPI"], replace_min=0.95)
    r = await f.fix("em dùng phát a pi")
    assert r.text == "em dùng phát a pi" and r.suspects == 1


def test_fix_result_log_line_formats():
    seg = AsrSegment(raw="x")
    ok = FixResult(text="x", segment=seg, suspects=2, llm="ok", llm_ms=420, total_ms=431)
    assert ok.log_line() == "asr fix: 0 replaced, 2 suspect, llm 420 ms, 431 ms total"
    off = FixResult(text="x", segment=seg, suspects=0, llm="skipped", llm_ms=None, total_ms=3)
    assert off.log_line() == "asr fix: 0 replaced, 0 suspect, llm skipped, 3 ms total"
    bad = FixResult(text="x", segment=seg, suspects=0, llm="error", llm_ms=None, total_ms=9, failed=True)
    assert bad.log_line() == "asr fix: failed, 9 ms total"


async def test_elapsed_time_is_rounded_up_to_whole_ms():
    ticks = iter([0.0, 0.0004, 0.0004, 0.0004])  # started, then every later read of the clock
    f = AsrFixer(clock=lambda: next(ticks, 0.0004))
    r = await f.fix("em dùng phát a pi")  # no vocabulary: off, 0,4 ms elapsed
    assert r.total_ms == 1
