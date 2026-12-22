"""The whole v2 worker against the REAL v2 Orchestrator app (plan 2b, final fix wave, M4 + I1).

``build_app(store, contract="v2")`` is driven through ``httpx.ASGITransport`` (no network); the worker side is the real
``run_v2_session`` with its real driver / proctor / presence / ``SpeakerTranscriber``, and only LiveKit (room, STT, audio)
is faked. One test per mode (oa, screening/quan_sat, screening/ai) asserts that the server rejected nothing, that no event
id repeated, that no ``worker_lost`` fired while the worker was alive and the expected end; plus the stuck session of the
final review (I1): a re-dispatched worker whose candidate never comes.

Every wait is bounded. Timing rules are shortened so the sweeper's clocks fit in a test.
"""

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from livekit import rtc
from livekit.agents.stt import SpeechEventType

from app.agents.interview import agent as agent_mod
from app.agents.interview import orchestrator_path as op
from app.agents.interview.v2 import speakers_v2, worker_v2
from app.agents.interview.orchestrator_path import OrchestratorClient, OrchestratorDriver
from app.agents.interview.voice import session as voice_session
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.api.auth import ServiceKeys
from app.orchestrator.config import TimingRules
from app.orchestrator.serve import build_app
from app.orchestrator.store.sessions import SessionStore
from test.interview.unit.test_worker_v2 import FakeCtx, FakeSession, person
from test.orchestrator.factories import make_spec

KEY_W, KEY_B = "wk-secret-XYZ", "be-secret-XYZ"
BE_HEADERS = {"X-Contract-Version": "2.0", "X-Service-Key": KEY_B}
WAIT = 10.0
CLEAN_LEAVE = 1  # rtc.DisconnectReason.CLIENT_INITIATED
NETWORK_DROP = 9
PRECHECK = {"type": "precheck_result", "event_id": "be-pre-1", "passed": True, "consent": True}


class Spy(httpx.AsyncBaseTransport):
    """The ASGI app behind a recorder: (method, path, service key, request body, status, reply body)."""

    def __init__(self, inner) -> None:
        self.inner, self.log = inner, []

    async def handle_async_request(self, request):
        body = json.loads(request.content) if request.content else None
        resp = await self.inner.handle_async_request(request)
        await resp.aread()
        try:
            out = json.loads(resp.content)
        except ValueError:
            out = None
        self.log.append((request.method, request.url.path, request.headers.get("x-service-key"), body, resp.status_code, out))
        return resp


