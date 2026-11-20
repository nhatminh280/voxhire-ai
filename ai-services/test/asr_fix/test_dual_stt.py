"""Lớp 1 trong worker: STT gọi hai lần song song (có / không prompt) + chặn câu hỏng. Không có mạng."""
import asyncio
import dataclasses
import logging
import time
from types import SimpleNamespace

import pytest
from livekit import rtc
from livekit.agents import APIConnectionError, stt
from livekit.agents.types import APIConnectOptions
from livekit.plugins import openai as lk_openai

from app.agents.interview.stt_probe import ProbedSTT
from app.asr_fix import dual_stt
from app.asr_fix.dual_stt import VAD_SILENCE_S, DualPromptSTT, _guard_reason, guard_broken, guard_reason, second_wait_s
from app.asr_fix.prompt import LIST_FRAME, NATURAL_FRAME, build_whisper_prompt

SECRET = "ung vien noi mot dieu rat bi mat ve du an"  # chữ của ứng viên: không bao giờ vào log
PROMPT = build_whisper_prompt(["FastAPI", "Redis"], "natural")
PLAIN_TEXT = "em dung fast a pi va redis cho du an do"  # 10 chữ
PROMPTED_TEXT = "em dùng FastAPI và Redis cho dự án đó"  # 9 chữ
WAIT = 5.0


def _audio(seconds: float = 1.0) -> rtc.AudioFrame:
    n = int(16000 * seconds)
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=16000, num_channels=1, samples_per_channel=n)


def _event(text: str) -> stt.SpeechEvent:
    return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                           alternatives=[stt.SpeechData(language="vi", text=text)])


class FakeInner(stt.STT):
    """Inner STT: độ trễ, kết quả hoặc lỗi do test chọn; nhớ prompt đã đặt qua update_options và số lần gọi."""

    def __init__(self, text="", *, delay: float = 0.0, exc: BaseException | None = None) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self.text, self.delay, self.exc = text, delay, exc
        self.prompt = None
        self.calls: list[object] = []  # prompt có hiệu lực lúc yêu cầu bắt đầu
        self.retries: list[int] = []  # max_retry của mỗi yêu cầu
        self.started = asyncio.Event()
        self.cancelled = False
        self.closed = False

    @property
    def model(self) -> str:
        return "fake-model"

    @property
    def provider(self) -> str:
        return "fake-provider"

    def update_options(self, *, prompt=None, **_kw) -> None:
        self.prompt = prompt

    async def _recognize_impl(self, buffer, *, language=None, conn_options):
        self.calls.append(self.prompt)
        self.retries.append(conn_options.max_retry)
        self.started.set()
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self.exc is not None:
            raise self.exc
        return _event(self.text)

    async def aclose(self) -> None:
        self.closed = True


def _dual(plain: FakeInner, prompted: FakeInner, window_s: float | None = None, **kw) -> DualPromptSTT:
    """`window_s`: cửa sổ end-of-turn còn lại cho STT (W = ngưỡng im lặng - VAD_SILENCE_S)."""
    if window_s is not None:
        kw["silence_threshold_s"] = VAD_SILENCE_S + window_s
    d = DualPromptSTT(plain, prompted, **kw)
    d.set_prompt(PROMPT)
    return d


async def _run(d, audio=None) -> str:
    ev = await asyncio.wait_for(d.recognize(audio or _audio()), WAIT)
    return ev.alternatives[0].text


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger="interview-agent")


# ---------- guard ----------

def _frame_phrases():
    return ["Phỏng vấn tuyển dụng IT. Thuật ngữ: FastAPI, Redis.",
            "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."]


