"""ReportTranscriber: each committed turn's audio goes to AssemblyAI in the background, its text comes back as one
``transcript_revised``; the drain at leave is bounded. Plus the turn refs and the revision sender.

Fakes only (no network): a scripted client stands in for ``AssemblyAIClient``, a list for the driver's send.
"""

import asyncio
import logging

import pytest

from app.agents.interview.voice import report_stt as rs
from app.agents.interview.voice.report_stt import ReportTranscriber, TurnRefs, build_report_stt, quiet_send
from app.contracts.transcript import PART_REF_PATTERN
from app.infra.stt.assemblyai import ReportSttError

LOGGER = "interview-agent"
SECRET = "noi dung bi mat cua ung vien"  # the candidate's words: never in a log line
OGG = b"OggS" + bytes(2044)  # 2 KB


class FakeClient:
    """``transcribe`` answers ``text`` (or raises ``error``); ``gate`` holds every call open; ``running`` counts the
    calls in progress, ``peak`` the most at once."""

    def __init__(self, text: str = SECRET, *, error: BaseException | None = None,
                 gate: asyncio.Event | None = None) -> None:
        self.text, self.error, self.gate = text, error, gate
        self.calls: list[tuple[bytes, list[str], str]] = []
        self.running = self.peak = 0
        self.closed = False

    async def transcribe(self, audio: bytes, keyterms: list[str], language: str = "vi") -> str:
        self.calls.append((audio, keyterms, language))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
            return self.text
        finally:
            self.running -= 1

    async def aclose(self) -> None:
        self.closed = True


class Sent:
    """The driver's send: records each event, answers ``reply``."""

    def __init__(self, reply: object = None) -> None:
        self.events: list[dict] = []
        self.reply = {"state": "in_qa", "actions": []} if reply is None else reply

    async def __call__(self, event: dict) -> object:
        self.events.append(event)
        return self.reply


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("report stt:")]


def _no_words(caplog) -> None:
    for record in caplog.records:
        assert SECRET not in record.getMessage()


async def _settle(rt: ReportTranscriber) -> None:
    await asyncio.wait_for(rt.drain(2.0), 3.0)


async def test_submit_sends_revision_with_ref(caplog):
    client, sent = FakeClient(f"  {SECRET} "), Sent()
    rt = ReportTranscriber(client, sent)
    assert rt.submit("job1-t1", OGG) is None  # never waits, returns nothing
    assert sent.events == []  # nothing has run yet: the commit path saw no work
    await _settle(rt)
    assert sent.events == [{"type": "transcript_revised", "ref": "job1-t1", "text": SECRET}]
    assert client.calls == [(OGG, [], "vi")]
    ok = [line for line in _lines(caplog) if line.startswith("report stt: ok ")]
    assert len(ok) == 1 and ok[0].endswith(" ms, 2 KB")
    _no_words(caplog)


@pytest.mark.parametrize("text, reason", [("", "empty"), ("   ", "empty"),
                                          ("Hãy đăng ký kênh để ủng hộ mình nhé!", "hallucination"),
                                          ("a" * 4001, "too_long")])
async def test_empty_or_hallucinated_text_sends_nothing(text, reason, caplog):
    sent = Sent()
    rt = ReportTranscriber(FakeClient(text), sent)
    rt.submit("job1-t1", OGG)
    await _settle(rt)
    assert sent.events == []
    assert f"report stt: skipped ({reason})" in _lines(caplog)


async def test_a_text_of_exactly_the_cap_is_sent():
    sent = Sent()
    rt = ReportTranscriber(FakeClient("a" * 4000), sent)
    rt.submit("job1-t1", OGG)
    await _settle(rt)
    assert len(sent.events) == 1 and len(sent.events[0]["text"]) == 4000


@pytest.mark.parametrize("error, code", [(ReportSttError("rate_limited"), "rate_limited"),
                                         (ReportSttError("http_401"), "http_401"),
                                         (ReportSttError("timeout"), "timeout"),
                                         (RuntimeError(SECRET), "RuntimeError")])
async def test_client_error_sends_nothing_and_does_not_raise(error, code, caplog):
    sent = Sent()
    rt = ReportTranscriber(FakeClient(error=error), sent)
    rt.submit("job1-t1", OGG)
    await _settle(rt)
    assert sent.events == []
    assert f"report stt: failed ({code})" in _lines(caplog)
    _no_words(caplog)


