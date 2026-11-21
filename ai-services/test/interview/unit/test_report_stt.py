"""ReportTranscriber: each committed turn's audio goes to AssemblyAI in the background, its text comes back as one
``transcript_revised``; the drain at leave is bounded. Plus the turn refs and the revision sender.

Fakes only (no network): a scripted client stands in for ``AssemblyAIClient``, a list for the driver's send.
"""

import asyncio
import fcntl
import json
import logging
import re
import threading

import httpx
import pytest
from livekit import rtc

from app.agents.interview.voice import report_stt as rs
from app.agents.interview.voice.report_stt import ReportTranscriber, TurnRefs, build_report_stt, quiet_send
from app.contracts.transcript import PART_REF_PATTERN
from app.infra.stt.assemblyai import AssemblyAIClient, ReportSttError
from app.infra.stt.pending_deletes import PendingDeletes
from test.interview.unit.test_assemblyai_client import Aai

LOGGER = "interview-agent"
SECRET = "noi dung bi mat cua ung vien"  # the candidate's words: never in a log line


def _frame(seconds: float = 0.5, rate: int = 16000) -> rtc.AudioFrame:
    n = round(rate * seconds)
    return rtc.AudioFrame(data=bytes(n * 2), sample_rate=rate, num_channels=1, samples_per_channel=n)


FRAMES = [_frame()]  # one segment's audio: the agent's turn


class FakeClient:
    """``transcribe`` answers ``text`` (or raises ``error``); ``gate`` holds every call open; ``running`` counts the
    calls in progress, ``peak`` the most at once. ``left``: the ids it says AssemblyAI still holds at ``stop``;
    ``deletes`` answers the sweep's DELETEs (id -> True / False, default True)."""

    def __init__(self, text: str = SECRET, *, error: BaseException | None = None,
                 gate: asyncio.Event | None = None) -> None:
        self.text, self.error, self.gate = text, error, gate
        self.calls: list[tuple[bytes, list[str], str]] = []
        self.running = self.peak = 0
        self.closed = False
        self.left: list[str] = []
        self.deletes: dict[str, bool] = {}
        self.deleted: list[str] = []
        self.waits: list[float] = []
        self.stopped = False

    async def delete(self, transcript_id: str) -> bool:
        self.deleted.append(transcript_id)
        return self.deletes.get(transcript_id, True)

    async def wait_cleanups(self, timeout_s: float) -> None:
        self.waits.append(timeout_s)

    def stop(self) -> list[str]:
        self.stopped = True
        return list(self.left)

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
    assert rt.submit("job1-t1", FRAMES) is None  # never waits, returns nothing
    assert sent.events == []  # nothing has run yet: the commit path saw no work
    await _settle(rt)
    assert sent.events == [{"type": "transcript_revised", "ref": "job1-t1", "text": SECRET}]
    ((audio, terms, language),) = client.calls
    assert audio.startswith(b"OggS") and terms == [] and language == "vi"  # the turn's audio, as ogg/opus
    ok = [line for line in _lines(caplog) if line.startswith("report stt: ok ")]
    assert len(ok) == 1 and re.fullmatch(r"report stt: ok \d+ ms, \d+ KB", ok[0])
    _no_words(caplog)


@pytest.mark.parametrize("text, reason", [("", "empty"), ("   ", "empty"),
                                          ("Hãy đăng ký kênh để ủng hộ mình nhé!", "hallucination"),
                                          ("a" * 4001, "too_long")])
async def test_empty_or_hallucinated_text_sends_nothing(text, reason, caplog):
    sent = Sent()
    rt = ReportTranscriber(FakeClient(text), sent)
    rt.submit("job1-t1", FRAMES)
    await _settle(rt)
    assert sent.events == []
    assert f"report stt: skipped ({reason})" in _lines(caplog)