def test_guard_broken_cases():
    plain = "em dùng fast a pi và redis cho dự án đó"  # 10 chữ
    ok = "em dùng FastAPI và Redis cho dự án đó"  # 9 chữ: không ngắn hơn 0,8 * 10 = 8
    assert not guard_broken(ok, plain)
    for echo in _frame_phrases():  # lặp lại prompt
        assert guard_broken(echo, plain)
        assert guard_broken("em nói " + echo.lower() + " ạ", "em nói mười chữ cho đủ độ dài ở đây ạ ạ")
    # nửa câu đầu của khung list cũng là tiếng vọng
    assert guard_broken("phỏng vấn tuyển dụng IT", "phỏng vấn tuyển dụng it")
    assert guard_broken("em dùng", plain)  # ngắn: 2 < 8
    assert guard_broken("em dùng FastAPI và Redis cho dự án đó " * 2, plain)  # dài: 16 > 1,5 * 10 = 15
    assert not guard_broken("em dùng FastAPI và Redis cho dự án đó " + "nữa", plain)  # 9 chữ
    assert not guard_broken("em dùng FastAPI", "")  # plain rỗng: dùng prompted
    assert guard_broken(_frame_phrases()[1], "")  # ...trừ khi nó vọng prompt
    assert not guard_broken("", "")
    # biên: ratio là tham số
    assert guard_broken("a b c d e f g", "a b c d e f g h i j", ratio=0.8)  # 7 < 8
    assert not guard_broken("a b c d e f g", "a b c d e f g h i j", ratio=0.7)


def test_guard_long_boundary_is_exactly_one_and_a_half():
    plain = " ".join(["a"] * 12)
    assert not guard_broken(" ".join(["a"] * 18), plain)  # 1,5 x: không phải "dài" (2,3 - 0,8 = 1,4999... trước đây)
    assert guard_broken(" ".join(["a"] * 19), plain)
    assert not guard_broken(" ".join(["a"] * 9), " ".join(["a"] * 6))
    assert guard_broken(" ".join(["a"] * 10), " ".join(["a"] * 6))


def test_commit_time_guard_allows_a_word_slack_but_the_dual_path_does_not():
    plain19 = " ".join(["a"] * 19)  # m-stt4 Q2b: các mẩu ghép có 19 chữ (lặp/restart tính hai lần), bản cả lượt 15 chữ
    whole15 = " ".join(["a"] * 15)
    assert dual_stt.SHORT_SLACK_WORDS == 2
    assert guard_reason(whole15, plain19) is None  # 15 >= 0,8 * 19 - 2 = 13,2
    assert _guard_reason(whole15, plain19) == "short" and guard_broken(whole15, plain19)  # đường kép giữ luật cũ: 15 < 15,2
    assert guard_reason(" ".join(["a"] * 13), plain19) == "short"  # 13 < 13,2
    assert guard_reason(" ".join(["a"] * 14), plain19) is None
    assert guard_reason("a", " ".join(["a"] * 5)) == "short"  # 1 < 0,8 * 5 - 2 = 2
    assert guard_reason("a a", " ".join(["a"] * 5)) is None
    assert guard_reason(" ".join(["a"] * 19), " ".join(["a"] * 12)) == "long"  # 19 > 1,5 * 12: không đổi
    assert guard_reason(" ".join(["a"] * 18), " ".join(["a"] * 12)) is None
    assert guard_reason(_frame_phrases()[1], plain19) == "echo"


def test_guard_ratio_is_the_measured_value():
    assert dual_stt.GUARD_RATIO == 0.8 and dual_stt.VAD_SILENCE_S == 0.55
    assert dual_stt.MIN_EXTRA_WAIT_S == 0.1 and dual_stt.MAX_EXTRA_WAIT_S == 0.6 and dual_stt.DEFAULT_SILENCE_THRESHOLD_S == 1.5
    assert abs(DualPromptSTT(FakeInner(), FakeInner())._window_s - 0.95) < 1e-9  # mặc định: 1,5 - 0,55


def test_guard_phrases_come_from_the_frames(monkeypatch):
    monkeypatch.setattr(dual_stt, "LIST_FRAME", "Khung mới hoàn toàn khác {terms}.")
    monkeypatch.setattr(dual_stt, "NATURAL_FRAME", "Câu khác nữa về {terms}.")
    assert guard_broken("khung mới hoàn toàn khác abc", "")
    assert not guard_broken("phỏng vấn tuyển dụng it", "")  # khung cũ không còn trong danh sách


# ---------- một yêu cầu khi không có prompt ----------