async def test_a_failed_or_refused_send_is_logged_and_does_not_raise(caplog):
    rt = ReportTranscriber(FakeClient(), Sent(reply=False))
    rt.submit("job1-t1", OGG)
    await _settle(rt)
    assert "report stt: revision not sent" in _lines(caplog)

    async def boom(event):
        raise RuntimeError(SECRET)

    rt = ReportTranscriber(FakeClient(), boom)
    rt.submit("job1-t2", OGG)
    await _settle(rt)
    assert "report stt: revision not sent (RuntimeError)" in _lines(caplog)

    rt = ReportTranscriber(FakeClient(), Sent(reply={"state": "evaluating", "rejected": "transcript_revised"}))
    rt.submit("job1-t3", OGG)
    await _settle(rt)
    assert "report stt: revision rejected" in _lines(caplog)
    _no_words(caplog)


async def test_at_most_two_in_flight():
    gate = asyncio.Event()
    client, sent = FakeClient(gate=gate), Sent()
    rt = ReportTranscriber(client, sent)
    for n in range(5):
        rt.submit(f"job1-t{n + 1}", OGG)
    await asyncio.sleep(0.05)
    assert client.running == 2 and len(client.calls) == 2  # the other three wait their turn
    gate.set()
    await _settle(rt)
    assert client.peak == 2 and len(client.calls) == 5
    assert [e["ref"] for e in sent.events] == [f"job1-t{n + 1}" for n in range(5)]


async def test_drain_waits_then_cancels_after_timeout(caplog):
    client, sent = FakeClient(gate=asyncio.Event()), Sent()  # AssemblyAI never answers
    rt = ReportTranscriber(client, sent)
    rt.submit("job1-t1", OGG)
    rt.submit("job1-t2", OGG)
    rt.submit("job1-t3", OGG)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await asyncio.wait_for(rt.drain(0.1), 1.0)
    assert 0.09 <= loop.time() - started < 0.5
    assert _lines(caplog)[-1] == "report stt: drain 0/3"
    await asyncio.sleep(0.01)
    assert client.running == 0 and sent.events == []  # cancelled: nothing more is sent
    rt.submit("job1-t4", OGG)  # after the drain nothing new starts
    assert "report stt: skipped (closed)" in _lines(caplog)
    await rt.aclose()
    assert client.closed

    # what finishes inside the bound is sent and counted
    caplog.clear()
    client, sent = FakeClient(), Sent()
    rt = ReportTranscriber(client, sent)
    rt.submit("job1-t1", OGG)
    rt.submit("job1-t2", OGG)
    await asyncio.wait_for(rt.drain(1.0), 2.0)
    assert len(sent.events) == 2 and _lines(caplog)[-1] == "report stt: drain 2/2"

    # nothing outstanding: the drain returns at once
    caplog.clear()
    rt = ReportTranscriber(FakeClient(), Sent())
    await asyncio.wait_for(rt.drain(5.0), 0.5)
    assert _lines(caplog) == ["report stt: drain 0/0"]


async def test_aclose_cancels_what_is_left_and_closes_the_client():
    client = FakeClient(gate=asyncio.Event())
    rt = ReportTranscriber(client, Sent())
    rt.submit("job1-t1", OGG)
    await asyncio.sleep(0.01)
    await asyncio.wait_for(rt.aclose(), 2.0)
    assert client.running == 0 and client.closed


async def test_keyterms_passed_to_client():
    client = FakeClient()
    rt = ReportTranscriber(client, Sent())
    rt.set_keyterms(["FastAPI", "Redis"])
    rt.submit("job1-t1", OGG)
    await _settle(rt)
    rt2 = ReportTranscriber(client, Sent())
    terms = ["PostgreSQL"]
    rt2.set_keyterms(terms)
    terms.append("later")  # the caller's list is copied
    rt2.submit("job1-t2", OGG)
    await _settle(rt2)
    assert [c[1] for c in client.calls] == [["FastAPI", "Redis"], ["PostgreSQL"]]