async def test_a_text_of_exactly_the_cap_is_sent():
    sent = Sent()
    rt = ReportTranscriber(FakeClient("a" * 4000), sent)
    rt.submit("job1-t1", FRAMES)
    await _settle(rt)
    assert len(sent.events) == 1 and len(sent.events[0]["text"]) == 4000


@pytest.mark.parametrize("error, code", [(ReportSttError("rate_limited"), "rate_limited"),
                                         (ReportSttError("http_401"), "http_401"),
                                         (ReportSttError("timeout"), "timeout"),
                                         (RuntimeError(SECRET), "RuntimeError")])
async def test_client_error_sends_nothing_and_does_not_raise(error, code, caplog):
    sent = Sent()
    rt = ReportTranscriber(FakeClient(error=error), sent)
    rt.submit("job1-t1", FRAMES)
    await _settle(rt)
    assert sent.events == []
    assert f"report stt: failed ({code})" in _lines(caplog)
    _no_words(caplog)


async def test_a_failed_or_refused_send_is_logged_and_does_not_raise(caplog):
    rt = ReportTranscriber(FakeClient(), Sent(reply=False))
    rt.submit("job1-t1", FRAMES)
    await _settle(rt)
    assert "report stt: revision not sent" in _lines(caplog)

    async def boom(event):
        raise RuntimeError(SECRET)

    rt = ReportTranscriber(FakeClient(), boom)
    rt.submit("job1-t2", FRAMES)
    await _settle(rt)
    assert "report stt: revision not sent (RuntimeError)" in _lines(caplog)

    rt = ReportTranscriber(FakeClient(), Sent(reply={"state": "evaluating", "rejected": "transcript_revised"}))
    rt.submit("job1-t3", FRAMES)
    await _settle(rt)
    assert "report stt: revision rejected" in _lines(caplog)
    _no_words(caplog)


async def test_at_most_two_in_flight():
    gate = asyncio.Event()
    client, sent = FakeClient(gate=gate), Sent()
    rt = ReportTranscriber(client, sent)
    for n in range(5):
        rt.submit(f"job1-t{n + 1}", FRAMES)
    await asyncio.sleep(0.05)
    assert client.running == 2 and len(client.calls) == 2  # the other three wait their turn
    gate.set()
    await _settle(rt)
    assert client.peak == 2 and len(client.calls) == 5
    # two requests in flight finish in any order (each turn's audio is encoded in its own thread first)
    assert sorted(e["ref"] for e in sent.events) == [f"job1-t{n + 1}" for n in range(5)]


async def test_drain_waits_then_cancels_after_timeout(caplog):
    client, sent = FakeClient(gate=asyncio.Event()), Sent()  # AssemblyAI never answers
    rt = ReportTranscriber(client, sent)
    rt.submit("job1-t1", FRAMES)
    rt.submit("job1-t2", FRAMES)
    rt.submit("job1-t3", FRAMES)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await asyncio.wait_for(rt.drain(0.1), 1.0)
    assert 0.09 <= loop.time() - started < 0.5
    assert _lines(caplog)[-1] == "report stt: drain 0/3"
    await asyncio.sleep(0.01)
    assert client.running == 0 and sent.events == []  # cancelled: nothing more is sent
    rt.submit("job1-t4", FRAMES)  # after the drain nothing new starts
    assert "report stt: skipped (closed)" in _lines(caplog)
    await rt.aclose()
    assert client.closed

    # what finishes inside the bound is sent and counted
    caplog.clear()
    client, sent = FakeClient(), Sent()
    rt = ReportTranscriber(client, sent)
    rt.submit("job1-t1", FRAMES)
    rt.submit("job1-t2", FRAMES)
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
    rt.submit("job1-t1", FRAMES)
    await asyncio.sleep(0.01)
    await asyncio.wait_for(rt.aclose(), 2.0)
    assert client.running == 0 and client.closed