async def test_no_prompt_is_a_single_plain_request():
    plain, prompted = FakeInner(PLAIN_TEXT), FakeInner(PROMPTED_TEXT)
    d = DualPromptSTT(plain, prompted)
    assert await _run(d) == PLAIN_TEXT
    assert len(plain.calls) == 1 and plain.calls == [None]  # không có prompt
    assert prompted.calls == []
    d.set_prompt("")
    assert await _run(d) == PLAIN_TEXT and prompted.calls == []


# ---------- chọn ----------

async def test_dual_prefers_prompted_when_sane(caplog):
    plain, prompted = FakeInner(PLAIN_TEXT), FakeInner(PROMPTED_TEXT)
    d = _dual(plain, prompted)
    assert await _run(d) == PROMPTED_TEXT
    assert len(plain.calls) == 1 and len(prompted.calls) == 1
    assert any("stt dual: chose prompted (ok)" in r.getMessage() for r in caplog.records)


async def test_dual_falls_back_on_echo(caplog):
    plain = FakeInner(PLAIN_TEXT)
    prompted = FakeInner("Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis.")
    assert await _run(_dual(plain, prompted)) == PLAIN_TEXT
    assert any("chose plain (echo)" in r.getMessage() for r in caplog.records)


async def test_dual_falls_back_on_short(caplog):
    assert await _run(_dual(FakeInner(PLAIN_TEXT), FakeInner("em dùng"))) == PLAIN_TEXT
    assert any("chose plain (short)" in r.getMessage() for r in caplog.records)


async def test_dual_falls_back_on_long(caplog):
    long = PROMPTED_TEXT + " " + PLAIN_TEXT + " " + PLAIN_TEXT
    assert await _run(_dual(FakeInner(PLAIN_TEXT), FakeInner(long))) == PLAIN_TEXT
    assert any("chose plain (long)" in r.getMessage() for r in caplog.records)


async def test_requests_run_concurrently():
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.2), FakeInner(PROMPTED_TEXT, delay=0.2)
    t0 = time.perf_counter()
    assert await _run(_dual(plain, prompted)) == PROMPTED_TEXT
    assert time.perf_counter() - t0 < 0.35  # song song, không nối đuôi (0,4 s)


# ---------- lỗi ----------

async def test_one_request_failing_uses_the_other(caplog):
    plain, prompted = FakeInner(PLAIN_TEXT), FakeInner(exc=ValueError("boom"))
    assert await _run(_dual(plain, prompted)) == PLAIN_TEXT
    assert any("chose plain (prompted_failed)" in r.getMessage() for r in caplog.records)
    plain, prompted = FakeInner(exc=ValueError("boom")), FakeInner(PROMPTED_TEXT, delay=0.05)
    assert await _run(_dual(plain, prompted)) == PROMPTED_TEXT
    assert any("chose prompted (plain_failed)" in r.getMessage() for r in caplog.records)


async def test_failure_of_the_slower_request_after_the_first_succeeded():
    plain = FakeInner(exc=ValueError("late boom"), delay=0.05)
    assert await _run(_dual(plain, FakeInner(PROMPTED_TEXT))) == PROMPTED_TEXT
    prompted = FakeInner(exc=ValueError("late boom"), delay=0.05)
    assert await _run(_dual(FakeInner(PLAIN_TEXT), prompted)) == PLAIN_TEXT


async def test_both_failing_raises_and_emits_one_error():
    errors = []
    d = _dual(FakeInner(exc=ValueError("plain")), FakeInner(exc=ValueError("prompted")))
    d.on("error", errors.append)
    with pytest.raises(ValueError):
        await _run(d)
    assert len(errors) == 1


async def test_a_recovered_request_emits_no_error_event():
    d = _dual(FakeInner(PLAIN_TEXT), FakeInner(exc=ValueError("boom")))
    errors = []
    d.on("error", errors.append)
    await _run(d)
    assert errors == []  # AgentSession đếm lỗi STT để đóng buổi: đoạn đã cứu được thì không tính


# ---------- chặn thời gian chờ ----------

