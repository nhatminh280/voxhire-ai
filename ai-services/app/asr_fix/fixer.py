"""Bộ sửa lỗi ASR của một buổi: lớp 2 (dò chữ gần âm) rồi móc lớp 3 (LLM nhỏ, có hạn giờ), dưới một trần tổng thời gian.

`AsrFixer.fix` không bao giờ raise (trừ `CancelledError`): quá trần hoặc lỗi bất ngờ thì trả chữ thô và `failed=True`, tức
lời ứng viên tới Orchestrator y như khi không có lớp sửa lỗi. Log chỉ có số đếm và thời gian, không có chữ của ứng viên.
"""
import asyncio
import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app.asr_fix import guard
from app.asr_fix.matcher import REPLACE_MIN, SUSPECT_MIN, Suspect, Vocabulary, match
from app.contracts import ASR_MAX_RAW, AsrReplacement, AsrSegment
from app.orchestrator.utterance import words

logger = logging.getLogger(__name__)

# (Claude chọn) trần an toàn: quá thì giữ chữ gốc. Task 11 hạ trần tới giá trị nhỏ nhất không làm độ đúng tụt dưới 75 %
# (quyết định 10/11: càng nhanh càng tốt).
TOTAL_CAP_S = 1.0
LLM_MIN_WORDS = 4  # câu từ 4 chữ trở lên mới gọi lớp 3: "Có ạ", "Dạ đúng rồi" không có gì để sửa


class Corrector(Protocol):
    """Lớp 3: đề xuất các thay thế từng cụm; code (không phải LLM) quyết định đặt hay bỏ."""

    async def propose(self, text: str, *, suspects: Sequence[Suspect], vocabulary: Sequence[str],
                      question: str, earlier: Sequence[str]) -> list[AsrReplacement]: ...


@dataclass(frozen=True)
class FixResult:
    """`text` là chữ gửi đi; `segment` là bản ghi để lưu (chữ thô và các thay thế)."""

    text: str
    segment: AsrSegment
    suspects: int
    llm: Literal["off", "skipped", "ok", "timeout", "error"]
    llm_ms: int | None
    total_ms: int
    failed: bool = False

    def log_line(self) -> str:
        """Một dòng log chỉ có số đếm và thời gian."""
        if self.failed:
            return f"asr fix: failed, {self.total_ms} ms total"
        n = len(self.segment.replacements)
        llm = f"{self.llm_ms} ms" if self.llm == "ok" else self.llm
        return f"asr fix: {n} replaced, {self.suspects} suspect, llm {llm}, {self.total_ms} ms total"


