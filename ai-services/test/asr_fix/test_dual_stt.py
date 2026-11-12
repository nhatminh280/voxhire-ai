"""Lớp 1 trong worker: STT gọi hai lần song song (có / không prompt) + chặn câu hỏng. Không có mạng."""
import asyncio
import logging
import time
from types import SimpleNamespace

import pytest
from livekit import rtc
from livekit.agents import stt
from livekit.plugins import openai as lk_openai

from app.agents.interview.stt_probe import ProbedSTT
from app.asr_fix import dual_stt
from app.asr_fix.dual_stt import DualPromptSTT, guard_broken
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


def _dual(plain: FakeInner, prompted: FakeInner, **kw) -> DualPromptSTT:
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
    ok = "em dùng FastAPI và Redis cho dự án đó"  # 8 chữ: 0,8 * 10 = 8, không ngắn hơn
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


def test_guard_ratio_is_the_measured_value():
    assert dual_stt.GUARD_RATIO == 0.8 and dual_stt.PLAIN_WAIT_S == 0.6 and dual_stt.PROMPTED_WAIT_S == 0.6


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

async def test_late_plain_and_late_prompted_bounds(caplog):
    # prompted xong trước, plain quá muộn: dùng prompted sau PLAIN_WAIT_S
    plain, prompted = FakeInner(PLAIN_TEXT, delay=1.0), FakeInner(PROMPTED_TEXT, delay=0.05)
    d = _dual(plain, prompted, plain_wait_s=0.2, prompted_wait_s=0.2)
    t0 = time.perf_counter()
    assert await _run(d) == PROMPTED_TEXT
    assert time.perf_counter() - t0 < 0.05 + 0.2 + 0.15
    assert plain.cancelled
    assert any("chose prompted (plain_late)" in r.getMessage() for r in caplog.records)
    # plain xong trước, prompted quá muộn: dùng plain sau PROMPTED_WAIT_S
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.05), FakeInner(PROMPTED_TEXT, delay=1.0)
    d = _dual(plain, prompted, plain_wait_s=0.2, prompted_wait_s=0.2)
    t0 = time.perf_counter()
    assert await _run(d) == PLAIN_TEXT
    assert time.perf_counter() - t0 < 0.05 + 0.2 + 0.15
    assert prompted.cancelled
    assert any("chose plain (prompted_late)" in r.getMessage() for r in caplog.records)


async def test_other_request_inside_the_wait_is_used():
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.15), FakeInner("em dùng", delay=0.02)  # prompted ngắn
    d = _dual(plain, prompted, plain_wait_s=0.5)
    t0 = time.perf_counter()
    assert await _run(d) == PLAIN_TEXT  # plain về trong hạn nên kiểm độ dài chạy được
    assert time.perf_counter() - t0 < 0.15 + 0.15


async def test_late_plain_with_an_echoing_prompted_waits_for_plain(caplog):
    echo = "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."
    plain, prompted = FakeInner(PLAIN_TEXT, delay=0.3), FakeInner(echo, delay=0.01)
    d = _dual(plain, prompted, plain_wait_s=0.05)
    assert await _run(d) == PLAIN_TEXT  # tiếng vọng thì không dùng được dù plain muộn
    assert not plain.cancelled
    assert any("chose plain (echo)" in r.getMessage() for r in caplog.records)


async def test_late_plain_failing_after_an_echo_keeps_the_segment():
    echo = "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."
    plain, prompted = FakeInner(exc=ValueError("x"), delay=0.15), FakeInner(echo, delay=0.01)
    d = _dual(plain, prompted, plain_wait_s=0.05)
    assert await _run(d) == echo  # không còn gì khác: không mất đoạn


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
    task = asyncio.create_task(_dual(plain, prompted, plain_wait_s=3).recognize(_audio()))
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
