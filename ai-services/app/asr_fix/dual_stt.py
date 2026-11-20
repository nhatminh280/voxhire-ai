"""Lớp 1 trong worker: mỗi đoạn STT gửi Groq hai lần song song (có và không prompt từ vựng), chọn bản có prompt trừ khi nó hỏng.

Plugin `openai.STT` chỉ có một prompt chung cho cả STT (`_opts.prompt`, đọc lúc dựng yêu cầu), nên hai yêu cầu cùng lúc không thể
chia sẻ một đối tượng: `DualPromptSTT` giữ hai `openai.STT` dựng từ cùng cài đặt, một không prompt và một có prompt. Mỗi yêu cầu
đọc prompt của đối tượng mình ngay lúc dựng, không có trạng thái đổi được dùng chung giữa hai yêu cầu đang chạy.

Đứng TRONG `ProbedSTT` (`ProbedSTT(DualPromptSTT(...))`) nên một đoạn vẫn là một yêu cầu logic (`in_flight`, dòng `stt request:`).
Log chỉ có số, không có chữ của ứng viên hay của prompt.
"""
import asyncio
import dataclasses
import logging
import re
import time
import unicodedata
from typing import Any

from livekit.agents import stt
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, NotGivenOr
from livekit.agents.utils import AudioBuffer

from app.asr_fix.prompt import LIST_FRAME, NATURAL_FRAME

logger = logging.getLogger("interview-agent")

GUARD_RATIO = 0.8  # (Claude chọn) chỉnh trên nửa tune của vòng lop1: số chữ có prompt phải nằm trong [0,8; 1,5] lần số chữ không prompt
SHORT_SLACK_WORDS = 2  # (Claude chọn) chỉ cho guard lúc chốt lượt: các mẩu ghép đếm lặp/restart hai lần mà bản cả lượt bỏ (m-stt4 Q2b: 15 vs 19 chữ, "Redis" đúng hơn "Reddit" mà bị chặn; 9 lượt thật, tỉ lệ chỉ 0,79 lọt dưới 0,8), nên nới số chữ tuyệt đối thay vì hạ tỉ lệ
# Hạn chờ bản còn lại (Task 9b fix 1, theo quyết định "nhanh nhất có thể, chọn theo số đo"): LiveKit chốt lượt ở speech-end + ngưỡng
# im lặng (config silence_threshold_ms, mặc định 1,5 s); speech-end được lùi về trước đúng khoảng im lặng của VAD (Silero mặc định
# 0,55 s) nên yêu cầu STT bắt đầu khi lượt đã trôi ~0,55 s. Cửa sổ còn lại của STT: W = ngưỡng - VAD_SILENCE_S (~0,95 s). Sau kết quả
# đầu (t_first) chờ bản kia tới max(t_first + MIN_EXTRA_WAIT_S, t0 + W), nhưng không quá t_first + MAX_EXTRA_WAIT_S. Task 11/12 chỉnh.
VAD_SILENCE_S = 0.55
DEFAULT_SILENCE_THRESHOLD_S = 1.5  # = settings.silence_threshold_ms / 1000
MIN_EXTRA_WAIT_S = 0.1  # (Claude chọn) luôn cho bản kia ít nhất chừng này, kể cả khi cửa sổ đã hết
MAX_EXTRA_WAIT_S = 0.6  # (Claude chọn) trần chờ thêm sau kết quả đầu (bằng hạn cố định cũ)
_LONG_SUM = 2.3  # giới hạn "dài" = (2,3 - ratio) lần số chữ bản thường; làm tròn để 2,3 - 0,8 đúng 1,5 (không phải 1,4999...)
_ECHO_MIN_WORDS = 4  # (Claude chọn) cụm cố định của khung ngắn hơn thế (vd "Thuật ngữ") là chữ thường gặp, không coi là tiếng vọng

# chép từ evaluation/asr_fix/metrics.py (normalize) @ 38194a7, không sửa logic: app không được import từ evaluation/
_JOINERS = {"'", "’", "‘", "`"}


