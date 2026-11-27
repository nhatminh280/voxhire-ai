"""v2 quan_sat (plan 2b, task 5): one STT stream per speaker, interviewer presence, throttled ``worker_degraded``.
Fakes only: no LiveKit, no network, no STT."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from livekit import rtc
from livekit.agents.stt import SpeechEventType

from app.agents.interview.v2 import speakers_v2
from app.agents.interview.v2.speakers_v2 import (
    DegradedReporter,
    Speaker,
    SpeakerTranscriber,
    wire_interviewer_presence,
)
from app.contracts import InterviewerJoined, InterviewerLeft, WorkerDegraded

SID = "s1"
MIC = rtc.TrackSource.SOURCE_MICROPHONE
CAM = rtc.TrackSource.SOURCE_CAMERA


async def _until(cond, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.005)


class _Room:
    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}
        self.remote_participants: dict = {}

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn
        return _decorator

    def emit(self, event: str, *args) -> None:
        for fn in list(self.handlers.get(event, [])):
            fn(*args)


def person(identity: str, name: str | None = "", tracks: tuple = ()):
    return SimpleNamespace(
        identity=identity, name=name,
        track_publications={t.sid: SimpleNamespace(source=t.source, track=t, subscribed=True) for t in tracks})


def track(sid: str, source=MIC):
    return SimpleNamespace(sid=sid, source=source)


def publication(t):
    return SimpleNamespace(source=t.source, track=t, subscribed=True)


class _Stream:
    """A fake STT stream: an async iterator fed with ``say`` / ``fail`` / ``finish``."""

    def __init__(self) -> None:
        self.q: asyncio.Queue = asyncio.Queue()
        self.frames: list = []
        self.ended = False
        self.closed = False

    def push_frame(self, frame) -> None:
        self.frames.append(frame)

    def end_input(self) -> None:
        self.ended = True
        if getattr(self, "tail", None):  # the buffered tail is committed by end_input
            self.say(self.tail)
        self.q.put_nowait(("end", None))

    async def aclose(self) -> None:
        self.closed = True

    def say(self, text: str, kind=SpeechEventType.FINAL_TRANSCRIPT) -> None:
        self.q.put_nowait(("ev", SimpleNamespace(type=kind, alternatives=[SimpleNamespace(text=text)])))

    def fail(self) -> None:
        self.q.put_nowait(("boom", None))

    def __aiter__(self):
        return self

    async def __anext__(self):
        kind, ev = await self.q.get()
        if kind == "end":
            raise StopAsyncIteration
        if kind == "boom":
            raise RuntimeError("secret speech text that must not be logged")
        return ev


class Rig:
    def __init__(self, existing: dict | None = None) -> None:
        self.room = _Room()
        self.room.remote_participants.update(existing or {})
        self.streams: list[_Stream] = []
        self.landed: list[tuple[Speaker, str]] = []
        self.failures: list[str] = []
        self.closed = asyncio.Event()
        self.frames_of: dict[str, list] = {}  # track sid -> frames its audio yields
        self.sleep = _Sleep()
        self.t = SpeakerTranscriber(self.room, SID, self._factory, self._on_final, self.closed, self.failures.append,
                                    sleep=self.sleep)

    def _factory(self):
        stream = _Stream()
        self.streams.append(stream)
        return stream

    async def _on_final(self, speaker: Speaker, text: str) -> None:
        self.landed.append((speaker, text))

    def subscribe(self, who, t) -> None:
        self.room.emit("track_subscribed", t, publication(t), who)


class _Audio:
    """A fake ``rtc.AudioStream``: yields the track's frames, then stays live until the track is gone or it is closed."""

    def __init__(self, t) -> None:
        self.t = t
        self.t.gone = getattr(t, "gone", None) or asyncio.Event()
        self.t.audio_closed = 0

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for frame in getattr(self.t, "frames", ()):
            yield SimpleNamespace(frame=frame)
        await self.t.gone.wait()  # a live mic: the audio goes on until the track is gone

    async def aclose(self) -> None:
        self.t.audio_closed += 1
        self.t.gone.set()