class AsrFixer:
    """Sửa chữ của từng đoạn STT theo từ vựng của buổi. Từ vựng đặt sau (`set_vocabulary`); chưa có thì không đổi gì."""

    def __init__(self, *, corrector: Corrector | None = None, llm_timeout_s: float = 0.8,
                 total_cap_s: float = TOTAL_CAP_S, clock: Callable[[], float] = time.perf_counter,
                 replace_min: float = REPLACE_MIN, suspect_min: float = SUSPECT_MIN) -> None:
        self._corrector = corrector
        self._llm_timeout_s = llm_timeout_s
        self._total_cap_s = total_cap_s
        self._clock = clock
        # (Claude chọn) hai ngưỡng chỉ để bộ đo quét; worker dùng mặc định của matcher
        self._thresholds = {"replace_min": replace_min, "suspect_min": suspect_min}
        self._vocab: Vocabulary | None = None
        # Số lời gọi `fix` đang chạy (stt_in_flight của G2 sẽ cộng số này): đếm chữ còn CHỜ gửi đi, không đếm CPU. Quá trần
        # thì `fix` trả chữ thô ngay và `in_flight` giảm, dù thread `match` bị bỏ lại có thể còn chạy nốt ở nền.
        self.in_flight = 0

    @property
    def terms(self) -> tuple[str, ...]:
        """Từ vựng đang dùng (rỗng khi chưa đặt)."""
        return self._vocab.terms if self._vocab is not None else ()

    async def set_vocabulary(self, terms: Sequence[str]) -> None:
        """Dựng khoá âm ngoài vòng sự kiện (G2P chậm) rồi thay từ vựng một lần."""
        self._vocab = await asyncio.to_thread(Vocabulary, list(terms))

    async def fix(self, text: str, *, question: str = "", earlier: Sequence[str] = (),
                  count_in_flight: bool = True) -> FixResult:
        """Sửa `text` (một đoạn STT). `question`: câu agent vừa nói; `earlier`: chữ đã sửa của các đoạn trước trong lượt.
        `count_in_flight=False`: không tính vào `in_flight` (bản cả lượt sửa ở nền, chưa phải chữ đang chờ gửi đi)."""
        started = self._clock()
        step = 1 if count_in_flight else 0
        self.in_flight += step
        try:
            return await asyncio.wait_for(self._fix(text, question, earlier, started), self._total_cap_s)
        except asyncio.TimeoutError:
            return self._failed(text, started, "timeout")
        except Exception as exc:  # noqa: BLE001 - chữ của ứng viên không được mất vì lớp sửa lỗi
            logger.warning("asr fix failed: %s", type(exc).__name__)  # tên lỗi thôi, không có chữ
            return self._failed(text, started, "error")
        finally:
            self.in_flight -= step

    def _ms(self, started: float) -> int:
        return _ceil_ms(self._clock() - started)

    def _failed(self, text: str, started: float, llm: Literal["timeout", "error"]) -> FixResult:
        return FixResult(text=text, segment=AsrSegment(raw=text[:ASR_MAX_RAW]), suspects=0, llm=llm, llm_ms=None,
                         total_ms=self._ms(started), failed=True)

    async def _fix(self, text: str, question: str, earlier: Sequence[str], started: float) -> FixResult:
        raw = text[:ASR_MAX_RAW]
        vocab = self._vocab
        if vocab is None or vocab.empty:
            return FixResult(text, AsrSegment(raw=raw), 0, "off", None, self._ms(started))
        res = await asyncio.to_thread(match, text, vocab, **self._thresholds)
        fixed = res.text
        reps = [AsrReplacement(original=r.original, replacement=r.replacement, layer="match",
                               score=round(r.score, 3)) for r in res.replacements]
        llm: Literal["off", "skipped", "ok", "timeout", "error"] = "off"
        llm_ms: int | None = None
        if self._corrector is not None:
            if res.suspects and len(words(fixed)) >= LLM_MIN_WORDS:
                t_llm = self._clock()
                try:
                    proposals = await asyncio.wait_for(
                        self._corrector.propose(fixed, suspects=res.suspects, vocabulary=vocab.terms,
                                                question=question, earlier=earlier),
                        self._llm_timeout_s)
                except asyncio.TimeoutError:
                    llm = "timeout"
                except Exception as exc:  # noqa: BLE001 - lớp 3 hỏng thì giữ chữ của lớp 2
                    logger.warning("asr fix layer 3 failed: %s", type(exc).__name__)
                    llm = "error"
                else:
                    llm, llm_ms = "ok", _ceil_ms(self._clock() - t_llm)
                    fixed, applied = _apply(fixed, proposals)
                    reps += applied
            else:
                llm = "skipped"
        return FixResult(fixed, AsrSegment(raw=raw, replacements=reps), len(res.suspects), llm, llm_ms,
                         self._ms(started))


def _ceil_ms(seconds: float) -> int:
    """Mili giây làm tròn lên (Claude chọn): một lần `fix` thật không bao giờ báo 0 ms, số báo là cận trên."""
    return math.ceil(round(seconds * 1000, 3))


def _apply(text: str, proposals: Sequence[AsrReplacement]) -> tuple[str, list[AsrReplacement]]:
    """Đặt từng thay thế của lớp 3 lên `text`: bỏ cái vi phạm luật chống đổi nghĩa và cái không định vị được đúng một chỗ."""
    applied: list[AsrReplacement] = []
    for p in proposals:
        if guard.violation(p.original, p.replacement):
            continue
        if p.score is not None and not math.isfinite(p.score):
            continue  # NaN / inf would not survive JSON on the way to the Orchestrator
        span = guard.locate(text, p.original)
        if span is None:
            continue
        text = text[:span[0]] + p.replacement.strip() + text[span[1]:]
        applied.append(p)
    return text, applied