def normalize(text: str) -> str:
    """Chuỗi đã chuẩn hoá; các chữ cách nhau một dấu cách."""
    text = unicodedata.normalize("NFC", text).lower()
    out = []
    for ch in text:
        if ch in _JOINERS:
            continue
        cat = unicodedata.category(ch)
        out.append(ch if cat[0] in ("L", "N", "M") else " ")
    return " ".join(unicodedata.normalize("NFC", "".join(out)).split())


def _words(text: str) -> list[str]:
    return normalize(text).split()


def _frame_phrases() -> list[list[str]]:
    """Cụm cố định của hai khung prompt (phần ngoài `{terms}`, tách thêm ở dấu câu), dạng danh sách chữ đã chuẩn hoá."""
    phrases = []
    for frame in (LIST_FRAME, NATURAL_FRAME):
        for part in frame.split("{terms}"):
            for sentence in re.split(r"[.:;!?]", part):
                words = _words(sentence)
                if len(words) >= _ECHO_MIN_WORDS:
                    phrases.append(words)
    return phrases


def _echoes_prompt(prompted_words: list[str]) -> bool:
    haystack = f" {' '.join(prompted_words)} "
    return any(f" {' '.join(p)} " in haystack for p in _frame_phrases())


def _guard_reason(prompted: str, plain: str, ratio: float = GUARD_RATIO, *, short_slack: float = 0.0) -> str | None:
    """None khi bản có prompt dùng được, không thì "echo" | "short" | "long"; "short" cho phép thiếu `short_slack` chữ."""
    p_words, plain_words = _words(prompted), _words(plain)
    if _echoes_prompt(p_words):
        return "echo"
    if plain_words:
        if len(p_words) < ratio * len(plain_words) - short_slack:
            return "short"
        if len(p_words) > round(_LONG_SUM - ratio, 6) * len(plain_words):
            return "long"
    return None


def guard_reason(prompted: str, plain: str, ratio: float = GUARD_RATIO) -> str | None:
    """Như `_guard_reason`, cho chỗ khác dùng: từ 20/11 bản cả lượt (một yêu cầu có prompt) được chặn lúc chốt lượt, so với
    chữ gốc các mẩu của chính lượt đó (voice/agent.py). Khác `_guard_reason` ở chỗ cho phép ngắn hơn SHORT_SLACK_WORDS chữ
    (các mẩu có thể đếm lặp/restart hai lần)."""
    return _guard_reason(prompted, plain, ratio, short_slack=SHORT_SLACK_WORDS)


def guard_broken(prompted: str, plain: str, ratio: float = GUARD_RATIO) -> bool:
    """True khi bản có prompt trông hỏng: vọng lại prompt, hoặc dài/ngắn lệch quá so với bản không prompt (bản không prompt
    rỗng thì chỉ xét tiếng vọng)."""
    return _guard_reason(prompted, plain, ratio) is not None


def _text(event: stt.SpeechEvent) -> str:
    return event.alternatives[0].text if event.alternatives else ""


def second_wait_s(t0: float, t_first: float, now: float, window_s: float, min_extra_s: float = MIN_EXTRA_WAIT_S,
                  max_extra_s: float = MAX_EXTRA_WAIT_S) -> float:
    """Còn chờ bản kia bao lâu: tới max(t_first + min_extra, t0 + window), không quá t_first + max_extra (không âm)."""
    deadline = min(max(t_first + min_extra_s, t0 + window_s), t_first + max_extra_s)
    return max(0.0, deadline - now)


def _no_words_or_echo(event: stt.SpeechEvent) -> bool:
    """Bản có prompt không dùng được khi chưa có bản thường kiểm: rỗng (mất đoạn) hoặc vọng prompt."""
    words = _words(_text(event))
    return not words or _echoes_prompt(words)


def _failure(task: "asyncio.Future[stt.SpeechEvent]") -> BaseException | None:
    """Lỗi của task đã xong (None = thành công). Task tự bị huỷ tính là lỗi: không để nó cuốn bản kia theo."""
    if task.cancelled():
        return RuntimeError("stt request cancelled")
    return task.exception()