async def test_submit_never_raises(monkeypatch, caplog):
    rt = ReportTranscriber(FakeClient(), Sent())

    def broken(coro):
        coro.close()
        raise RuntimeError("no loop")

    monkeypatch.setattr(rt, "_spawn", broken)
    assert rt.submit("job1-t1", OGG) is None
    assert "report stt: skipped (RuntimeError)" in _lines(caplog)


# ---------- refs ----------

def test_refs_are_job_scoped_and_match_the_contract():
    import re

    a, b = TurnRefs("AJ_abc123"), TurnRefs("AJ_def456")
    refs_a = [a.next() for _ in range(3)]
    refs_b = [b.next() for _ in range(3)]
    assert refs_a == ["AJ_abc123-t1", "AJ_abc123-t2", "AJ_abc123-t3"]
    assert not set(refs_a) & set(refs_b)  # a redispatched job restarts its counter, never its prefix
    odd = TurnRefs("job/with spaces?" + "x" * 200)
    ref = odd.next()
    assert re.match(PART_REF_PATTERN, ref) and ref.endswith("-t1")
    big = TurnRefs("y" * 200)
    big._n = 10 ** 12
    assert re.match(PART_REF_PATTERN, big.next())  # still inside 80 chars
    assert TurnRefs("").next() == "job-t1"


# ---------- the revision sender ----------

async def test_quiet_send_waits_while_the_candidate_is_busy(monkeypatch):
    monkeypatch.setattr(rs, "QUIET_POLL_S", 0.01)
    sent, busy, ended = Sent(), [True], [False]
    send = quiet_send(sent, busy=lambda: busy[0], ended=lambda: ended[0])
    task = asyncio.create_task(send({"type": "transcript_revised"}))
    await asyncio.sleep(0.05)
    assert sent.events == []  # never in the way of a turn about to commit
    busy[0] = False
    assert await asyncio.wait_for(task, 1.0) == sent.reply
    assert len(sent.events) == 1

    # the session is over: no candidate turn can come any more, the revision goes at once
    busy[0], ended[0] = True, True
    await asyncio.wait_for(send({"type": "transcript_revised"}), 0.5)
    assert len(sent.events) == 2

    # a hook that breaks counts as quiet
    def boom():
        raise RuntimeError("x")

    send = quiet_send(sent, busy=boom, ended=lambda: False)
    await asyncio.wait_for(send({"type": "transcript_revised"}), 0.5)
    assert len(sent.events) == 3


# ---------- when it is on ----------

@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(rs.settings, "stt_report_batch", True)
    monkeypatch.setattr(rs.settings, "assemblyai_api_key", "k")
    monkeypatch.setattr(rs.settings, "stt_whole_turn", True)


async def test_disabled_when_flag_off_or_no_key_or_not_ai_or_not_vi(monkeypatch, on, caplog):
    rt = build_report_stt("vi", "ai", Sent())
    assert isinstance(rt, ReportTranscriber)
    await rt.aclose()
    assert "report stt: on" in _lines(caplog)
    rt = build_report_stt(" VI ", "ai", Sent())
    assert rt is not None
    await rt.aclose()
    for language, mode, reason in [("en", "ai", "not_vi"), (None, "ai", "not_vi"), ("vi-VN", "ai", "not_vi"),
                                   ("vi", "quan_sat", "not_ai"), ("vi", None, "not_ai")]:
        caplog.clear()
        assert build_report_stt(language, mode, Sent()) is None
        assert _lines(caplog) == [f"report stt: off ({reason})"]
    monkeypatch.setattr(rs.settings, "assemblyai_api_key", "  ")
    caplog.clear()
    assert build_report_stt("vi", "ai", Sent()) is None
    assert _lines(caplog) == ["report stt: off (no_key)"]
    monkeypatch.setattr(rs.settings, "assemblyai_api_key", "k")
    monkeypatch.setattr(rs.settings, "stt_whole_turn", False)  # no turn audio to send
    caplog.clear()
    assert build_report_stt("vi", "ai", Sent()) is None
    assert _lines(caplog) == ["report stt: off (no_turn_audio)"]
    # the flag off (the default): nothing built, nothing logged, exactly as before
    monkeypatch.setattr(rs.settings, "stt_whole_turn", True)
    monkeypatch.setattr(rs.settings, "stt_report_batch", False)
    caplog.clear()
    assert build_report_stt("vi", "ai", Sent()) is None
    assert _lines(caplog) == []