class Rig:
    def __init__(self, monkeypatch, rules: TimingRules) -> None:
        self.store = SessionStore(mock_ports, MemorySaver(), time.time, rules=rules)
        app = build_app(self.store, contract="v2", keys=ServiceKeys(backend=KEY_B, worker=KEY_W), sweep=False)
        self.spy = Spy(httpx.ASGITransport(app=app))
        monkeypatch.setattr(worker_v2, "OrchestratorClient",
                            lambda url, **kw: OrchestratorClient("http://orch", transport=self.spy, **kw))
        self.be = httpx.AsyncClient(transport=self.spy, base_url="http://orch", headers=BE_HEADERS)
        self.tasks: list[asyncio.Task] = []

    # --- the server side ---
    async def create(self, kind: str, mode: str | None, sid: str) -> None:
        spec = make_spec(kind, mode).model_dump(mode="json")
        spec["session_id"], spec["scheduled_at"] = sid, time.time()
        r = await self.be.post("/sessions", json=spec)
        assert r.status_code == 200, r.text[:300]

    async def state(self, sid: str) -> str:
        return (await self.be.get(f"/sessions/{sid}")).json()["state"]

    async def be_event(self, sid: str, event: dict) -> dict:
        r = await self.be.post(f"/sessions/{sid}/events", json=event)
        assert r.status_code == 200, (event["type"], r.status_code, r.text[:300])
        return r.json()

    async def sweep(self, seconds: float, every: float = 0.1) -> int:
        """Sweep like the server's own loop; the number of ``worker_lost`` applied."""
        lost, end = 0, time.monotonic() + seconds
        while time.monotonic() < end:
            lost += (await self.be.post("/internal/sweep")).json()["worker_lost"]
            await asyncio.sleep(every)
        return lost

    async def sweep_until(self, cond, timeout: float = WAIT) -> None:
        end = time.monotonic() + timeout
        while not await cond():
            assert time.monotonic() < end, "condition not reached while sweeping"
            await self.be.post("/internal/sweep")
            await asyncio.sleep(0.1)

    # --- the worker side ---
    def calls(self) -> list[tuple]:
        return [e for e in self.spy.log if e[2] == KEY_W]

    def events(self) -> list[tuple[dict, int, dict | None]]:
        return [(e[3], e[4], e[5]) for e in self.calls() if e[0] == "POST"]

    def types(self) -> list[str]:
        return [b["type"] for b, _, _ in self.events()]

    def hooks(self, sid: str) -> list[dict]:
        return [row.body for (s, _), row in sorted(self.store.webhook_outbox._rows.items()) if s == sid]

    def lost_notices(self, sid: str) -> list[dict]:
        return [h for h in self.hooks(sid) if h["type"] == "session.notice" and h["data"].get("kind") == "worker_lost"]

    def start(self, ctx, sid: str, **meta) -> asyncio.Task:
        task = asyncio.create_task(worker_v2.run_v2_session(ctx, {"session_id": sid, "config": {"language": "vi"}, **meta}))
        self.tasks.append(task)
        return task

    def assert_clean(self, name: str) -> None:
        """No non-200, no rejected, no duplicate reply, every non-tick event has a distinct id, one ``worker_closed``."""
        evs = self.events()
        bad = [(b["type"], st, (o or {}).get("rejected")) for b, st, o in evs
               if st != 200 or (o or {}).get("rejected") or (o or {}).get("duplicate")]
        assert not bad, (name, bad)
        ids = [b.get("event_id") for b, _, _ in evs if b["type"] != "tick"]
        assert all(ids), (name, "an event without event_id")
        assert len(ids) == len(set(ids)), (name, "an event id was reused")
        assert self.types().count("worker_closed") == 1, (name, self.types())

    async def close(self) -> None:
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.be.aclose()


async def until(cond, timeout: float = WAIT, what: str = "") -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, f"timeout: {what}"
        await asyncio.sleep(0.02)


def violation(kind: str = "gaze_away") -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps({"type": "proctor:violation", "kind": kind, "severity": "high",
                                            "server_ts": time.time(), "ts": time.time()}).encode(), participant=None)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(worker_v2.settings, "orchestrator_contract", "v2")
    monkeypatch.setattr(worker_v2.settings, "orch_key_worker", KEY_W)
    monkeypatch.setattr(worker_v2, "WAIT_POLL_S", 0.1)
    monkeypatch.setattr(worker_v2, "TICK_S", 0.1)
    monkeypatch.setattr(voice_session, "_ORCH_TICK_S", 0.1)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_enabled", False)
    monkeypatch.setattr(agent_mod.settings, "asr_fix_whisper_prompt", "off")


@pytest.fixture
async def rig(monkeypatch):
    made: list[Rig] = []

    def make(rules: TimingRules | None = None) -> Rig:
        r = Rig(monkeypatch, rules or TimingRules(worker_lost_notice_s=1, worker_lost_hr_s=4))
        made.append(r)
        return r

    yield make
    for r in made:
        await r.close()


# ---------- oa ----------