class DualPromptSTT(stt.STT):
    """Hai STT cùng cài đặt (không prompt / có prompt) chạy song song cho mỗi đoạn khi đã có prompt; chưa có prompt thì
    đúng một yêu cầu thường."""

    def __init__(self, plain: stt.STT, prompted: stt.STT, *, ratio: float = GUARD_RATIO,
                 silence_threshold_s: float = DEFAULT_SILENCE_THRESHOLD_S, min_extra_wait_s: float = MIN_EXTRA_WAIT_S,
                 max_extra_wait_s: float = MAX_EXTRA_WAIT_S) -> None:
        super().__init__(capabilities=plain.capabilities)
        self._plain = plain
        self._prompted = prompted
        self._prompt = ""
        self._ratio = ratio
        self._window_s = max(0.0, silence_threshold_s - VAD_SILENCE_S)
        self._min_extra_s = min_extra_wait_s
        self._max_extra_s = max_extra_wait_s
        self._label = plain.label
        self._recognize_metrics_needed = False  # mỗi STT bên trong tự phát số đo của nó; phát lại ở đây sẽ đếm đôi
        for inner in (plain, prompted):
            inner.on("metrics_collected", self._forward_metrics)

    @property
    def model(self) -> str:
        return self._plain.model

    @property
    def provider(self) -> str:
        return self._plain.provider

    @property
    def capabilities(self) -> stt.STTCapabilities:
        return self._plain.capabilities

    def _forward_metrics(self, *args: Any, **kwargs: Any) -> None:
        self.emit("metrics_collected", *args, **kwargs)

    def set_prompt(self, text: str) -> None:
        """Đặt prompt cho các yêu cầu sau (rỗng = chỉ còn yêu cầu thường). Yêu cầu đang chạy giữ prompt đã dựng."""
        self._prompt = text.strip()
        self._prompted.update_options(prompt=self._prompt)

    async def recognize(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        # ghi đè `recognize` (không chỉ `_recognize_impl`): vòng thử lại đã nằm ở hai STT bên trong, thêm một vòng nữa ở đây
        # sẽ nhân số yêu cầu lên
        if not self._prompt:
            return await self._plain.recognize(buffer, language=language, conn_options=conn_options)
        try:
            return await self._dual(buffer, language, conn_options)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # cả hai hỏng: một sự kiện lỗi cho đoạn này, như khi STT đơn hỏng; lỗi của yêu cầu đã được cứu thì không phát
            # (AgentSession đếm lỗi STT để đóng buổi)
            self._emit_error(exc, recoverable=False)
            raise

    async def _recognize_impl(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        return await self.recognize(buffer, language=language, conn_options=conn_options)

    async def _dual(self, buffer: AudioBuffer, language: NotGivenOr[str], conn_options: APIConnectOptions) -> stt.SpeechEvent:
        t0 = time.perf_counter()
        ends: dict[str, float] = {}
        # bản có prompt không thử lại: bản thường luôn là đường lui, thử lại chỉ nhân số yêu cầu 429 và làm chậm đoạn
        prompted_opts = dataclasses.replace(conn_options, max_retry=0)
        plain_t = asyncio.ensure_future(self._plain.recognize(buffer, language=language, conn_options=conn_options))
        prompted_t = asyncio.ensure_future(self._prompted.recognize(buffer, language=language, conn_options=prompted_opts))
        for name, task in (("plain", plain_t), ("prompted", prompted_t)):  # bản bị huỷ không có giờ kết thúc
            task.add_done_callback(lambda t, n=name: None if t.cancelled() else ends.setdefault(n, time.perf_counter()))
        try:
            event, chosen, reason = await self._choose(plain_t, prompted_t, t0)
        finally:
            for task in (plain_t, prompted_t):
                if not task.done():
                    task.cancel()
            await asyncio.gather(plain_t, prompted_t, return_exceptions=True)  # lấy lỗi của bên thua, không để "never retrieved"
        now = time.perf_counter()

        def ms(name: str) -> str:  # bản bị huỷ chưa xong: ">N ms" (thời gian tới lúc chọn)
            return f"{round((ends.get(name, now) - t0) * 1000)} ms" if name in ends else f">{round((now - t0) * 1000)} ms"

        logger.info("stt dual: chose %s (%s), prompted %s, plain %s", chosen, reason, ms("prompted"), ms("plain"))
        return event

    def _extra_wait(self, t0: float, t_first: float) -> float:
        return second_wait_s(t0, t_first, time.perf_counter(), self._window_s, self._min_extra_s, self._max_extra_s)

    async def _choose(self, plain_t: "asyncio.Future[stt.SpeechEvent]", prompted_t: "asyncio.Future[stt.SpeechEvent]",
                      t0: float) -> tuple[stt.SpeechEvent, str, str]:
        await asyncio.wait({plain_t, prompted_t}, return_when=asyncio.FIRST_COMPLETED)
        t_first = time.perf_counter()
        if plain_t.done() and prompted_t.done():
            return self._decide(plain_t, prompted_t)
        if prompted_t.done():  # bản có prompt về trước
            if _failure(prompted_t) is not None:
                await asyncio.wait({plain_t})
                return self._decide(plain_t, prompted_t)  # plain hỏng nốt thì ném lỗi của plain
            await asyncio.wait({plain_t}, timeout=self._extra_wait(t0, t_first))
            if plain_t.done():
                return self._decide(plain_t, prompted_t)
            if not _no_words_or_echo(prompted_t.result()):  # quá hạn: dùng bản có prompt, bỏ kiểm độ dài
                return prompted_t.result(), "prompted", "plain_late"
            await asyncio.wait({plain_t})  # rỗng hoặc vọng prompt thì không dùng được: chờ bản thường
            return self._decide(plain_t, prompted_t)
        # bản thường về trước
        if _failure(plain_t) is not None:
            await asyncio.wait({prompted_t})
            return self._decide(plain_t, prompted_t)
        await asyncio.wait({prompted_t}, timeout=self._extra_wait(t0, t_first))
        if prompted_t.done():
            return self._decide(plain_t, prompted_t)
        return plain_t.result(), "plain", "prompted_late"

    def _decide(self, plain_t: "asyncio.Future[stt.SpeechEvent]",
                prompted_t: "asyncio.Future[stt.SpeechEvent]") -> tuple[stt.SpeechEvent, str, str]:
        """Cả hai đã xong (thành công hoặc lỗi)."""
        plain_exc, prompted_exc = _failure(plain_t), _failure(prompted_t)
        if plain_exc is not None and prompted_exc is not None:
            raise plain_exc
        if prompted_exc is not None:
            return plain_t.result(), "plain", "prompted_failed"
        if plain_exc is not None:
            # không có bản thường để kiểm: bản có prompt rỗng hoặc vọng prompt thì không dùng (chữ vọng mang thuật ngữ của JD, ứng
            # viên chưa nói); ném lỗi của plain, đúng như khi chỉ có một yêu cầu thường
            if _no_words_or_echo(prompted_t.result()):
                raise plain_exc
            return prompted_t.result(), "prompted", "plain_failed"
        reason = _guard_reason(_text(prompted_t.result()), _text(plain_t.result()), self._ratio)
        if reason is None:
            return prompted_t.result(), "prompted", "ok"
        return plain_t.result(), "plain", reason

    def _update_session_keyterms(self, keyterms: list[str]) -> None:
        self._plain._update_session_keyterms(keyterms)
        self._prompted._update_session_keyterms(keyterms)

    def _push_conversation_item(self, item: Any) -> None:
        self._plain._push_conversation_item(item)
        self._prompted._push_conversation_item(item)

    def prewarm(self) -> None:
        self._plain.prewarm()
        self._prompted.prewarm()

    async def aclose(self) -> None:
        for inner in (self._plain, self._prompted):
            inner.off("metrics_collected", self._forward_metrics)
        await self._plain.aclose()
        await self._prompted.aclose()