def test_second_wait_deadline_formula():
    # t0 = 0, cửa sổ W = 0,95, tối thiểu 0,1, tối đa 0,6 sau kết quả đầu (đồng hồ điều khiển được: số đưa thẳng vào)
    assert abs(second_wait_s(0.0, 0.30, 0.30, 0.95) - 0.60) < 1e-9  # đầu về 0,3: tới 0,95 còn 0,65, kẹp ở trần 0,6
    assert abs(second_wait_s(0.0, 0.50, 0.50, 0.95) - 0.45) < 1e-9  # tới hết cửa sổ
    assert abs(second_wait_s(0.0, 0.90, 0.90, 0.95) - 0.10) < 1e-9  # sát hết cửa sổ: vẫn cho tối thiểu 0,1
    assert abs(second_wait_s(0.0, 1.50, 1.50, 0.95) - 0.10) < 1e-9  # cửa sổ đã qua: chỉ 0,1
    assert second_wait_s(0.0, 0.50, 0.70, 0.95) < 0.26  # đã trôi một phần
    assert second_wait_s(0.0, 0.50, 5.0, 0.95) == 0.0  # không âm
    assert abs(second_wait_s(0.0, 0.0, 0.0, 0.95) - 0.6) < 1e-9


async def test_both_inside_the_window_pick_by_the_guard(caplog):
    # cả hai về trong cửa sổ, dù bản thường muộn hơn 0,2 s sau bản có prompt: kiểm độ dài chạy được
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.25), FakeInner("em dùng", delay=0.05)  # prompted ngắn
    d = _dual(plain, prompted, window_s=0.5)
    assert await _run(d) == PLAIN_TEXT
    assert any("chose plain (short)" in r.getMessage() for r in caplog.records)
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.05), FakeInner(PROMPTED_TEXT, delay=0.25)
    assert await _run(_dual(plain, prompted, window_s=0.5)) == PROMPTED_TEXT
    assert any("chose prompted (ok)" in r.getMessage() for r in caplog.records)


async def test_prompted_first_late_plain_uses_prompted_at_the_deadline(caplog):
    plain, prompted = FakeInner(PLAIN_TEXT, delay=2.0), FakeInner(PROMPTED_TEXT, delay=0.05)
    d = _dual(plain, prompted, window_s=0.3, min_extra_wait_s=0.0, max_extra_wait_s=0.6)
    t0 = time.perf_counter()
    assert await _run(d) == PROMPTED_TEXT
    took = time.perf_counter() - t0
    assert 0.25 < took < 0.3 + 0.15  # hạn = t0 + W (0,3), không phải t_first + 0,6
    assert plain.cancelled
    assert any("chose prompted (plain_late)" in r.getMessage() for r in caplog.records)
    assert any("plain >" in r.getMessage() for r in caplog.records)  # bản bị huỷ ghi dạng ">N ms"


async def test_plain_first_late_prompted_uses_plain_at_the_deadline(caplog):
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.05), FakeInner(PROMPTED_TEXT, delay=2.0)
    d = _dual(plain, prompted, window_s=0.3, min_extra_wait_s=0.0)
    t0 = time.perf_counter()
    assert await _run(d) == PLAIN_TEXT
    assert 0.25 < time.perf_counter() - t0 < 0.3 + 0.15
    assert prompted.cancelled
    assert any("chose plain (prompted_late)" in r.getMessage() for r in caplog.records)


async def test_after_the_window_the_other_still_gets_the_minimum():
    # cửa sổ đã hết lúc kết quả đầu về: vẫn chờ MIN_EXTRA (0,2 ở đây), bản kia về trong hạn đó thì được dùng
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.2), FakeInner("em dùng", delay=0.05)
    d = _dual(plain, prompted, window_s=0.0, min_extra_wait_s=0.3)
    assert await _run(d) == PLAIN_TEXT  # plain về sau 0,2 s < 0,05 + 0,3: kiểm độ dài bắt được prompted ngắn


async def test_the_extra_wait_never_exceeds_the_cap():
    plain, prompted = FakeInner(PLAIN_TEXT, delay=2.0), FakeInner(PROMPTED_TEXT, delay=0.01)
    d = _dual(plain, prompted, window_s=5.0, max_extra_wait_s=0.2)  # cửa sổ rất dài nhưng trần 0,2 s
    t0 = time.perf_counter()
    assert await _run(d) == PROMPTED_TEXT
    assert time.perf_counter() - t0 < 0.2 + 0.15