async def test_oa_against_the_real_server(rig):
    r = rig()
    sid = "s-oa-real"
    await r.create("oa", None, sid)
    cid = f"candidate-{sid}"
    ctx = FakeCtx(job_id="AJ_oa-1")
    ctx.room.remote_participants[cid] = person(cid)
    ctx.room.metadata = json.dumps({"proctor_t0": time.time() - 5})
    task = r.start(ctx, sid)
    await until(lambda: "candidate_joined" in r.types(), what="joined")
    assert "t0" in next(b for b, _, _ in r.events() if b["type"] == "candidate_joined")
    await r.be_event(sid, PRECHECK)
    assert await r.state(sid) == "in_quiz"
    ctx.room.emit("data_received", violation())
    assert await r.sweep(2.0) == 0  # the worker ticks: never lost
    # a network drop and the return: the server follows (clocks of oa keep running, worker keeps ticking)
    del ctx.room.remote_participants[cid]
    ctx.room.emit("participant_disconnected", person(cid, reason=NETWORK_DROP))
    await until(lambda: "candidate_left" in r.types(), what="left")
    assert await r.state(sid) == "disconnected"
    assert await r.sweep(1.5) == 0  # away is not worker_lost: the worker is still ticking
    ctx.room.remote_participants[cid] = person(cid)
    ctx.room.emit("participant_connected", person(cid))
    await until(lambda: "candidate_rejoined" in r.types(), what="rejoined")
    assert await r.state(sid) == "in_quiz"
    # a newer job takes agent-<sid>: this one is kicked and leaves without a word about the candidate
    left = r.types().count("candidate_left")
    ctx.room.emit("disconnected", "duplicate_identity")
    await asyncio.wait_for(task, WAIT)
    await ctx.run_shutdown_callbacks()
    assert r.types().count("candidate_left") == left and r.types()[-1] == "worker_closed"
    assert any(h["type"] == "session.checkpoint" for h in r.hooks(sid))  # the violation reached the BE webhook
    r.assert_clean("oa")
    assert r.lost_notices(sid) == []
    # the re-dispatched job (candidate present) sends only ticks (R20)
    n0 = len(r.events())
    ctx2 = FakeCtx(job_id="AJ_oa-2")
    ctx2.room.remote_participants[cid] = person(cid)
    task2 = r.start(ctx2, sid)
    await asyncio.sleep(0.6)
    assert {b["type"] for b, _, _ in r.events()[n0:]} == {"tick"}
    ctx2.room.emit("disconnected", "x")
    await asyncio.wait_for(task2, WAIT)
    await ctx2.run_shutdown_callbacks()


# ---------- screening / quan_sat ----------

class FakeSTTStream:
    def __init__(self) -> None:
        self.q: asyncio.Queue = asyncio.Queue()
        self.closed = False

    def push_frame(self, frame) -> None:
        pass

    def end_input(self) -> None:
        self.q.put_nowait(None)

    async def aclose(self) -> None:
        self.closed = True
        self.q.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        ev = await self.q.get()
        if ev is None:
            raise StopAsyncIteration
        return ev


class FakeAudio:
    def __init__(self) -> None:
        self.closed = asyncio.Event()

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self.closed.wait()
        raise StopAsyncIteration

    async def aclose(self) -> None:
        self.closed.set()


def with_mic(identity: str, name: str, track_sid: str):
    p = person(identity, name)
    pub = SimpleNamespace(subscribed=True, track=SimpleNamespace(sid=track_sid), source=rtc.TrackSource.SOURCE_MICROPHONE)
    p.track_publications = {track_sid: pub}
    return p


async def test_screening_quan_sat_against_the_real_server(rig, monkeypatch):
    r = rig()
    sid = "s-qs-real"
    await r.create("screening", "quan_sat", sid)
    streams: list[FakeSTTStream] = []
    audios: list[FakeAudio] = []

    class Adapter:
        def __init__(self, stt, vad) -> None:
            pass

        def stream(self):
            streams.append(FakeSTTStream())
            return streams[-1]

    monkeypatch.setattr(worker_v2, "StreamAdapter", Adapter)
    monkeypatch.setattr(worker_v2, "build_stt", lambda s, lang, **kw: object())
    monkeypatch.setattr(worker_v2.silero.VAD, "load", staticmethod(lambda **k: object()))
    monkeypatch.setattr(speakers_v2, "_audio_frames", lambda track: audios.append(FakeAudio()) or audios[-1])

    ctx = FakeCtx(job_id="AJ_qs-1")
    cid, ivid = f"candidate-{sid}", f"iv-{sid}-1"
    ctx.room.remote_participants[cid] = with_mic(cid, "Nguyen Van A", "TR_c")
    ctx.room.remote_participants[ivid] = with_mic(ivid, "Binh Interviewer", "TR_i")
    task = r.start(ctx, sid)
    await until(lambda: "candidate_joined" in r.types(), what="joined")
    await r.be_event(sid, PRECHECK)
    await until(lambda: len(streams) == 2, what="one STT stream per speaker")
    final = lambda t: SimpleNamespace(type=SpeechEventType.FINAL_TRANSCRIPT, alternatives=[SimpleNamespace(text=t)])  # noqa: E731
    streams[0].q.put_nowait(final("em xin chao ung vien"))
    streams[1].q.put_nowait(final("moi ban gioi thieu"))
    await until(lambda: {"candidate_spoke", "interviewer_spoke"} <= set(r.types()), what="both speakers heard")
    ctx.room.emit("data_received", violation("tab_switch"))
    assert await r.sweep(1.5) == 0
    assert await r.state(sid) == "in_qa"
    await r.be_event(sid, {"type": "end_requested", "event_id": "be-end-1", "actor": {"kind": "interviewer", "id": "t1", "name": "x"}})
    await asyncio.wait_for(task, WAIT)  # the worker learns the end from the server's reply to its tick
    await ctx.run_shutdown_callbacks()
    assert await r.state(sid) == "evaluating"
    assert "candidate_left" not in r.types() and r.types()[-1] == "worker_closed"
    assert all(s.closed for s in streams) and all(a.closed.is_set() for a in audios)
    r.assert_clean("screening/quan_sat")
    assert r.lost_notices(sid) == []