async def test_keyterms_passed_to_client():
    client = FakeClient()
    rt = ReportTranscriber(client, Sent())
    rt.set_keyterms(["FastAPI", "Redis"])
    rt.submit("job1-t1", FRAMES)
    await _settle(rt)
    rt2 = ReportTranscriber(client, Sent())
    terms = ["PostgreSQL"]
    rt2.set_keyterms(terms)
    terms.append("later")  # the caller's list is copied
    rt2.submit("job1-t2", FRAMES)
    await _settle(rt2)
    assert [c[1] for c in client.calls] == [["FastAPI", "Redis"], ["PostgreSQL"]]


async def test_submit_never_raises(monkeypatch, caplog):
    rt = ReportTranscriber(FakeClient(), Sent())

    def broken(coro):
        coro.close()
        raise RuntimeError("no loop")

    monkeypatch.setattr(rt, "_spawn", broken)
    assert rt.submit("job1-t1", FRAMES) is None
    assert "report stt: skipped (RuntimeError)" in _lines(caplog)



async def test_submit_frames_encoded_off_loop_and_uploaded(monkeypatch):
    """The turn's frames are joined and encoded in a thread, inside the turn's task: the upload gets one ogg/opus."""
    seen: list[bool] = []
    real = rs.join_turn_audio

    def join(frames):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(frames)

    monkeypatch.setattr(rs, "join_turn_audio", join)
    client, sent = FakeClient(), Sent()
    rt = ReportTranscriber(client, sent)
    rt.submit("job1-t1", [_frame(1.0, 24000), _frame(1.0, 24000)])
    assert seen == []  # nothing encoded in submit (the commit path)
    await _settle(rt)
    assert seen == [False]  # off the event loop's thread
    assert client.calls[0][0].startswith(b"OggS") and len(sent.events) == 1


async def test_encode_error_costs_only_that_turn(monkeypatch, caplog):
    real = rs.join_turn_audio

    def join(frames):
        if frames == ["bad"]:
            raise ValueError(SECRET)
        return real(frames)

    monkeypatch.setattr(rs, "join_turn_audio", join)
    client, sent = FakeClient(), Sent()
    rt = ReportTranscriber(client, sent)
    rt.submit("job1-t1", ["bad"])
    rt.submit("job1-t2", FRAMES)
    await _settle(rt)
    assert [e["ref"] for e in sent.events] == ["job1-t2"] and len(client.calls) == 1
    assert "report stt: failed (ValueError)" in _lines(caplog)
    _no_words(caplog)


async def test_drain_covers_turn_still_encoding(monkeypatch, caplog):
    encoding, release = threading.Event(), threading.Event()
    real = rs.join_turn_audio

    def slow_join(frames):
        encoding.set()
        release.wait(2.0)
        return real(frames)

    monkeypatch.setattr(rs, "join_turn_audio", slow_join)
    sent = Sent()
    rt = ReportTranscriber(FakeClient(), sent)
    rt.submit("job1-t1", FRAMES)
    await asyncio.wait_for(asyncio.to_thread(encoding.wait, 2.0), 2.0)
    drain = asyncio.create_task(rt.drain(2.0))
    await asyncio.sleep(0.05)
    assert not drain.done()  # the drain waits for the turn still encoding
    release.set()
    await asyncio.wait_for(drain, 3.0)
    assert len(sent.events) == 1 and _lines(caplog)[-1] == "report stt: drain 1/1"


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
def on(monkeypatch, tmp_path):
    monkeypatch.setattr(rs.settings, "stt_report_pending_path", str(tmp_path / "pending.jsonl"))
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


# ---------- AssemblyAI's copy at the end: cleanup window, pending-delete file, sweep ----------

def _pending(tmp_path, **kw) -> PendingDeletes:
    return PendingDeletes(tmp_path / "pending.jsonl", **kw)


def _file_ids(tmp_path) -> list[str]:
    path = tmp_path / "pending.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["id"] for line in path.read_text().splitlines()]


