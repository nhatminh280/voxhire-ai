"""Voice worker side of the AI Orchestrator: send events, run the actions that come back.

The worker knows no FSM rule (what to say, when a part ends, how a rejoin goes): it forwards what
the candidate does as events and carries out ``say`` / ``switch_mode`` / ``ui`` / ``end`` in the order
the server returns them.

SOW-08: the worker never ends a session because the Orchestrator is unreachable. Every event that
carries data is resent until it goes through (same ``event_id``, so the server applies it once),
in the order it happened; after ``unreachable_s`` the candidate sees the pause screen.
"""

import asyncio
import functools
import logging
import time
import uuid
from collections.abc import Callable

import httpx

from app.infra.tts import wav
from app.orchestrator.actions import END_STATES

logger = logging.getLogger(__name__)

# SOW-08 §4: pause before each resend, the last one repeated until the call closes.
RETRY_BACKOFF_S: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
PAUSE_REASON = "connection"  # ui:paused reason while the Orchestrator cannot be reached
# SOW-08: a backend that is briefly down gets the answer again (one row per attempt, task 3.13).
SAVE_RETRY_S: tuple[float, ...] = (0.5, 1.0, 2.0)
# SOW-08 §3: a cached question's audio is fetched again after these pauses, then live TTS.
AUDIO_FETCH_RETRY_S: tuple[float, ...] = (0.2, 0.5, 1.0)
END_RETRY_S = 1.0  # a backend end that returned False is retried once after this pause
# I2: ui:problem is the backend's only sync point for current_problem_index, so a ui command that
# failed (False: 5xx, timeout) is retried once after this pause; a 404 (None) is not.
UI_RETRY_S = 0.5  # (Claude chọn)
_REMINDING_POLL_S = 0.05  # R19: how often a say re-checks the proctoring reminder flag
_REMINDING_MAX_S = 30.0  # R19: never hold the line longer than this for a reminder
# Fail-safe for the wait on bootstrap: longer than its worst case (2 x 75 s + 1 s + opening speech).
_READY_MAX_S = 200.0
# I2: a close does not queue behind a send in flight (a slow turn would let the old candidate_left
# land after the new worker's candidate_rejoined); R20 of the new worker covers the missing left.
CLOSE_LOCK_WAIT_S = 0.5  # (Claude chọn)


def _never_raise(fn):
    """Entry points run as background tasks: log anything unexpected instead of raising."""
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        try:
            return await fn(self, *args, **kwargs)
        except Exception:  # noqa: BLE001 - a crashed task would leave the call silent
            logger.exception("orchestrator driver %s failed", fn.__name__)
    return wrapper