@pytest.fixture(autouse=True)
def _fake_audio(monkeypatch):
    monkeypatch.setattr(speakers_v2, "_audio_frames", _Audio)


class _Sleep:
    """A fake back-off sleep: records the delay and waits until the test releases it."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.waiting: list[asyncio.Future] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        fut = asyncio.get_running_loop().create_future()
        self.waiting.append(fut)
        await fut

    def release(self) -> None:
        self.waiting.pop(0).set_result(None)


@pytest.fixture
async def rigs():
    made: list[Rig] = []
    yield made
    for rig in made:
        rig.closed.set()
    await asyncio.sleep(0.02)


def rig(rigs, existing=None) -> Rig:
    r = Rig(existing)
    rigs.append(r)
    return r


# ---------- SpeakerTranscriber ----------

async def test_candidate_and_interviewer_get_their_own_streams_and_roles(rigs):
    r = rig(rigs)
    r.t.start()
    cand, iv = person("candidate-s1", "An"), person("iv-s1-1", "Ivy")
    t1, t2 = track("TR_c"), track("TR_i")
    t1.frames, t2.frames = ["c1", "c2"], ["i1"]
    r.subscribe(cand, t1)
    r.subscribe(iv, t2)
    await _until(lambda: len(r.streams) == 2 and [len(s.frames) for s in r.streams] == [2, 1])
    r.streams[1].say("hello from interviewer")
    r.streams[0].say("xin chao")
    await _until(lambda: len(r.landed) == 2)
    assert (Speaker("candidate", "candidate-s1", "An"), "xin chao") in r.landed
    assert (Speaker("interviewer", "iv-s1-1", "Ivy"), "hello from interviewer") in r.landed
    assert r.streams[0].frames == ["c1", "c2"] and r.streams[1].frames == ["i1"]
    assert r.failures == []


async def test_hr_who_publishes_a_mic_is_an_interviewer_with_the_livekit_name(rigs):
    r = rig(rigs)
    r.t.start()
    t = track("TR_h")
    r.subscribe(person("hr-s1-2", "Hana HR"), t)
    await _until(lambda: len(r.streams) == 1)
    r.streams[0].say("so tell me")
    await _until(lambda: r.landed)
    assert r.landed == [(Speaker("interviewer", "hr-s1-2", "Hana HR"), "so tell me")]


async def test_name_is_cut_to_200_and_missing_name_is_empty(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("iv-s1-1", "N" * 500), track("TR_a"))
    r.subscribe(person("iv-s1-2", None), track("TR_b"))
    await _until(lambda: len(r.streams) == 2)
    for s in r.streams:
        s.say("x")
    await _until(lambda: len(r.landed) == 2)
    names = {sp.identity: sp.name for sp, _ in r.landed}
    assert names == {"iv-s1-1": "N" * 200, "iv-s1-2": ""}


async def test_agent_and_strangers_are_not_transcribed(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("agent-s1"), track("TR_a"))
    r.subscribe(person("guest"), track("TR_g"))
    r.subscribe(person("candidate-s10", "Other session"), track("TR_o"))  # not this session's candidate
    r.subscribe(person("iv-s10-1", "Other session"), track("TR_p"))       # hyphen: s1 is not s10
    r.subscribe(person("candidate-s1"), track("TR_cam", source=CAM))      # a camera is not a mic
    await asyncio.sleep(0.05)
    assert r.streams == []


async def test_only_non_empty_finals_land(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("candidate-s1", "An"), track("TR_c"))
    await _until(lambda: r.streams)
    s = r.streams[0]
    s.say("partial words", kind=SpeechEventType.INTERIM_TRANSCRIPT)
    s.say("   ")
    s.say("")
    s.say("  real line  ")
    await _until(lambda: r.landed)
    await asyncio.sleep(0.03)
    assert [t for _, t in r.landed] == ["real line"]


async def test_same_track_is_wired_once_and_again_after_resubscribe(rigs):
    r = rig(rigs)
    r.t.start()
    who, t = person("candidate-s1", "An"), track("TR_c")
    r.subscribe(who, t)
    r.subscribe(who, t)  # the same sid again: nothing new
    await _until(lambda: r.streams)
    await asyncio.sleep(0.03)
    assert len(r.streams) == 1
    r.room.emit("track_unsubscribed", t, publication(t), who)
    r.subscribe(who, t)  # the subscription came back with the same sid
    await _until(lambda: len(r.streams) == 2)
    r.room.emit("track_unsubscribed", t, publication(t), who)
    r.subscribe(who, track("TR_new"))  # a new publication
    await _until(lambda: len(r.streams) == 3)


async def test_tracks_already_in_the_room_are_wired_at_start(rigs):
    t_c, t_i, t_cam = track("TR_c"), track("TR_i"), track("TR_x", source=CAM)
    r = rig(rigs, {"candidate-s1": person("candidate-s1", "An", (t_c, t_cam)), "iv-s1-1": person("iv-s1-1", "Ivy", (t_i,)),
                   "agent-s1": person("agent-s1", "AI", (track("TR_a"),))})
    r.t.start()
    await _until(lambda: len(r.streams) == 2)
    await asyncio.sleep(0.03)
    assert len(r.streams) == 2


async def test_end_input_when_the_audio_ends(rigs):
    r = rig(rigs)
    r.t.start()
    t = track("TR_c")
    t.frames, t.gone = ["f"], asyncio.Event()
    r.subscribe(person("candidate-s1", "An"), t)
    await _until(lambda: r.streams and r.streams[0].frames == ["f"])
    assert not r.streams[0].ended
    t.gone.set()
    await _until(lambda: r.streams[0].ended)


async def test_stream_failure_is_re_armed_after_5s_on_the_same_track_and_reported_once(rigs, caplog):
    caplog.set_level(logging.DEBUG)
    r = rig(rigs)
    r.t.start()
    t_c, t_i = track("TR_c"), track("TR_i")
    r.subscribe(person("candidate-s1", "An"), t_c)
    r.subscribe(person("iv-s1-1", "Ivy"), t_i)
    await _until(lambda: len(r.streams) == 2)
    r.streams[0].fail()
    await _until(lambda: r.failures and r.sleep.delays)
    assert r.streams[0].closed  # the dead STT stream is closed
    assert r.sleep.delays == [5.0] and len(r.streams) == 2  # not re-armed before the back-off is over
    r.streams[1].say("still here")  # the other speaker is untouched
    await _until(lambda: r.landed)
    r.sleep.release()
    await _until(lambda: len(r.streams) == 3)
    r.streams[2].say("back")
    await _until(lambda: len(r.landed) == 2)
    assert r.landed[1] == (Speaker("candidate", "candidate-s1", "An"), "back")
    assert r.failures == ["stt_stream_failed"]
    assert t_c.audio_closed == 0  # the same audio stream stays open across the re-arm
    assert "secret speech text" not in caplog.text and "Ivy" not in caplog.text


async def test_audio_during_the_back_off_is_dropped_and_resumes_on_the_new_stream(rigs):
    r = rig(rigs)
    r.t.start()
    t = track("TR_c")
    t.frames = ["a"]
    r.subscribe(person("candidate-s1", "An"), t)
    await _until(lambda: r.streams and r.streams[0].frames == ["a"])
    r.streams[0].fail()
    await _until(lambda: r.sleep.waiting)
    r.sleep.release()
    await _until(lambda: len(r.streams) == 2)
    assert r.streams[0].frames == ["a"]  # nothing was pushed into the dead stream


async def test_repeated_failures_back_off_5_10_20_60_and_report_once(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("candidate-s1", "An"), track("TR_c"))
    for n in range(5):
        await _until(lambda: len(r.streams) == n + 1)
        r.streams[n].fail()
        await _until(lambda: len(r.sleep.delays) == n + 1)
        r.sleep.release()
    assert r.sleep.delays == [5.0, 10.0, 20.0, 60.0, 60.0]
    assert r.failures == ["stt_stream_failed"]  # one outage: no flood of worker_degraded
    await _until(lambda: len(r.streams) == 6)


async def test_a_final_from_a_re_armed_stream_resets_the_back_off_and_the_outage(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("candidate-s1", "An"), track("TR_c"))
    await _until(lambda: r.streams)
    for n in range(2):
        r.streams[n].fail()
        await _until(lambda: len(r.sleep.delays) == n + 1)
        r.sleep.release()
        await _until(lambda: len(r.streams) == n + 2)
    r.streams[2].say("recovered")
    await _until(lambda: r.landed)
    r.streams[2].fail()
    await _until(lambda: len(r.sleep.delays) == 3)
    assert r.sleep.delays == [5.0, 10.0, 5.0]  # restarted from 5 s
    assert r.failures == ["stt_stream_failed", "stt_stream_failed"]  # a new outage is a new report


async def test_a_stream_that_ends_by_itself_while_the_mic_is_live_is_re_armed(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("candidate-s1", "An"), track("TR_c"))
    await _until(lambda: r.streams)
    r.streams[0].q.put_nowait(("end", None))
    await _until(lambda: r.sleep.waiting)
    r.sleep.release()
    await _until(lambda: len(r.streams) == 2)
    assert r.failures == ["stt_stream_failed"]


async def test_unsubscribe_while_waiting_stops_re_arming_and_closes_the_audio(rigs):
    r = rig(rigs)
    r.t.start()
    who, t = person("candidate-s1", "An"), track("TR_c")
    r.subscribe(who, t)
    await _until(lambda: r.streams)
    r.streams[0].fail()
    await _until(lambda: r.sleep.waiting)
    r.room.emit("track_unsubscribed", t, publication(t), who)
    await _until(lambda: t.audio_closed == 1)
    await asyncio.sleep(0.03)
    assert len(r.streams) == 1 and r.streams[0].closed


async def test_unsubscribe_of_a_live_track_closes_both_streams_and_the_tail_still_lands(rigs):
    r = rig(rigs)
    r.t.start()
    who, t = person("candidate-s1", "An"), track("TR_c")
    r.subscribe(who, t)
    await _until(lambda: r.streams)
    r.streams[0].tail = "the tail"
    r.room.emit("track_unsubscribed", t, publication(t), who)
    await _until(lambda: r.streams[0].ended)
    await _until(lambda: r.streams[0].closed and t.audio_closed == 1)
    assert [x for _, x in r.landed] == ["the tail"]
    await asyncio.sleep(0.03)
    assert len(r.streams) == 1 and r.sleep.delays == [] and r.failures == []


async def test_close_stops_re_arming_and_closes_every_stream(rigs):
    r = rig(rigs)
    r.t.start()
    t_c, t_i = track("TR_c"), track("TR_i")
    r.subscribe(person("candidate-s1", "An"), t_c)
    r.subscribe(person("iv-s1-1", "Ivy"), t_i)
    await _until(lambda: len(r.streams) == 2)
    r.streams[0].fail()
    await _until(lambda: r.sleep.waiting)
    r.closed.set()
    await _until(lambda: t_c.audio_closed == 1 and t_i.audio_closed == 1 and r.streams[1].closed)
    assert r.streams[0].closed
    await asyncio.sleep(0.03)
    assert len(r.streams) == 2


async def test_a_factory_that_raises_reports_once_retries_after_the_back_off_and_spares_other_tracks(rigs):
    r = rig(rigs)
    calls = {"n": 0}
    good = r._factory

    def factory():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("no stt")
        return good()

    r.t = SpeakerTranscriber(r.room, SID, factory, r._on_final, r.closed, r.failures.append, sleep=r.sleep)
    r.t.start()
    r.subscribe(person("candidate-s1"), track("TR_c"))
    r.subscribe(person("iv-s1-1"), track("TR_i"))
    await _until(lambda: r.streams)
    assert r.failures == ["stt_stream_failed"] and r.sleep.delays == [5.0]
    r.sleep.release()
    await _until(lambda: len(r.streams) == 2)
    assert r.failures == ["stt_stream_failed"]


async def test_a_failing_on_final_does_not_kill_the_stream(rigs):
    r = rig(rigs)
    seen: list[str] = []

    async def on_final(speaker, text):
        seen.append(text)
        if text == "one":
            raise RuntimeError("driver blew up")

    r.t = SpeakerTranscriber(r.room, SID, r._factory, on_final, r.closed, r.failures.append, sleep=r.sleep)
    r.t.start()
    r.subscribe(person("candidate-s1"), track("TR_c"))
    await _until(lambda: r.streams)
    r.streams[0].say("one")
    r.streams[0].say("two")
    await _until(lambda: seen == ["one", "two"])
    assert r.failures == []


async def test_nothing_lands_after_close(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("candidate-s1", "An"), track("TR_c"))
    await _until(lambda: r.streams)
    r.closed.set()
    r.streams[0].say("too late")
    r.subscribe(person("iv-s1-1", "Ivy"), track("TR_i"))  # nor does a new stream start
    await asyncio.sleep(0.05)
    assert r.landed == [] and len(r.streams) == 1



# ---------- other-voice tap (quan_sat) ----------

START, END = SpeechEventType.START_OF_SPEECH, SpeechEventType.END_OF_SPEECH


class _Tap:
    """Records every call it gets, in order; ``boom`` makes every call raise."""

    def __init__(self, boom: bool = False) -> None:
        self.calls: list[tuple] = []
        self.refs: list[tuple] = []  # (frame, source) of every ``agent_frame``
        self.boom = boom

    def _rec(self, name):
        def call(*args):
            self.calls.append((name, args[0] if name == "push" else None))
            if name == "agent_frame":
                self.refs.append(args)
            if self.boom:
                raise RuntimeError("tap bug")
        return call

    def __getattr__(self, name):
        if name in ("push", "speech_started", "speech_ended", "agent_frame"):
            return self._rec(name)
        raise AttributeError(name)

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


async def test_quan_sat_candidate_track_tapped(rigs):
    r = rig(rigs)
    tap = _Tap()
    r.t.set_voice_tap(tap)
    r.t.start()
    t = track("TR_c")
    t.frames = ["f1", "f2"]
    r.subscribe(person("candidate-s1", "An"), t)
    await _until(lambda: len(r.streams) == 1 and len(r.streams[0].frames) == 2)
    assert [c for c in tap.calls if c[0] == "push"] == [("push", "f1"), ("push", "f2")]  # every frame, by reference
    r.streams[0].say("", START)
    r.streams[0].say("", END)
    r.streams[0].say("xin chao")
    await _until(lambda: r.landed)
    assert [n for n in tap.names() if n != "push"] == ["speech_started", "speech_ended"]  # the VAD's segment
    assert r.landed[0][1] == "xin chao"  # the transcript is the same


async def test_quan_sat_interviewer_track_not_tapped(rigs):
    r = rig(rigs)
    tap = _Tap()
    r.t.set_voice_tap(tap)
    r.t.start()
    for sid, who in (("TR_i", "iv-s1-1"), ("TR_h", "hr-s1-1")):
        t = track(sid)
        t.frames = ["x1", "x2"]
        r.subscribe(person(who, "Ivy"), t)
    await _until(lambda: len(r.streams) == 2 and all(len(s.frames) == 2 for s in r.streams))
    for stream in r.streams:
        stream.say("", START)
        stream.say("", END)
        stream.say("hello")
    await _until(lambda: len(r.landed) == 2)
    r.streams[0].end_input()
    await asyncio.sleep(0.05)
    assert tap.calls == []  # neither their frames, nor their VAD events, nor the end of their stream


async def test_tap_set_after_the_start_sees_the_next_frames_and_the_stream_end_closes_a_segment(rigs):
    r = rig(rigs)
    r.t.start()  # no tap yet: the model is still loading
    t = track("TR_c")
    r.subscribe(person("candidate-s1", "An"), t)
    await _until(lambda: len(r.streams) == 1)
    tap = _Tap()
    r.t.set_voice_tap(tap)
    r.streams[0].say("", START)  # a segment open when the stream ends
    await _until(lambda: "speech_started" in tap.names())
    r.streams[0].end_input()
    await _until(lambda: "speech_ended" in tap.names())


async def test_a_failing_tap_changes_nothing_and_warns_once_per_call_name(rigs, caplog):
    r = rig(rigs)
    r.t.set_voice_tap(_Tap(boom=True))
    r.t.start()
    t = track("TR_c")
    t.frames = ["f1", "f2", "f3"]
    r.subscribe(person("candidate-s1", "An"), t)
    await _until(lambda: len(r.streams) == 1 and len(r.streams[0].frames) == 3)
    with caplog.at_level(logging.WARNING, logger="interview-agent"):
        for _ in range(3):
            r.streams[0].say("", START)
            r.streams[0].say("", END)
        r.streams[0].say("em chao")
        await _until(lambda: r.landed)
    assert r.streams[0].frames == ["f1", "f2", "f3"] and r.failures == []
    assert r.landed[0][1] == "em chao"
    warned = [x.getMessage() for x in caplog.records if "voice tap" in x.getMessage()]
    assert sorted(w.split()[2] for w in warned) == ["push", "speech_ended", "speech_started"]  # once per name
    assert all("RuntimeError" in w and "tap bug" not in w for w in warned)  # the type only


async def test_no_tap_is_the_same_as_before(rigs):
    r = rig(rigs)
    r.t.start()
    t = track("TR_c")
    t.frames = ["f1"]
    r.subscribe(person("candidate-s1", "An"), t)
    await _until(lambda: len(r.streams) == 1 and r.streams[0].frames == ["f1"])
    r.streams[0].say("", START)
    r.streams[0].say("", END)
    r.streams[0].say("ok")
    await _until(lambda: r.landed == [(Speaker("candidate", "candidate-s1", "An"), "ok")])


async def test_interviewer_speaking_follows_the_interviewers_own_vad(rigs):
    r = rig(rigs)
    r.t.start()
    assert r.t.interviewer_speaking() is False
    cand, iv, hr = person("candidate-s1", "An"), person("iv-s1-1", "Ivy"), person("hr-s1-1", "Hana")
    for who, sid in ((cand, "TR_c"), (iv, "TR_i"), (hr, "TR_h")):
        r.subscribe(who, track(sid))
    await _until(lambda: len(r.streams) == 3)
    c, i, h = r.streams
    c.say("", START)  # the candidate's own segment is not "someone else talking"
    await asyncio.sleep(0.05)
    assert r.t.interviewer_speaking() is False
    i.say("", START)
    await _until(lambda: r.t.interviewer_speaking())
    h.say("", START)
    i.say("", END)
    await asyncio.sleep(0.05)
    assert r.t.interviewer_speaking() is True  # HR still talks
    h.say("", END)
    await _until(lambda: not r.t.interviewer_speaking())


async def test_interviewer_speaking_clears_when_their_stream_ends(rigs):
    r = rig(rigs)
    r.t.start()
    r.subscribe(person("iv-s1-1", "Ivy"), track("TR_i"))
    await _until(lambda: len(r.streams) == 1)
    r.streams[0].say("", START)
    await _until(lambda: r.t.interviewer_speaking())
    r.streams[0].end_input()  # the mic goes: no END will come
    await _until(lambda: not r.t.interviewer_speaking())


class _Live:
    """A fake ``rtc.AudioStream`` the test feeds frame by frame."""

    def __init__(self, t) -> None:
        self.t = t
        self.q: asyncio.Queue = asyncio.Queue()
        t.live = self
        t.audio_closed = 0

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        while True:
            frame = await self.q.get()
            if frame is None:
                return
            yield SimpleNamespace(frame=frame)

    async def aclose(self) -> None:
        self.t.audio_closed += 1
        self.q.put_nowait(None)


async def test_interviewers_speech_frames_become_their_reference_voice(rigs, monkeypatch):
    monkeypatch.setattr(speakers_v2, "_audio_frames", _Live)
    r = rig(rigs)
    tap = _Tap()
    r.t.set_voice_tap(tap)
    r.t.start()
    tracks = {"c": track("TR_c"), "i": track("TR_i"), "h": track("TR_h")}
    r.subscribe(person("candidate-s1", "An"), tracks["c"])
    r.subscribe(person("iv-s1-1", "Ivy"), tracks["i"])
    r.subscribe(person("hr-s1-1", "Hana"), tracks["h"])
    await _until(lambda: len(r.streams) == 3 and all(hasattr(t, "live") for t in tracks.values()))
    c, i, h = r.streams
    for who in "cih":  # silence before anyone's START: nothing is a reference
        tracks[who].live.q.put_nowait(f"{who}0")
    await asyncio.sleep(0.05)
    assert tap.refs == []
    c.say("", START)  # the candidate talks: never a reference
    i.say("", START)
    h.say("", START)
    await _until(lambda: r.t.interviewer_speaking())
    await asyncio.sleep(0.05)
    for who in "cih":
        tracks[who].live.q.put_nowait(f"{who}1")
    await _until(lambda: len(tap.refs) == 2)
    assert sorted(tap.refs) == [("h1", "hr-s1-1"), ("i1", "iv-s1-1")]  # per speaker, by identity; not the candidate's
    i.say("", END)
    await asyncio.sleep(0.05)
    tracks["i"].live.q.put_nowait("i2")  # after END: silence again
    tracks["h"].live.q.put_nowait("h2")  # HR is still talking
    await _until(lambda: len(tap.refs) == 3)
    assert tap.refs[-1] == ("h2", "hr-s1-1")


# ---------- wire_interviewer_presence ----------

class _Sender:
    def __init__(self, ok: bool = True) -> None:
        self.events: list[dict] = []
        self.ok = ok

    async def __call__(self, event: dict) -> bool:
        self.events.append(event)
        await asyncio.sleep(0)
        return self.ok


async def test_interviewer_presence_events():
    room, send = _Room(), _Sender()
    wire_interviewer_presence(room, SID, send)
    iv, hr, cand = person("iv-s1-1", "Ivy"), person("hr-s1-1", "Hana"), person("candidate-s1", "An")
    room.emit("participant_connected", cand)
    room.emit("participant_connected", person("agent-s1", "AI"))
    room.emit("participant_connected", person("iv-s2-1", "Other"))
    room.emit("participant_connected", iv)
    room.emit("participant_connected", hr)
    room.emit("participant_disconnected", iv)
    room.emit("participant_disconnected", cand)
    await _until(lambda: len(send.events) == 3)
    await asyncio.sleep(0.02)
    assert send.events == [
        {"type": "interviewer_joined", "participant_id": "iv-s1-1", "name": "Ivy"},
        {"type": "interviewer_joined", "participant_id": "hr-s1-1", "name": "Hana"},
        {"type": "interviewer_left", "participant_id": "iv-s1-1", "name": "Ivy"},
    ]
    InterviewerJoined(event_id="e1", ts=0, **{k: v for k, v in send.events[0].items() if k != "type"})
    InterviewerLeft(event_id="e2", ts=0, **{k: v for k, v in send.events[2].items() if k != "type"})


async def test_presence_of_people_already_in_the_room_is_announced_once():
    room, send = _Room(), _Sender()
    room.remote_participants.update({"iv-s1-1": person("iv-s1-1", "Ivy"), "candidate-s1": person("candidate-s1"),
                                     "agent-s1": person("agent-s1")})
    wire_interviewer_presence(room, SID, send)
    await _until(lambda: send.events)
    room.emit("participant_connected", room.remote_participants["iv-s1-1"])  # a repeat: nothing new
    await asyncio.sleep(0.03)
    assert send.events == [{"type": "interviewer_joined", "participant_id": "iv-s1-1", "name": "Ivy"}]


async def test_presence_name_is_cut_to_200_and_none_is_empty_and_order_is_kept():
    room, send = _Room(), _Sender()
    wire_interviewer_presence(room, SID, send)
    a, b = person("iv-s1-1", "N" * 300), person("iv-s1-2", None)
    room.emit("participant_connected", a)
    room.emit("participant_connected", b)
    room.emit("participant_disconnected", a)
    room.emit("participant_disconnected", b)
    await _until(lambda: len(send.events) == 4)
    assert [(e["type"], e["participant_id"]) for e in send.events] == [
        ("interviewer_joined", "iv-s1-1"), ("interviewer_joined", "iv-s1-2"),
        ("interviewer_left", "iv-s1-1"), ("interviewer_left", "iv-s1-2")]
    assert send.events[0]["name"] == "N" * 200 and send.events[1]["name"] == ""


async def test_presence_skips_an_identity_the_server_would_reject(caplog):
    caplog.set_level(logging.DEBUG)
    room, send = _Room(), _Sender()
    wire_interviewer_presence(room, SID, send)
    room.emit("participant_connected", person("iv-s1-" + "x" * 200, "Ivy"))
    room.emit("participant_connected", person("iv-s1-bad id", "Ivy"))
    await asyncio.sleep(0.03)
    assert send.events == []
    assert "Ivy" not in caplog.text


async def test_presence_survives_a_failing_send():
    room = _Room()
    seen: list[str] = []

    async def send(event):
        seen.append(event["type"])
        if len(seen) == 1:
            raise RuntimeError("down")
        return True

    wire_interviewer_presence(room, SID, send)
    a = person("iv-s1-1", "Ivy")
    room.emit("participant_connected", a)
    room.emit("participant_disconnected", a)
    await _until(lambda: len(seen) == 2)


# ---------- DegradedReporter ----------

async def test_degraded_reporter_throttles_per_component():
    now = [1000.0]
    send = _Sender()
    rep = DegradedReporter(send, clock=lambda: now[0], min_gap_s=60.0)
    for _ in range(3):
        rep.report("stt", "stt_stream_failed")
        now[0] += 5
    rep.report("tts", "say_failed")
    await _until(lambda: len(send.events) == 2)
    assert send.events == [{"type": "worker_degraded", "component": "stt", "error_code": "stt_stream_failed"},
                           {"type": "worker_degraded", "component": "tts", "error_code": "say_failed"}]
    now[0] += 61
    rep.report("stt", "stt_stream_failed")
    await _until(lambda: len(send.events) == 3)
    assert send.events[2]["component"] == "stt"
    WorkerDegraded(event_id="e", ts=0, **{k: v for k, v in send.events[2].items() if k != "type"})


async def test_degraded_reporter_never_blocks_or_raises_and_sanitises_the_code():
    gate = asyncio.Event()
    sent: list[dict] = []

    async def slow(event):
        sent.append(event)
        await gate.wait()
        raise RuntimeError("boom")

    rep = DegradedReporter(slow)
    rep.report("stt", "Bad Code: connection to https://x failed")  # returns at once, never raises
    rep.report("llm", "x")  # the worker never reports llm: ignored
    await _until(lambda: sent)
    assert sent[0]["error_code"] == "unknown" and len(sent) == 1
    gate.set()
    await asyncio.sleep(0.02)