# ---------- screening / ai ----------

def ai_ctx(monkeypatch, sid: str, job: str = "AJ_ai-1"):
    ctx = FakeCtx(job_id=job)
    session = FakeSession(ctx.log)
    monkeypatch.setattr(voice_session, "_build_orchestrator_session", lambda config, **kw: session)
    monkeypatch.setattr(agent_mod, "BackendClient", lambda *a, **k: pytest.fail("the v2 worker never calls the BE"))
    return ctx, session


async def test_screening_ai_against_the_real_server(rig, monkeypatch):
    r = rig()
    sid = "s-ai-real"
    await r.create("screening", "ai", sid)
    ctx, session = ai_ctx(monkeypatch, sid)
    cid = f"candidate-{sid}"
    ctx.room.remote_participants[cid] = person(cid)
    ctx.room.remote_participants[f"iv-{sid}-1"] = person(f"iv-{sid}-1", "Binh Interviewer")
    task = r.start(ctx, sid)
    await until(lambda: "candidate_joined" in r.types(), what="joined")
    await r.be_event(sid, PRECHECK)
    await until(lambda: session.said, what="the AI speaks")
    assert await r.state(sid) == "in_qa"
    ctx.room.emit("data_received", violation())
    await until(lambda: "proctor_checkpoints" in r.types(), what="marks")
    assert await r.sweep(1.5) == 0
    # the candidate closes the tab: candidate_left, then the final push and worker_closed
    del ctx.room.remote_participants[cid]
    ctx.room.emit("participant_disconnected", person(cid, reason=CLEAN_LEAVE))
    session.emit("close", None)
    await asyncio.wait_for(task, WAIT)
    await ctx.run_shutdown_callbacks()
    types = r.types()
    assert types.index("candidate_left") < types.index("worker_closed") and types[-1] == "worker_closed"
    assert await r.state(sid) == "disconnected"
    r.assert_clean("screening/ai")
    assert r.lost_notices(sid) == []


# ---------- I1: a re-dispatched worker whose candidate never comes ----------

async def _stuck_ai_session(r: Rig, monkeypatch, sid: str):
    """Job 1 in ``in_qa``; the candidate leaves while a send holds the driver's lock, so ``candidate_left`` is skipped
    (``CLOSE_LOCK_WAIT_S``): the session stays ``in_qa`` with no worker."""
    await r.create("screening", "ai", sid)
    drivers: list[OrchestratorDriver] = []
    orig_init = OrchestratorDriver.__init__

    def init(self, *a, **k):
        orig_init(self, *a, **k)
        drivers.append(self)

    monkeypatch.setattr(OrchestratorDriver, "__init__", init)
    ctx, session = ai_ctx(monkeypatch, sid)
    cid = f"candidate-{sid}"
    ctx.room.remote_participants[cid] = person(cid)
    task = r.start(ctx, sid)
    await until(lambda: "candidate_joined" in r.types(), what="joined")
    await r.be_event(sid, PRECHECK)
    await until(lambda: session.said, what="the AI speaks")
    await drivers[0]._send_lock.acquire()  # a candidate turn is in flight (the LLM is answering)
    del ctx.room.remote_participants[cid]
    ctx.room.emit("participant_disconnected", person(cid, reason=CLEAN_LEAVE))
    session.emit("close", None)
    await asyncio.wait_for(task, WAIT)
    drivers[0]._send_lock.release()
    await ctx.run_shutdown_callbacks()
    assert "candidate_left" not in r.types() and await r.state(sid) == "in_qa"  # the missed leave