async def test_close_saves_the_ids_left_to_the_pending_file(tmp_path, caplog):
    client = FakeClient()
    client.left = ["tr1", "tr2"]
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))
    await rt.aclose()
    assert client.stopped and client.closed
    assert (tmp_path / "pending.jsonl").read_text() == '{"id": "tr1"}\n{"id": "tr2"}\n'  # ids, nothing else
    assert _lines(caplog) == ["report stt: pending delete saved 2"]
    await rt.aclose()  # a second close does nothing more
    assert _file_ids(tmp_path) == ["tr1", "tr2"]


async def test_close_with_nothing_left_writes_nothing(tmp_path, caplog):
    rt = ReportTranscriber(FakeClient(), Sent(), pending=_pending(tmp_path))
    await rt.aclose()
    assert not (tmp_path / "pending.jsonl").exists() and _lines(caplog) == []


async def test_ids_left_without_a_file_or_with_a_locked_one_are_counted(tmp_path, caplog):
    client = FakeClient()
    client.left = ["tr1", "tr2"]
    await ReportTranscriber(client, Sent()).aclose()
    assert _lines(caplog) == ["report stt: pending delete not saved 2 (no_file)"]
    caplog.clear()
    path = tmp_path / "pending.jsonl"
    path.write_text("")
    with open(path, "a") as other:
        fcntl.flock(other.fileno(), fcntl.LOCK_EX)
        await ReportTranscriber(client, Sent(), pending=_pending(tmp_path, lock_wait_s=0.05)).aclose()
    assert _lines(caplog) == ["report stt: pending delete not saved 2 (TimeoutError)"]
    assert client.closed


async def test_cleanup_window_after_a_drain(monkeypatch):
    now = [100.0]
    client = FakeClient()
    rt = ReportTranscriber(client, Sent(), clock=lambda: now[0])
    await rt.drain(4.0)
    now[0] += 6.0  # the background wait of the leave
    await rt.aclose()
    assert client.waits == [pytest.approx(rs.REPORT_CLEANUP_UNTIL_S - 6.0)]
    # past the window: no wait at all
    client = FakeClient()
    rt = ReportTranscriber(client, Sent(), clock=lambda: now[0])
    await rt.drain(4.0)
    now[0] += 60.0
    await rt.aclose()
    assert client.waits == [0.0]
    # no drain before (the job failed): the short close wait
    client = FakeClient()
    await ReportTranscriber(client, Sent()).aclose()
    assert client.waits == [rs.REPORT_CLOSE_WAIT_S]


async def test_close_while_the_job_is_cancelled_saves_at_once_and_goes_on(tmp_path):
    """LiveKit's 15 s ran out: the entrypoint is cancelled. The close does not wait for the cleanups, saves the ids
    left, and the cancellation goes on."""
    class SlowCleanups(FakeClient):
        async def wait_cleanups(self, timeout_s: float) -> None:
            self.waits.append(timeout_s)
            await asyncio.sleep(timeout_s)

    client = SlowCleanups()
    client.left = ["tr7"]
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))
    await rt.drain(0.0)
    started = asyncio.get_running_loop().time()
    task = asyncio.create_task(rt.aclose())
    await asyncio.sleep(0.05)  # waiting for the cleanups (up to REPORT_CLEANUP_UNTIL_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert asyncio.get_running_loop().time() - started < 1.0
    assert _file_ids(tmp_path) == ["tr7"] and client.closed

    # cancelled before the close even began: no wait at all
    client = SlowCleanups()
    client.left = ["tr8"]
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))

    async def cancelled_then_close() -> None:
        try:
            await asyncio.sleep(10)
        finally:
            await rt.aclose()

    task = asyncio.create_task(cancelled_then_close())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.waits == [0.0] and _file_ids(tmp_path) == ["tr7", "tr8"]


