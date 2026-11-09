"""Scripted bot candidate: joins a live interview like the browser and plays declared scenarios.

Flow (public API only): candidate link token from the interview's ``meeting_url`` (``?t=``), candidate
session lease with heartbeat, join token, LiveKit connect, a mic track fed from WAV clips. It answers the
``control:mic`` mute/restore requests with an ack like the real page, hears the agent by RMS and posts
``gaze_away`` proctor events like ``useProctoring.js``.

The timeline (``timeline.jsonl``, wall-clock UTC, the same clock as ``docker compose logs -t``) holds the
bot's events: ``scn_start`` / ``scn_end`` per scenario, ``clip_*``, ``agent_speech_*``, ``proctor_*``,
``mic_*`` and ``fact`` (what the bot itself observed: did the noise land while the agent spoke...).
Never prints a token.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import pathlib
import subprocess
import time
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
from livekit import rtc

from . import api, clips
from .scenarios import Scenario

SR, FRAME = clips.SR, 480  # 10 ms frames
RMS_THRESHOLD = 250.0  # int16 RMS of a 20-100 ms window that counts as agent speech
QUIET_S = 3.5  # the agent counts as done after this much silence
REPLY_TIMEOUT_S = 60.0
REMINDER_COOLDOWN_S = 17.0  # the worker's proctoring_cooldown_seconds is 15, counted from the reminder's end
REPO = api.REPO


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def count_answered(since_iso: str) -> int:
    """``candidate turn answered`` lines of the worker log since ``since_iso`` (the bot's reply signal)."""
    try:
        out = subprocess.run(["docker", "compose", "logs", "--since", since_iso, "interview-agent"],
                             cwd=REPO, capture_output=True, text=True, timeout=30).stdout
    except Exception:  # noqa: BLE001
        return 0
    return out.count("candidate turn answered in")


class Bot:
    def __init__(self, interview_id: str, timeline_path: pathlib.Path):
        self.iid = interview_id
        self.tl_path = timeline_path
        self.tl_path.write_text("")
        self.muted = False
        self.clip: np.ndarray | None = None
        self.clip_name = ""
        self.pos = 0
        self.agent_speaking = False
        self.agent_last_loud = 0.0
        self.agent_bursts = 0
        self.clip_done = asyncio.Event()
        self.scn = ""
        self.scn_started_iso = now_iso()
        self.answered_base = 0
        self.proctor_posts = 0
        self.last_reminder_end = float("-inf")  # monotonic time the last reminder's mic restore came in
        self._http: httpx.AsyncClient | None = None
        self._hc: dict = {}

    # ---- timeline ----
    def log(self, ev: str, **kw) -> None:
        rec = {"t": now_iso(), "ev": ev, **kw}
        with self.tl_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")
        print(rec["t"], ev, " ".join(f"{k}={v}" for k, v in kw.items()), flush=True)

    def fact(self, key: str, value) -> None:
        self.log("fact", scn=self.scn, key=key, value=value)

    # ---- audio out ----
    async def pump(self, source: rtc.AudioSource) -> None:
        silence = np.zeros(FRAME, dtype=np.int16)
        while True:
            chunk = silence
            if self.clip is not None:
                part = self.clip[self.pos:self.pos + FRAME]
                if len(part) < FRAME:
                    part = np.pad(part, (0, FRAME - len(part)))
                if self.pos == 0:
                    self.log("clip_first_frame", clip=self.clip_name, muted=self.muted)
                self.pos += FRAME
                chunk = silence if self.muted else part  # a muted browser mic sends nothing
                if self.pos >= len(self.clip):
                    self.clip = None
                    self.log("clip_last_frame", clip=self.clip_name, muted=self.muted)
                    self.clip_done.set()
            await source.capture_frame(rtc.AudioFrame(chunk.tobytes(), SR, 1, FRAME))

    def start_clip(self, name: str) -> float:
        self.clip_done.clear()
        self.pos = 0
        self.clip_name = name
        self.clip = clips.load(name)
        secs = len(self.clip) / SR
        self.log("clip_start", clip=name, secs=round(secs, 2))
        return secs

    # ---- audio in ----
    async def watch_agent(self, track: rtc.Track) -> None:
        stream = rtc.AudioStream(track, sample_rate=16000, num_channels=1)
        async for ev in stream:
            x = np.frombuffer(ev.frame.data, dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
            t = time.monotonic()
            if rms > RMS_THRESHOLD:
                self.agent_last_loud = t
                if not self.agent_speaking:
                    self.agent_speaking = True
                    self.agent_bursts += 1
                    self.log("agent_speech_start", burst=self.agent_bursts, rms=int(rms))
            elif self.agent_speaking and t - self.agent_last_loud > 0.3:
                self.agent_speaking = False
                self.log("agent_speech_end", burst=self.agent_bursts)

    async def agent_quiet_for(self, secs: float, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self.agent_speaking and time.monotonic() - self.agent_last_loud >= secs:
                return True
            await asyncio.sleep(0.05)
        return False

    async def wait_agent_start(self, timeout: float) -> bool:
        """Wait for a speech burst that starts after this call (or one already running)."""
        mark = self.agent_bursts
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.agent_speaking or self.agent_bursts > mark:
                return True
            await asyncio.sleep(0.05)
        return False

    # ---- proctoring ----
    async def proctor(self, detail: str) -> None:
        assert self._http is not None
        self.proctor_posts += 1
        payload = {"kind": "gaze_away", "severity": "high", "detail": detail, "ts": time.time()}
        self.log("proctor_post_begin", kind="gaze_away", n=self.proctor_posts)
        r = await self._http.post(f"{api.BASE}/interviews/{self.iid}/proctor-event", headers=self._hc, json=payload)
        body = r.json() if r.status_code == 200 else {}
        self.log("proctor_post_done", status=r.status_code, notified=body.get("notified"))

    def on_data(self, packet: rtc.DataPacket, room: rtc.Room) -> None:
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001
            return
        sender = getattr(packet.participant, "identity", "") if packet.participant else ""
        if msg.get("type") == "control:mic" and sender.startswith(("agent-", "hr-")):
            action = msg.get("action")
            self.muted = action == "mute"
            if action == "restore" and msg.get("reason") == "proctoring_warning":
                self.last_reminder_end = time.monotonic()
            self.log("mic_control", action=action, reason=msg.get("reason"))
            ack = json.dumps({"type": "control:mic_ack", "action": action,
                              "lock_id": msg.get("lock_id", ""), "ok": True}).encode()
            asyncio.ensure_future(room.local_participant.publish_data(ack, reliable=True))
            self.log("mic_ack_sent", action=action)

    # ---- steps ----
    async def wait_reply(self, k: int) -> None:
        """Soft wait for k new answered lines, then for the reply to be heard and to end."""
        end = time.monotonic() + REPLY_TIMEOUT_S
        got = 0
        while time.monotonic() < end:
            got = await asyncio.to_thread(count_answered, self.scn_started_iso) - self.answered_base
            if got >= k:
                break
            await asyncio.sleep(1.0)
        self.fact("answered_seen", got)
        # the answer is logged before its speech starts: wait until the agent is audible (or was a moment
        # ago), else "quiet" would be true before the reply begins; give up after 15 s (a silent reply)
        end = time.monotonic() + 15
        while time.monotonic() < end and not (self.agent_speaking or time.monotonic() - self.agent_last_loud < 1.0):
            await asyncio.sleep(0.05)
        await self.agent_quiet_for(QUIET_S, 40)

    async def step(self, st: tuple) -> None:
        kind = st[0]
        if kind == "play":
            opts = st[2] if len(st) > 2 else {}
            secs = self.start_clip(st[1])
            task = None
            if "proctor_lead" in opts:
                async def later() -> None:
                    await asyncio.sleep(max(0.0, secs - opts["proctor_lead"]))
                    await self.proctor(f"bot {self.scn}")
                task = asyncio.create_task(later())
            await self.clip_done.wait()
            if task:
                await task
        elif kind == "sleep":
            await asyncio.sleep(st[1])
        elif kind == "proctor":
            await self.proctor(f"bot {self.scn}")
        elif kind == "cooldown":
            # a reminder inside the 15 s cooldown after the last one is counted but not spoken: hold the
            # scenario back so that its gaze_away (``st[1]`` seconds from now) falls after the cooldown
            wait = self.last_reminder_end + REMINDER_COOLDOWN_S - (time.monotonic() + st[1])
            if wait > 0:
                self.fact("cooldown_wait_s", round(wait, 1))
                await asyncio.sleep(wait)
        elif kind == "wait_thanks":
            self.fact("thanks_wait", True)
            await self.wait_agent_start(st[1])
            await self.agent_quiet_for(QUIET_S, 40)
        elif kind == "wait_reply":
            await self.wait_reply(st[1])
        elif kind == "wait_agent_start":
            self.fact("agent_started", await self.wait_agent_start(st[1]))
        elif kind == "noise":
            self.fact(f"noise_{st[1]}_while_agent_speaking", self.agent_speaking)
            self.start_clip(st[1])
            await self.clip_done.wait()
        elif kind == "silence":
            started = await self.wait_agent_start(st[1])
            self.fact("agent_spoke_unprompted", started)
            await self.agent_quiet_for(QUIET_S, 40)
        elif kind == "until_state":
            _, state, clip, limit = st
            for i in range(limit):
                cur = await asyncio.to_thread(api.orch_state, self.iid)
                if cur == state:
                    break
                self.log("answer_until_state", state=cur, n=i)
                self.start_clip(clip)
                await self.clip_done.wait()
                self.answered_base = await asyncio.to_thread(count_answered, self.scn_started_iso)
                await self.wait_reply(1)
                self.answered_base = await asyncio.to_thread(count_answered, self.scn_started_iso)
            cur = await asyncio.to_thread(api.orch_state, self.iid)
            self.fact("state_reached", cur == state)
            await self.agent_quiet_for(QUIET_S, 40)
        elif kind == "wait_state":
            end = time.monotonic() + st[2]
            cur = None
            while time.monotonic() < end:
                cur = await asyncio.to_thread(api.orch_state, self.iid)
                if cur in st[1]:
                    break
                await asyncio.sleep(1.0)
            self.fact("final_state", cur)
        else:
            raise ValueError(f"unknown step {kind!r}")

    async def run_scenario(self, s: Scenario) -> None:
        self.scn = s.id
        self.scn_started_iso = now_iso()
        self.answered_base = 0
        self.log("scn_start", scn=s.id, title=s.title)
        try:
            for st in s.steps:
                await self.step(st)
        except Exception as exc:  # noqa: BLE001 - one broken scenario must not stop the session
            self.fact("error", type(exc).__name__)
        self.log("scn_end", scn=s.id)

    # ---- session ----
    async def run(self, scenarios: list[Scenario]) -> None:
        async with httpx.AsyncClient(timeout=30) as http:
            self._http = http
            with httpx.Client(timeout=30) as sync:
                h_hr = api.hr_login(sync)
            detail = (await http.get(f"{api.BASE}/interviews/{self.iid}", headers=h_hr)).json()
            ct = parse_qs(urlparse(detail["meeting_url"]).query)["t"][0]  # link token (never printed)
            sid = uuid.uuid4().hex
            self._hc = hc = {"X-Candidate-Token": ct, "X-Candidate-Session": sid}
            r = await http.post(f"{api.BASE}/interviews/{self.iid}/candidate-session", headers=hc,
                                json={"session_id": sid})
            self.log("lease", status=r.status_code)
            r.raise_for_status()
            r = await http.get(f"{api.BASE}/interviews/{self.iid}/join-token?role=candidate", headers=hc)
            self.log("join_token", status=r.status_code)
            r.raise_for_status()
            jt = r.json()

            async def heartbeat() -> None:
                while True:
                    await asyncio.sleep(10)
                    try:
                        await http.post(f"{api.BASE}/interviews/{self.iid}/candidate-session/heartbeat",
                                        headers=hc, json={"session_id": sid})
                    except Exception:  # noqa: BLE001
                        pass

            hb = asyncio.create_task(heartbeat())
            room = rtc.Room()
            room.on("data_received", lambda p: self.on_data(p, room))
            watchers: list[asyncio.Task] = []

            @room.on("track_subscribed")
            def _sub(track, pub, participant):
                if track.kind == rtc.TrackKind.KIND_AUDIO and participant.identity.startswith("agent"):
                    self.log("agent_audio_subscribed")
                    watchers.append(asyncio.create_task(self.watch_agent(track)))

            await room.connect(jt["livekit_url"], jt["token"])
            self.log("room_connected")
            source = rtc.AudioSource(SR, 1, queue_size_ms=100)
            track = rtc.LocalAudioTrack.create_audio_track("mic", source)
            await room.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
            self.log("mic_published")
            pump = asyncio.create_task(self.pump(source))
            try:
                # the agent's first question, then a second of quiet
                end = time.monotonic() + 90
                while time.monotonic() < end and self.agent_bursts == 0:
                    await asyncio.sleep(0.1)
                ok = self.agent_bursts > 0 and await self.agent_quiet_for(1.5, 90)
                self.log("first_question_done" if ok else "first_question_timeout")
                if ok:
                    await asyncio.sleep(1.0)
                    for s in scenarios:
                        await self.run_scenario(s)
            finally:
                self.log("leaving")
                pump.cancel()
                hb.cancel()
                for w in watchers:
                    w.cancel()
                await room.disconnect()
                self.log("left")