async def test_redispatched_ai_worker_with_no_candidate_does_not_keep_a_part_alive_forever(rig, monkeypatch):
    r = rig(TimingRules(worker_lost_notice_s=1, worker_lost_hr_s=4, rejoin_window_s=1))
    monkeypatch.setattr(worker_v2, "ABSENT_GRACE_S", 0.5)  # (30 s in production)
    sid = "s-ai-stuck"
    await _stuck_ai_session(r, monkeypatch, sid)
    assert await r.sweep(1.5) == 1  # stage 1: the HR notice for the lost worker (once)
    # BE dispatches again (F7): the candidate is gone
    n0 = len(r.events())
    ctx2, session2 = ai_ctx(monkeypatch, sid, job="AJ_ai-2")
    task2 = r.start(ctx2, sid)
    await until(lambda: "candidate_left" in r.types()[n0:], what="candidate_left after the grace")
    assert await r.state(sid) == "disconnected"
    await r.sweep_until(lambda: _is(r, sid, "awaiting_hr"))  # the server's rejoin window took over
    await asyncio.wait_for(task2, WAIT)  # the job saw the end and left
    await ctx2.run_shutdown_callbacks()
    mine = [b for b, _, _ in r.events()[n0:]]
    lefts = [b for b in mine if b["type"] == "candidate_left"]
    assert len(lefts) == 1 and lefts[0]["event_id"]  # once, with an event id
    assert mine[-1]["type"] == "worker_closed"
    assert all(st == 200 and not (o or {}).get("rejected") for _, st, o in r.events())
    assert r.types().count("worker_closed") == 2  # one per job
    assert await r.sweep(1.0) == 0 and await r.state(sid) == "awaiting_hr"


async def _is(r: Rig, sid: str, state: str) -> bool:
    return await r.state(sid) == state


async def test_redispatched_oa_worker_with_no_candidate_marks_the_candidate_gone(rig, monkeypatch):
    """Silent modes: the same trigger would let the server's clocks run on with the candidate gone."""
    r = rig(TimingRules(worker_lost_notice_s=1, worker_lost_hr_s=4, rejoin_window_s=1))
    monkeypatch.setattr(worker_v2, "ABSENT_GRACE_S", 0.5)
    sid = "s-oa-gone"
    await r.create("oa", None, sid)
    cid = f"candidate-{sid}"
    ctx = FakeCtx(job_id="AJ_oa-1")
    ctx.room.remote_participants[cid] = person(cid)
    task = r.start(ctx, sid)
    await until(lambda: "candidate_joined" in r.types(), what="joined")
    await r.be_event(sid, PRECHECK)
    ctx.room.emit("disconnected", "duplicate_identity")  # job 1 is gone without a word about the candidate
    await asyncio.wait_for(task, WAIT)
    await ctx.run_shutdown_callbacks()
    assert await r.state(sid) == "in_quiz" and "candidate_left" not in r.types()
    n0 = len(r.events())
    ctx2 = FakeCtx(job_id="AJ_oa-2")  # the candidate is not in the room
    task2 = r.start(ctx2, sid)
    await until(lambda: "candidate_left" in r.types()[n0:], what="candidate_left after the grace")
    assert await r.state(sid) == "disconnected"
    await r.sweep_until(lambda: _is(r, sid, "awaiting_hr"))
    await asyncio.wait_for(task2, WAIT)
    await ctx2.run_shutdown_callbacks()
    assert [b["type"] for b, _, _ in r.events()[n0:]].count("candidate_left") == 1
    assert all(st == 200 and not (o or {}).get("rejected") for _, st, o in r.events())