async def test_drain_cancels_the_request_cleanup_deletes_and_no_revision_is_sent(tmp_path, caplog):
    """The real client on a stateful fake AssemblyAI: a request cancelled by the drain while processing sends no
    revision; its cleanup keeps polling past the drain (which does not wait for it) and deletes once final."""
    caplog.set_level(logging.INFO, logger="app.infra.stt.assemblyai")
    aai = Aai()
    client = AssemblyAIClient("key", poll_s=0.005, transport=httpx.MockTransport(aai))
    sent = Sent()
    rt = ReportTranscriber(client, sent, pending=_pending(tmp_path))
    rt.submit("job1-t1", FRAMES)
    while not aai.status:
        await asyncio.sleep(0.005)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await rt.drain(0.05)
    assert loop.time() - started < 0.3  # the drain's own bound: the cleanup is not waited for
    assert _lines(caplog)[-1] == "report stt: drain 0/1"
    assert aai.deletes() == [] and client.undeleted() == ["tr1"]  # still processing: no DELETE (it would be a 400)
    aai.finish("tr1")
    await rt.aclose()  # the window lets the cleanup finish
    assert aai.deletes() == ["/v2/transcript/tr1"] and aai.status == {}
    assert sent.events == []  # no revision from a cancelled request
    assert "report stt: cleanup (deleted)" in _lines(caplog)
    assert _file_ids(tmp_path) == []
    _no_words(caplog)


async def test_a_cleanup_unfinished_at_close_goes_to_the_pending_file(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(rs, "REPORT_CLEANUP_UNTIL_S", 0.1)
    aai = Aai()
    client = AssemblyAIClient("key", poll_s=0.005, transport=httpx.MockTransport(aai))
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))
    rt.submit("job1-t1", FRAMES)
    while not aai.status:
        await asyncio.sleep(0.005)
    await rt.drain(0.0)
    await asyncio.wait_for(rt.aclose(), 2.0)  # AssemblyAI never finishes: bounded by the window
    assert _file_ids(tmp_path) == ["tr1"] and aai.deletes() == []
    assert "report stt: pending delete saved 1" in _lines(caplog)


async def test_sweep_deletes_the_recorded_ids_and_keeps_the_failures(tmp_path, caplog):
    _pending(tmp_path).add(["a1", "b2", "c3", "d4"])
    client = FakeClient()
    client.deletes = {"b2": False}
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))
    assert rt.start_sweep() is None  # never awaited by the session start
    await asyncio.wait_for(rt._sweep, 2.0)
    assert client.deleted == ["a1", "b2", "c3", "d4"]  # only what the file recorded
    assert _file_ids(tmp_path) == ["b2"]
    assert "report stt: sweep 3/4" in _lines(caplog)
    await rt.aclose()
    assert _file_ids(tmp_path) == ["b2"]  # not saved twice


async def test_sweep_with_the_real_client_treats_400_404_on_a_gone_id_as_done(tmp_path, caplog):
    aai = Aai()
    aai.status.update({"done1": "completed", "proc1": "processing", "err1": "completed"})
    inner = aai.__call__

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE" and request.url.path.endswith("/err1"):
            return httpx.Response(500)
        if request.url.path.endswith("/gone404"):
            return httpx.Response(404)
        return await inner(request)

    _pending(tmp_path).add(["done1", "gone1", "gone404", "proc1", "err1"])
    rt = ReportTranscriber(AssemblyAIClient("key", transport=httpx.MockTransport(handler)), Sent(),
                           pending=_pending(tmp_path))
    rt.start_sweep()
    await asyncio.wait_for(rt._sweep, 2.0)
    assert _file_ids(tmp_path) == ["proc1", "err1"]  # still processing (a 400 that deletes nothing), refused
    assert "report stt: sweep 3/5" in _lines(caplog)
    assert aai.status == {"proc1": "processing", "err1": "completed"}
    await rt.aclose()