class OrchestratorClient:
    """HTTP client of the Orchestrator service (``POST /sessions``, ``POST /sessions/{id}/events``)."""

    def __init__(self, base_url: str, timeout: float = 75.0, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = base_url.rstrip("/")
        # R15: one event can take up to 3 x 15 s (agent turn retries) plus the wait for the
        # session lock when another event is running.
        self._timeout = timeout
        self._transport = transport  # (Claude chọn) injected by tests

    async def _post(self, path: str, body: dict) -> dict:
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            r = await client.post(f"{self._base}{path}", json=body)
            r.raise_for_status()
            return r.json()

    async def create_session(self, body: dict) -> dict:
        return await self._post("/sessions", body)

    async def send(self, interview_id: str, event: dict) -> dict:
        return await self._post(f"/sessions/{interview_id}/events", event)


class OrchestratorDriver:
    """Turns candidate activity into Orchestrator events and runs the returned actions.

    Call ``bootstrap`` first: until it finishes, ticks are skipped and candidate turns wait.
    """

    def __init__(self, client, backend, interview_id: str, *,
                 unreachable_s: float, reminding: asyncio.Event, user_busy: Callable[[], bool],
                 agent_busy: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.monotonic, report_playout: bool = False) -> None:
        self._client = client
        self._backend = backend
        self._id = interview_id
        self._closed = asyncio.Event()  # backs ``ended``: wakes a resend waiting out its backoff
        # SOW-08: how long the Orchestrator may stay unreachable before the candidate sees the pause
        self._unreachable_s = unreachable_s
        self._reminding = reminding
        self._user_busy = user_busy
        self._agent_busy = agent_busy
        self._clock = clock
        # R6: send agent_spoke when the agent finishes speaking, so the server counts the silence
        # window from then. Off by default (Claude chọn): the real worker turns it on.
        self._report_playout = report_playout
        self._reminded = False  # a proctor reminder spoke since the last event: report it on the next tick
        # M1 (Claude chọn): bumped for every response that carries a say (M6: not for ui-only ones); a cut
        # line is not replayed when a newer response arrived meanwhile (its lines are the current ones).
        self._responses = 0
        self.session = None  # the LiveKit AgentSession, assigned once the room is joined
        self.away = False  # R13: the network dropped, the candidate may come back (ticks paused)
        self._left_sent = False  # candidate_left reached the server and no rejoin since
        self._end_sent = False  # the backend end (or VoxHire's own end) is done: never twice
        self._end_task: asyncio.Task | None = None  # the (shielded) backend end, kept to be awaited
        self._healed = False  # I2: one self-heal rejoin per fall into disconnected
        self._terminal_seen = False  # a reply carried an end state: the call must end, whatever happens
        self._last_state: str | None = None  # the session state of the latest reply (task 3.10)
        self._tts_error = False  # set by the session's error hook while a line plays (task 3.11)
        self._tts_failed: list[str] = []  # line ids to report once run() released its lock
        self._bg: set[asyncio.Task] = set()  # strong refs for those reports
        self._ui_off = False  # the backend has no ui-command endpoint (404): stop asking this session
        self._ready = asyncio.Event()  # set when bootstrap finishes (or the call closed first)
        self._down_since: float | None = None  # start of the current Orchestrator outage
        self._pause_shown = False  # the candidate sees ui:paused for that outage
        self._stt_failed = False  # STT lost words since the last saved answer (task 3.12)
        # One event at a time to the server [Rv22]. Its waiters are the ordered buffer: an event
        # being resent holds it, the ones behind it go out in the order they happened (SOW-08).
        self._send_lock = asyncio.Lock()
        self._run_lock = asyncio.Lock()  # one action list at a time on the line
        # Called with every view the server returns (the worker mirrors progress and the HR
        # observer's question queue into the room). Must not block; failures are only logged.
        self.on_view: Callable[[dict], None] | None = None

    @property
    def ended(self) -> bool:
        """Stop forwarding events / speaking (the call is over for this worker)."""
        return self._closed.is_set()

    @ended.setter
    def ended(self, value: bool) -> None:
        if value:
            self._closed.set()
        else:
            self._closed.clear()

    # ----- events -----

    async def _post(self, event: dict) -> dict:
        """One attempt, without the lock (caller holds it). Any answer proves the server is reachable."""
        resp = await self._client.send(self._id, event)
        await self._reachable()
        return resp

    async def _post_reliably(self, event: dict) -> dict:
        """SOW-08: resend until the server answers, with backoff and the same ``event_id`` (a
        repeat is applied once). Only a closed call stops it: then the last error is raised."""
        event = {**event, "event_id": event.get("event_id") or uuid.uuid4().hex}
        attempt = 0
        while True:
            try:
                return await self._post(event)
            except Exception as exc:  # any failure is a reason to resend
                if self.ended:
                    raise
                logger.warning("orchestrator %s failed (attempt %d), resending: %s",
                               event["type"], attempt + 1, exc)
                await self._unreachable()
                if await self._wait_closed(RETRY_BACKOFF_S[min(attempt, len(RETRY_BACKOFF_S) - 1)]):
                    raise
                attempt += 1

    async def _send(self, event: dict, *, retry: bool = True) -> dict:
        """``retry=False`` for events that are only worth sending now (tick, speech_started)."""
        async with self._send_lock:
            return await (self._post_reliably(event) if retry else self._post(event))

    async def _wait_closed(self, seconds: float) -> bool:
        """Sleep ``seconds``; True at once if the call closes meanwhile."""
        try:
            await asyncio.wait_for(self._closed.wait(), seconds)
        except TimeoutError:
            return False
        return True

    async def _unreachable(self) -> None:
        """A call failed: after ``unreachable_s`` of failing the candidate sees the pause (SOW-08)."""
        now = self._clock()
        if self._down_since is None:
            self._down_since = now
        if self._pause_shown or self.ended or now - self._down_since < self._unreachable_s:
            return
        self._pause_shown = True
        logger.warning("orchestrator unreachable for %.0f s (interview %s): candidate sees the pause",
                       now - self._down_since, self._id)
        await self._ui({"type": "ui:paused", "payload": {"reason": PAUSE_REASON}})

    async def _reachable(self) -> None:
        self._down_since = None
        if self._pause_shown:
            self._pause_shown = False
            logger.info("orchestrator reachable again (interview %s)", self._id)
            await self._ui({"type": "ui:resumed", "payload": {}})

    async def start(self, body: dict) -> dict | None:
        """Create (or re-open) the session. SOW-08: retried with backoff until the Orchestrator
        answers; None only when the call closed first (nothing to run then)."""
        attempt = 0
        while not self.ended:
            try:
                view = await self._client.create_session(body)
            except Exception as exc:  # noqa: BLE001 - any failure counts as "unreachable"
                logger.warning("orchestrator create_session attempt %d failed: %s", attempt + 1, exc)
                await self._unreachable()
                if await self._wait_closed(RETRY_BACKOFF_S[min(attempt, len(RETRY_BACKOFF_S) - 1)]):
                    break
                attempt += 1
                continue
            await self._reachable()
            return view
        return None

    async def _handle(self, resp: dict, *, speak: bool = True, heal: bool = True) -> None:
        """Run a response's actions; R21: an end state always ends the call, once.

        I2: ``disconnected`` while the candidate is present (a stale candidate_left landed after
        the rejoin) is healed with one candidate_rejoined. ``heal=False`` for replies where
        ``disconnected`` is expected (the left of a drop or of a bootstrap)."""
        self._notify_view(resp)
        self._last_state = resp.get("state") or self._last_state
        if resp.get("rejected"):
            logger.info("orchestrator rejected: %s", resp["rejected"])
        if resp.get("state") in END_STATES:
            self._terminal_seen = True  # before the actions: a cancel mid-say must not lose the end
        if any("say" in a or "play" in a or "say_line" in a for a in resp.get("actions") or []):
            self._responses += 1
        spoke = await self.run(resp.get("actions") or [], speak=speak, gen=self._responses)
        if spoke and self._report_playout and not self.ended:
            # R6: resent like any event (it stamps the end of the question); M5: this report also
            # covers a past reminder
            if await self._send_and_handle({"type": "agent_spoke"}):
                self._reminded = False
        if resp.get("state") in END_STATES and not self._end_sent:
            await self.run([{"end": True}])
        if resp.get("state") != "disconnected":
            self._healed = False  # recovered: a later fall may be healed again
        elif heal and not self._healed and not self.away and not self.ended:
            self._healed = True  # before the send: its own reply must not loop
            logger.warning("orchestrator is disconnected while the candidate is present: rejoining")
            if not await self._send_and_handle({"type": "candidate_rejoined"}):
                self._healed = False  # the send failed: the next disconnected reply may heal again

    async def _send_and_handle(self, event: dict, *, speak: bool = True, heal: bool = True,
                               retry: bool = True) -> bool:
        """Send, then run the response. False if the send failed (nothing ran): with ``retry``
        that only happens once the call closed."""
        try:
            resp = await self._send(event, retry=retry)
        except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
            logger.warning("orchestrator %s failed: %s", event["type"], exc)
            return False
        await self._handle(resp, speak=speak, heal=heal)
        return True

    def _notify_view(self, view: dict) -> None:
        if self.on_view is None:
            return
        try:
            self.on_view(view)
        except Exception:  # noqa: BLE001 - a screen hint must never break the call
            logger.exception("orchestrator on_view failed")

    @_never_raise
    async def bootstrap(self, view: dict) -> None:
        """First move once the candidate is in the room, from the session's current state."""
        self._notify_view(view)
        try:
            await self._bootstrap(view)
        finally:
            self._ready.set()

    async def _bootstrap(self, view: dict) -> None:
        state = view.get("state")
        if state in END_STATES:
            await self.run([{"end": True}])
            return
        if state == "scheduled":
            events = ["candidate_joined"]
        elif state == "disconnected":
            events = ["candidate_rejoined"]
        elif state in ("in_qa", "in_coding", "in_phase"):
            # R20: the previous worker died mid-session; leave then rejoin so the server
            # repeats the open question (and the screen) as it does for any rejoin.
            events = ["candidate_left", "candidate_rejoined"]
        else:
            return  # precheck / in_quiz / paused: wait for the front end (or a resume)
        responses: list[dict] = []
        try:
            async with self._send_lock:  # nothing slips in between left and rejoined
                for kind in events:
                    resp = await self._post_reliably({"type": kind})  # SOW-08: until it goes through
                    responses.append(resp)
                    if resp.get("state") in END_STATES:
                        break  # the session is over: no point in rejoining
        except Exception as exc:  # noqa: BLE001 - only when the call closed meanwhile
            logger.info("orchestrator bootstrap stopped, the call closed: %s", exc)
            return
        for resp in responses:
            await self._handle(resp, heal=resp is responses[-1])  # the left reply is disconnected

    async def _wait_ready(self) -> None:
        try:
            await asyncio.wait_for(self._ready.wait(), _READY_MAX_S)
        except asyncio.TimeoutError:
            logger.error("bootstrap did not finish in %.0f s; going on without it", _READY_MAX_S)

    @_never_raise
    async def on_reconnected(self) -> None:
        """Network dropped but the page did not reload (R13)."""
        await self._wait_ready()
        self.away = False  # before the send: ticks may resume as soon as the server knows
        self._left_sent = False  # a later close must tell the server again
        if not self.ended:
            await self._send_and_handle({"type": "candidate_rejoined"})

    @_never_raise
    async def on_dropped(self) -> None:
        """Network dropped, the room is still open (R13): tell the server, but do not end."""
        if self.ended:
            return
        self.away = True  # at once: ticks pause while candidate_left is in flight
        try:
            async with self._send_lock:
                resp = await self._post_reliably({"type": "candidate_left"})
                self._left_sent = True  # inside the lock: a close in flight must not send it twice
        except Exception as exc:  # noqa: BLE001 - the call closed first: on_session_closed sends it
            logger.info("orchestrator candidate_left stopped, the call closed: %s", exc)
            return
        await self._handle(resp, heal=False)  # R21: a terminal reply still ends

    @_never_raise
    async def on_away_timeout(self) -> None:
        """The candidate stayed away long enough for the worker to leave the room. SOW-08: the
        session is not ended: one tick (ticks pause while away) lets the server send its "still
        disconnected" notice to HR, then the worker goes; a later join starts a new worker. Not
        through ``tick_once``: the room is empty, so nothing is spoken and nothing rejoins."""
        if self.ended:
            return
        await self._send_and_handle({"type": "tick"}, speak=False, heal=False, retry=False)

    @property
    def in_phase_flow(self) -> bool:
        """The session runs the snapshot phase flow (SOW-11): answers carry their timing."""
        return self._last_state == "in_phase"

    @_never_raise
    async def on_candidate_turn(self, text: str, ts_start: float | None = None,
                                ts_end: float | None = None) -> None:
        if self.ended or not text.strip():
            return
        await self._wait_ready()  # never drop the utterance: wait for bootstrap
        if self.ended:
            return
        logger.info("candidate turn sent (%d chars)", len(text))  # I3: length only, never the words
        event: dict = {"type": "candidate_spoke", "text": text}
        if self.in_phase_flow and ts_end is not None:  # exact answer boundaries (SOW-03 §3.3)
            event = {"type": "speech_fragment", "text": text,
                     "ts_start": ts_start if ts_start is not None else ts_end, "ts_end": ts_end}
        await self._send_and_handle(event)  # SOW-08: resent until it goes through, never dropped

    @_never_raise
    async def on_speech_started(self) -> None:
        """VAD heard the candidate start: the open answer stops its silence clock (SOW-03)."""
        if self.ended or self.away or not self._ready.is_set() or not self.in_phase_flow:
            return
        await self._send_and_handle({"type": "speech_started"}, retry=False)  # only worth it now

    @_never_raise
    async def on_answer_done(self) -> None:
        """The candidate pressed "Done" (room data from their page)."""
        if self.ended or not self._ready.is_set() or not self.in_phase_flow:
            return
        await self._send_and_handle({"type": "answer_done"})

    @_never_raise
    async def tick_once(self) -> None:
        if self.ended or self.away or not self._ready.is_set():
            return
        if self._report_playout and self._reminding.is_set():
            self._reminded = True  # R6: a proctor reminder is speaking; the window restarts after it
            return
        if self._report_playout and self._run_lock.locked():
            return  # M2: a run is speaking (or between its lines): agent_spoke follows it
        if self._user_busy():  # R7: never talk over the candidate
            return
        if self._agent_busy():  # I1: the silence clock must not run while the agent talks
            return
        if self._down_since is not None and self._send_lock.locked():
            return  # an event is being resent: a tick would only queue behind it
        # R6: the first tick after a reminder reports the playout instead (Claude chọn: the window
        # counts again from the end of the reminder, wider than freezing it)
        event = {"type": "agent_spoke"} if self._reminded else {"type": "tick"}
        if await self._send_and_handle(event, retry=False):  # the next tick is the retry
            self._reminded = False
            return
        if not self.ended:  # SOW-08: an outage shows the pause, it never ends the call
            await self._unreachable()

    @_never_raise
    async def on_session_closed(self) -> None:
        """The candidate left the room: tell the server unless the call already ended."""
        was_ended = self.ended
        self.ended = True  # at once: stop forwarding; a terminal response in flight still ends
        self._ready.set()
        if was_ended:
            await self._await_end()  # the /end POST may still be in flight: do not leave before it
            return
        if self._terminal_seen and not self._end_sent:
            # the server already ended the session but a cancel cut the run short: end it now
            self._end_sent = True
            await self._backend_end()
            return
        try:
            await asyncio.wait_for(self._send_lock.acquire(), CLOSE_LOCK_WAIT_S)
        except asyncio.TimeoutError:
            logger.info("send in flight at close: candidate_left skipped (the next worker rejoins)")
            return
        try:
            if self._left_sent:  # after a drop the server already has candidate_left
                return
            await self._post({"type": "candidate_left"})
        except Exception as exc:  # noqa: BLE001 - leaving anyway
            logger.warning("orchestrator candidate_left failed: %s", exc)
        finally:
            self._send_lock.release()

    def mark_ended(self) -> None:
        """VoxHire ended the session itself (R14): stop forwarding, call nothing."""
        self.ended = True
        self._end_sent = True
        self._ready.set()

    # ----- actions -----

    async def run(self, actions: list[dict], *, speak: bool = True, gen: int | None = None) -> bool:
        """Run actions in order. ``speak=False`` drops say/switch_mode/ui (nobody in the room).
        True when at least one ``say`` was played."""
        spoke = False
        gen = self._responses if gen is None else gen  # taken before waiting for the lock
        async with self._run_lock:
            skip = False  # after a failed say the rest is dropped, but an end still goes through
            for action in actions:
                if action.get("end"):
                    if not self._end_sent:
                        self._end_sent = self.ended = True
                        await self._backend_end()
                    continue
                if "save_answer" in action:  # never dropped: the answer is data (SOW-03)
                    await self._save_answer(self._with_status(action["save_answer"]))
                    continue
                if skip or self.ended or not speak:
                    continue
                line = (action.get("say") or (action.get("play") or {}).get("text")
                        or (action.get("say_line") or {}).get("text"))
                line_id = ((action.get("play") or {}).get("question_id")
                           or (action.get("say_line") or {}).get("line_id"))
                audio_key = ((action.get("play") or {}).get("audio_key")
                             or (action.get("say_line") or {}).get("audio_key"))
                if line:  # a system line, a snapshot question or a scripted line
                    audio = await self._cached_audio(audio_key) if audio_key else None
                    played = await self._say(line, gen, line_id, audio=audio)
                    spoke = spoke or played
                    skip = not played
                elif "switch_mode" in action:
                    await self._backend.switch_mode(self._id, action["switch_mode"])
                elif "ui" in action:
                    await self._ui(action["ui"])
                else:
                    logger.warning("unknown orchestrator action: %s", action)
        while self._tts_failed:  # lock released: safe to send and handle the replies
            task = asyncio.create_task(
                self._send_and_handle({"type": "tts_failed", "line_id": self._tts_failed.pop(0)}))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)
        return spoke

    async def _ui(self, command: dict) -> None:
        """Screen command through the backend. A 404 (None) switches ui off for the session, once;
        a failure (False) is retried once (I2), then logged and skipped."""
        if self._ui_off:
            return
        for attempt in range(2):
            ok = await self._backend.ui_command(self._id, command["type"], command["payload"])
            if ok is None:
                self._ui_off = True
                logger.warning("backend has no ui-command endpoint (404): ui commands off for interview %s",
                               self._id)
                return
            if ok is not False:
                return
            if attempt == 0:
                await asyncio.sleep(UI_RETRY_S)
        logger.error("backend ui command %s failed twice (interview %s)", command["type"], self._id)

    async def _end_with_retry(self) -> None:
        """The one logical end: a False answer is retried once, then logged."""
        for attempt in range(2):
            try:
                if await self._backend.end_interview(self._id) is not False:
                    return
            except Exception:  # noqa: BLE001 - treated like a failed attempt
                logger.exception("backend end_interview raised (interview %s)", self._id)
            if attempt == 0:
                await asyncio.sleep(END_RETRY_S)
        logger.error("backend end_interview failed twice: interview %s stays un-ended", self._id)

    async def _backend_end(self) -> None:
        """Start the end as its own task and wait for it, shielded: a cancelled caller (the
        tick on close) must not leave the interview IN_PROGRESS with no report."""
        self._end_task = asyncio.ensure_future(self._end_with_retry())
        await asyncio.shield(self._end_task)

    async def _await_end(self) -> None:
        task = self._end_task
        if task is not None and not task.done():
            await asyncio.shield(task)

    async def _hold_for_reminder(self) -> None:
        """R19: a proctoring reminder holds the line, for at most ``_REMINDING_MAX_S``."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _REMINDING_MAX_S
        while self._reminding.is_set():
            if loop.time() >= deadline:
                logger.warning("proctoring reminder held the line over %.0f s; speaking anyway",
                               _REMINDING_MAX_S)
                return
            await asyncio.sleep(_REMINDING_POLL_S)

    async def _save_answer(self, answer: dict) -> None:
        """Save one answer; a failed save (False) is resent, a missing endpoint (None) is not."""
        for delay in (*SAVE_RETRY_S, None):
            if await self._backend.save_answer(self._id, answer) is not False:
                return
            if delay is None:
                break
            await asyncio.sleep(delay)
        logger.error("answer %s not saved after %d tries (interview %s)",
                     answer.get("question_id"), len(SAVE_RETRY_S) + 1, self._id)

    def note_stt_error(self) -> None:
        """STT gave up on some speech (its retries are spent): the words are not in the
        transcript, so the next saved answer is marked for batch STT from the recording."""
        self._stt_failed = True

    def _with_status(self, answer: dict) -> dict:
        """SOW-08: ``transcript_status`` = ``pending_offline`` when STT failed since the last
        saved answer (batch STT fills it after the session), else ``live``."""
        status = "pending_offline" if self._stt_failed else "live"
        self._stt_failed = False
        return {**answer, "transcript_status": status}

    def note_tts_error(self) -> None:
        """TTS could not speak the line being played (its retries are spent)."""
        self._tts_error = True

    async def _show_instead(self, text: str, line_id: str | None) -> None:
        """SOW-08 §3: the line goes on screen; the Orchestrator learns TTS failed."""
        logger.warning("tts failed for a line (%d chars): shown as text", len(text))
        await self._ui({"type": "ui:show_text", "payload": {"text": text}})
        if line_id is not None:
            # Reported after run() releases its lock: handling the reply runs actions too.
            self._tts_failed.append(line_id)

    async def _cached_audio(self, key: str) -> bytes | None:
        """The pre-synthesised file of a line, fetched with retries; None → live TTS (SOW-08)."""
        for delay in (*AUDIO_FETCH_RETRY_S, None):
            data = await self._backend.fetch_audio(self._id, key)
            if data:
                try:
                    wav.pcm_of(data)
                except ValueError as exc:
                    logger.warning("cached audio %s unusable (%s): live TTS instead", key, exc)
                    return None
                return data
            if delay is None or self.ended:
                break
            await asyncio.sleep(delay)
        logger.warning("cached audio %s unavailable: live TTS instead", key)
        return None

    async def _say(self, text: str, gen: int | None = None, line_id: str | None = None,
                   audio: bytes | None = None) -> bool:
        """Speak and wait until played out. False when the session is gone [Rv21].

        R8: a line a proctoring reminder cut off is played again once, after the reminder."""
        for attempt in range(2):
            await self._hold_for_reminder()
            if self.ended:  # the call ended while we waited
                return False
            if attempt == 1 and gen is not None and self._responses != gen:
                logger.info("cut line not replayed: newer response pending")  # M1
                return True
            try:
                if self.session is None:
                    raise RuntimeError("no session")
                self._tts_error = False
                cached = {"audio": wav.frames(audio)} if audio else {}  # task 3.14: no TTS call
                handle = self.session.say(text, allow_interruptions=True, **cached)  # R7
                await handle.wait_for_playout()
            except RuntimeError as exc:
                logger.warning("say skipped (session closed): %s", exc)
                return False
            if self._tts_error:  # LiveKit already retried: show it instead, never end (SOW-08)
                await self._show_instead(text, line_id)
                return True
            if not handle.interrupted:
                return True
            if not self._reminding.is_set():  # the candidate talked over it: their turn is next
                logger.info("say cut off by the candidate speaking: not replayed")
                return True
            if attempt == 1:
                logger.warning("say cut off by a proctoring reminder again: not replayed twice")
                return True
            logger.warning("say cut off by a proctoring reminder: replaying once after it")
        return True  # unreachable: the loop returns on its last attempt