async def test_late_plain_with_an_echoing_prompted_waits_for_plain(caplog):
    echo = "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.3), FakeInner(echo, delay=0.01)
    d = _dual(plain, prompted, window_s=0.05, min_extra_wait_s=0.0)
    assert await _run(d) == PLAIN_TEXT  # tiếng vọng thì không dùng được dù plain muộn
    assert not plain.cancelled
    assert any("chose plain (echo)" in r.getMessage() for r in caplog.records)


async def test_late_plain_with_an_empty_prompted_waits_for_plain(caplog):
    # I2: prompted rỗng về trước, plain có chữ nhưng muộn: không được bỏ đoạn
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.3), FakeInner("", delay=0.01)
    d = _dual(plain, prompted, window_s=0.05, min_extra_wait_s=0.0)
    assert await _run(d) == PLAIN_TEXT
    assert not plain.cancelled


async def test_plain_failing_after_an_echo_raises_plain_error():
    # I1: không còn bản thường để kiểm thì chữ vọng prompt (mang thuật ngữ JD) không được trả về: như khi chỉ có yêu cầu thường
    echo = "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."
    plain, prompted = FakeInner(exc=ValueError("plain down"), delay=0.15), FakeInner(echo, delay=0.01)
    with pytest.raises(ValueError, match="plain down"):
        await _run(_dual(plain, prompted, window_s=0.05, min_extra_wait_s=0.0))


async def test_plain_failing_first_then_prompted_echo_raises_plain_error():
    echo = "Phỏng vấn tuyển dụng IT. Thuật ngữ: FastAPI, Redis."
    plain, prompted = FakeInner(exc=ValueError("plain down"), delay=0.01), FakeInner(echo, delay=0.1)
    with pytest.raises(ValueError, match="plain down"):
        await _run(_dual(plain, prompted))


async def test_plain_failing_then_prompted_empty_raises_plain_error():
    plain, prompted = FakeInner(exc=ValueError("plain down"), delay=0.01), FakeInner("", delay=0.05)
    with pytest.raises(ValueError, match="plain down"):
        await _run(_dual(plain, prompted))


async def test_prompted_failing_first_then_plain_later(caplog):
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.2), FakeInner(exc=ValueError("429"), delay=0.01)
    assert await _run(_dual(plain, prompted, window_s=0.05)) == PLAIN_TEXT  # plain muộn hơn cửa sổ: vẫn chờ, đoạn không mất
    assert any("chose plain (prompted_failed)" in r.getMessage() for r in caplog.records)


async def test_a_request_that_cancels_itself_counts_as_failed():
    class SelfCancel(FakeInner):
        async def _recognize_impl(self, buffer, *, language=None, conn_options):
            raise asyncio.CancelledError

    assert await _run(_dual(FakeInner(PLAIN_TEXT, delay=0.05), SelfCancel())) == PLAIN_TEXT
    assert await _run(_dual(SelfCancel(), FakeInner(PROMPTED_TEXT, delay=0.05))) == PROMPTED_TEXT


async def test_prompted_request_does_not_retry_but_plain_keeps_the_policy():
    plain, prompted = FakeInner(PLAIN_TEXT), FakeInner(PROMPTED_TEXT)
    conn = APIConnectOptions(max_retry=3, retry_interval=0.1, timeout=7.0)
    ev = await asyncio.wait_for(_dual(plain, prompted).recognize(_audio(), conn_options=conn), WAIT)
    assert ev.alternatives[0].text == PROMPTED_TEXT
    assert plain.retries == [3] and prompted.retries == [0]
    assert dataclasses.replace(conn, max_retry=0).timeout == 7.0  # chỉ max_retry đổi
    # prompted hỏng với APIError: gọi đúng một lần (không thử lại), đoạn dùng plain ngay, không chờ hết hạn
    err = APIConnectionError("429")
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.05), FakeInner(exc=err)
    t0 = time.perf_counter()
    ev = await asyncio.wait_for(_dual(plain, prompted).recognize(_audio(), conn_options=conn), WAIT)
    assert ev.alternatives[0].text == PLAIN_TEXT and len(prompted.calls) == 1
    assert time.perf_counter() - t0 < 0.4


# ---------- huỷ ----------