async def test_two_sweeps_at_once_lose_no_id(tmp_path):
    ids = [f"id{n}" for n in range(30)]
    _pending(tmp_path).add(ids)
    clients, sweeps = [], []
    class Slow(FakeClient):
        async def delete(self, transcript_id: str) -> bool:
            await asyncio.sleep(0.001)  # the two sweeps interleave
            return await super().delete(transcript_id)

    for _ in range(2):
        client = Slow()
        client.deletes = {i: False for i in ids[::3]}  # every third one is refused
        clients.append(client)
        sweeps.append(ReportTranscriber(client, Sent(), pending=_pending(tmp_path)))
    for rt in sweeps:
        rt.start_sweep()
    await asyncio.wait_for(asyncio.gather(*(rt._sweep for rt in sweeps)), 5.0)
    tried = clients[0].deleted + clients[1].deleted
    assert set(tried) == set(ids)  # a refused id added back may be claimed again by the later sweep: never lost
    assert all(tried.count(i) == 1 for i in ids if i not in ids[::3])  # a deleted one is never tried twice
    assert sorted(_file_ids(tmp_path)) == sorted(ids[::3])  # the refused ones, once each
    for rt in sweeps:
        await rt.aclose()
    assert sorted(_file_ids(tmp_path)) == sorted(ids[::3])


async def test_a_sweep_cut_short_by_the_close_saves_what_it_claimed(tmp_path):
    _pending(tmp_path).add(["a1", "b2", "c3"])

    class Slow(FakeClient):
        async def delete(self, transcript_id: str) -> bool:
            self.deleted.append(transcript_id)
            if transcript_id == "b2":
                await asyncio.Event().wait()  # hangs
            return True

    client = Slow()
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))
    rt.start_sweep()
    while client.deleted != ["a1", "b2"]:
        await asyncio.sleep(0.005)
    assert _file_ids(tmp_path) == []  # claimed: out of the file while the sweep runs
    await asyncio.wait_for(rt.aclose(), 3.0)
    assert _file_ids(tmp_path) == ["b2", "c3"]  # a1 was deleted; the rest go back


async def test_a_claim_still_in_its_thread_at_close_is_not_lost(tmp_path, monkeypatch):
    _pending(tmp_path).add(["a1", "b2"])
    started, release = threading.Event(), threading.Event()
    real_claim = PendingDeletes.claim

    def slow_claim(self, limit=200):
        started.set()
        release.wait(5)
        return real_claim(self, limit)

    monkeypatch.setattr(PendingDeletes, "claim", slow_claim)
    client = FakeClient()
    rt = ReportTranscriber(client, Sent(), pending=_pending(tmp_path))
    rt.start_sweep()
    await asyncio.to_thread(started.wait, 5)
    closing = asyncio.create_task(rt.aclose())  # the sweep is cancelled while its claim runs
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.wait_for(closing, 3.0)
    assert sorted(_file_ids(tmp_path)) == ["a1", "b2"] and client.deleted == []


async def test_build_starts_the_sweep_in_the_background(monkeypatch, on, tmp_path):
    PendingDeletes(tmp_path / "pending.jsonl").add(["old1"])
    deleted: list[str] = []

    class Client(FakeClient):
        def __init__(self, key: str) -> None:
            super().__init__()

        async def delete(self, transcript_id: str) -> bool:
            deleted.append(transcript_id)
            return True

    monkeypatch.setattr(rs, "AssemblyAIClient", Client)
    rt = build_report_stt("vi", "ai", Sent())
    await asyncio.wait_for(rt._sweep, 2.0)
    assert deleted == ["old1"] and _file_ids(tmp_path) == []
    await rt.aclose()
    # no path: no file, no sweep
    monkeypatch.setattr(rs.settings, "stt_report_pending_path", " ")
    rt = build_report_stt("vi", "ai", Sent())
    assert rt._pending is None and rt._sweep is None
    await rt.aclose()