async def test_cancel_cancels_both():
    plain, prompted = FakeInner(PLAIN_TEXT, delay=5), FakeInner(PROMPTED_TEXT, delay=5)
    task = asyncio.create_task(_dual(plain, prompted).recognize(_audio()))
    await asyncio.wait_for(asyncio.gather(plain.started.wait(), prompted.started.wait()), WAIT)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT)
    assert plain.cancelled and prompted.cancelled


async def test_cancel_during_the_wait_cancels_the_other():
    plain, prompted = FakeInner(PLAIN_TEXT, delay=5), FakeInner(PROMPTED_TEXT, delay=0.01)
    task = asyncio.create_task(_dual(plain, prompted, window_s=3, max_extra_wait_s=3).recognize(_audio()))
    await asyncio.wait_for(plain.started.wait(), WAIT)
    await asyncio.sleep(0.1)  # prompted đã xong, đang chờ plain
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT)
    assert plain.cancelled


# ---------- ProbedSTT ----------

async def test_probed_in_flight_counts_one_logical_request(caplog):
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.1), FakeInner(PROMPTED_TEXT, delay=0.1)
    probe = ProbedSTT(_dual(plain, prompted))
    task = asyncio.create_task(probe.recognize(_audio()))
    await asyncio.wait_for(asyncio.gather(plain.started.wait(), prompted.started.wait()), WAIT)
    assert probe.in_flight == 1  # hai yêu cầu Groq, một yêu cầu logic
    await asyncio.wait_for(task, WAIT)
    assert probe.in_flight == 0
    starts = [r.getMessage() for r in caplog.records if r.getMessage().startswith("stt request: start")]
    ends = [r.getMessage() for r in caplog.records if r.getMessage().startswith("stt request:") and "after" in r.getMessage()]
    assert len(starts) == 1 and len(ends) == 1


# ---------- prompt tới yêu cầu thật ----------

class _FakeClient:
    """openai.AsyncClient giả: ghi kwargs của mỗi lần gọi transcriptions.create."""

    def __init__(self, text: str) -> None:
        self.text, self.kwargs = text, []
        self._base_url = SimpleNamespace(netloc=b"fake.local")
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.kwargs.append(kw)
        return SimpleNamespace(text=self.text, language=None, languages=None)


async def test_prompt_update_reaches_the_prompted_request():
    c_plain, c_prompted = _FakeClient(PLAIN_TEXT), _FakeClient(PROMPTED_TEXT)
    plain = lk_openai.STT(language="vi", model="whisper-large-v3", client=c_plain)
    prompted = lk_openai.STT(language="vi", model="whisper-large-v3", client=c_prompted)
    d = DualPromptSTT(plain, prompted)
    await _run(d)
    assert c_prompted.kwargs == []  # chưa có prompt: một yêu cầu thường
    assert len(c_plain.kwargs) == 1
    d.set_prompt(PROMPT)
    assert await _run(d) == PROMPTED_TEXT
    assert c_prompted.kwargs[-1]["prompt"] == PROMPT
    assert c_plain.kwargs[-1]["prompt"] is lk_openai.stt.openai.omit  # yêu cầu thường không mang prompt
    d.set_prompt(PROMPT + " thêm")  # đổi giữa buổi: yêu cầu sau mang prompt mới
    await _run(d)
    assert c_prompted.kwargs[-1]["prompt"] == PROMPT + " thêm"


# ---------- log ----------

async def test_logs_counts_only(caplog):
    plain = FakeInner(f"{SECRET} {SECRET}")
    prompted = FakeInner(f"{SECRET} {SECRET} và Redis")
    d = _dual(plain, prompted)
    await _run(d)
    await _run(_dual(FakeInner(SECRET), FakeInner(exc=ValueError(SECRET))))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "stt dual:" in text
    assert SECRET not in text and PROMPT not in text and "Redis" not in text and "FastAPI" not in text
    line = next(r.getMessage() for r in caplog.records if "stt dual:" in r.getMessage())
    assert line.startswith("stt dual: chose ") and " ms, plain " in line and line.endswith(" ms")


async def test_aclose_closes_both():
    plain, prompted = FakeInner(), FakeInner()
    await DualPromptSTT(plain, prompted).aclose()
    assert plain.closed and prompted.closed
