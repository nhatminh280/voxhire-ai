"""Voice worker side of the AI Orchestrator: send events, run the actions that come back.

The worker knows no FSM rule (what to say, when a part ends, how a rejoin goes): it forwards what
the candidate does as events and carries out ``say`` / ``switch_mode`` / ``ui`` / ``end`` in the order
the server returns them.
"""

import asyncio
import functools
import json
import logging
import time
from collections.abc import Awaitable, Callable

import httpx

from app.contracts import trim_asr
from app.orchestrator.actions import END_STATES, FAILED_LINE

logger = logging.getLogger(__name__)

APOLOGY = "Xin lỗi, mình gặp chút trục trặc. Bạn nói lại giúp mình nhé?"  # (Claude chọn)
START_RETRY_S = 1.0  # R12: pause between the two create_session attempts
END_RETRY_S = 1.0  # a backend end that returned False is retried once after this pause
# I2: ui:problem is the backend's only sync point for current_problem_index, so a ui command that
# failed (False: 5xx, timeout) is retried once after this pause; a 404 (None) is not.
UI_RETRY_S = 0.5  # (Claude chọn)
BOOTSTRAP_RETRY_S = 1.0  # a failed bootstrap send is retried once after this pause
VOCAB_TIMEOUT_S = 2.0  # the session vocabulary is optional: a slow Orchestrator must not hold the worker (Claude chọn)
VOCAB_CODING_RETRIES = 2  # a failed coding-part fetch is tried again on later in_coding responses, this often (Claude chọn)
VOCAB_BOOTSTRAP_RETRIES = 2  # same for the bootstrap (Q&A) fetch, on later responses, while no terms are loaded (Claude chọn)
_REMINDING_POLL_S = 0.05  # R19: how often a say re-checks the proctoring reminder flag
_REMINDING_MAX_S = 30.0  # R19: never hold the line longer than this for a reminder
# Fail-safe for the wait on bootstrap: longer than its worst case (2 x 75 s + 1 s + opening speech).
_READY_MAX_S = 200.0
# I2: a close does not queue behind a send in flight (a slow turn would let the old candidate_left
# land after the new worker's candidate_rejoined); R20 of the new worker covers the missing left.
CLOSE_LOCK_WAIT_S = 0.5  # (Claude chọn)
# I3: the window-expiry tick may land before the server's own deadline (it stamps candidate_left
# later than the worker saw the drop): tick again every few seconds, for a bounded time.
EXPIRY_RETRY_S = 5.0  # (Claude chọn)
EXPIRY_CAP_S = 60.0  # (Claude chọn)
# R4: the candidate started speaking again this soon after the agent began PLAYING its reply: they were
# only pausing, so what they say next continues the same answer (the server merges it and takes the
# cut reply back). Measured from the agent's first "speaking" state to the candidate's "speaking" state.
MERGE_AFTER_REPLY_S = 2.5  # (Claude chọn)
# R4: a cut that leads to no turn (noise, a dropped hallucination) must not turn a much later, unrelated
# turn into a merge: the flag is void when the next turn comes later than this after the cut.
CONTINUATION_TTL_S = 10.0  # (Claude chọn)
# R4b: the cut came from a hallucinated or empty turn and nothing real follows: the cut reply is played
# again once. A real turn that starts inside this grace still merges (the replay never happens).
CUT_RECOVERY_GRACE_S = 1.5  # (Claude chọn)
# R4b: user_busy stays true ~3 s after the candidate stops (agent.py), longer than the grace, so the check
# waits for the quiet instead of giving up: re-checks every _CUT_POLL_S, at most this long past the grace.
CUT_RECOVERY_BUSY_MAX_S = 4.0  # (Claude chọn)
_CUT_POLL_S = 0.25


def mergeable(actions: list[dict]) -> bool:
    """R4 (final review I1): only a plain reply, says plus at most a timer warning, may be cut into a
    continuation. A response that also changes the part or the screen (switch_mode, ui:problem, end, ...)
    plays on after a cut, as before R4: the coding intro must not be dropped."""
    return all("say" in a or (a.get("ui") or {}).get("type") == "ui:timer_warning" for a in actions)


def supersede(prev: dict, nxt: dict) -> dict:
    """S4: the response ``nxt`` to a merged turn replaces the answer inside ``prev``.

    Drops the last ``nxt["retracted"]`` ``say`` actions of ``prev`` (the answer is always the last say;
    lines before it, like a mailbox question, and every non-say action stay), then adds ``nxt``'s
    actions. State comes from ``nxt``, ``rejected`` is both lists. ``retracted`` 0 loses nothing."""
    actions = list(prev.get("actions") or [])
    drop = nxt.get("retracted", 0) or 0
    for i in range(len(actions) - 1, -1, -1):
        if drop <= 0:
            break
        if "say" in actions[i]:
            del actions[i]
            drop -= 1
    return {**nxt, "actions": actions + list(nxt.get("actions") or []),
            "rejected": list(prev.get("rejected") or []) + list(nxt.get("rejected") or [])}


class OrchestratorUnavailable(Exception):
    """The Orchestrator could not be reached to create the session (the caller falls back)."""


def _asr_wire_ok(segments: list) -> bool:
    """True when ``segments`` encode exactly as httpx will encode the body: ``ensure_ascii=False``, no NaN, utf-8
    (a lone surrogate passes the default ``ensure_ascii`` encoding and fails only at the utf-8 step)."""
    try:
        json.dumps(segments, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except Exception:  # noqa: BLE001 - any encoding failure means "would not go out"
        return False
    return True


def _asr_body(asr: list[dict] | None) -> dict:
    """The ``asr`` key of a candidate_spoke body, only when there is something to send. Clamped to the contract's
    caps (30 segments, raw 4000 chars, 20 replacements per segment, 80 chars a side): the server trims too, this is
    defense in depth so an oversize payload never leaves the worker. Total, it never raises: a payload httpx would
    not encode (NaN score, non-str field, lone surrogate) loses only its unserializable segments, the good ones
    still go; with none left the turn goes without ``asr``."""
    if not asr:
        return {}
    try:
        trimmed = trim_asr(asr)
        if _asr_wire_ok(trimmed):
            return {"asr": trimmed}
        good = [seg for seg in asr if _asr_wire_ok(trim_asr([seg]))]
        logger.info("asr dropped: not serializable (%d of %d segments)", len(asr) - len(good), len(asr))  # counts only
        trimmed = trim_asr(good) if good else []
        return {"asr": trimmed} if trimmed and _asr_wire_ok(trimmed) else {}
    except Exception:  # noqa: BLE001 - audit data must never cost the candidate's turn: send it without
        logger.info("asr dropped: not serializable (%d segments)", len(asr))
        return {}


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

    async def _get(self, path: str, *, timeout: float | None = None) -> dict:
        async with httpx.AsyncClient(timeout=self._timeout if timeout is None else timeout, transport=self._transport) as client:
            r = await client.get(f"{self._base}{path}")
            r.raise_for_status()
            return r.json()

    async def vocabulary(self, interview_id: str) -> dict:
        """``GET /sessions/{id}/vocabulary``: ``{"interview_id", "phase", "terms"}``; raises on any failure."""
        return await self._get(f"/sessions/{interview_id}/vocabulary", timeout=VOCAB_TIMEOUT_S)

    async def create_session(self, body: dict) -> dict:
        return await self._post("/sessions", body)

    async def send(self, interview_id: str, event: dict) -> dict:
        return await self._post(f"/sessions/{interview_id}/events", event)


class OrchestratorDriver:
    """Turns candidate activity into Orchestrator events and runs the returned actions.

    Call ``bootstrap`` first: until it finishes, ticks are skipped and candidate turns wait.
    """

    def __init__(self, client, backend, interview_id: str, *, max_failures: int,
                 unreachable_s: float, reminding: asyncio.Event, user_busy: Callable[[], bool],
                 reminder_due: asyncio.Event | None = None,
                 agent_busy: Callable[[], bool] = lambda: False,
                 user_speaking: Callable[[], bool] | None = None,
                 user_stopped_at: Callable[[], float | None] | None = None,
                 stt_in_flight: Callable[[], int] | None = None,
                 clock: Callable[[], float] = time.monotonic, report_playout: bool = False,
                 on_vocabulary: Callable[[list[str]], Awaitable[None]] | None = None,
                 asr_in_flight: Callable[[], int] | None = None,
                 undelivered_finals: Callable[[], int] | None = None) -> None:
        self._client = client
        self._backend = backend
        self._id = interview_id
        self._max_failures = max_failures
        self._unreachable_s = unreachable_s
        self._reminding = reminding
        # G2-C: set by the proctoring wiring while a reminder is DEFERRED (waiting for the candidate's turn):
        # replies made meanwhile wait for it (_hold_for_reminder only; the cut classification keeps
        # reading ``reminding``). None (legacy path, tests): no deferral hold.
        self._reminder_due = reminder_due
        self._user_busy = user_busy
        self._agent_busy = agent_busy
        # G2: "speaking right now", "when the last speech stopped" (read on the SAME clock as ``clock``;
        # the worker's _UserBusy and this driver both use time.monotonic) and "STT requests running".
        # Without all three has_pending_turn falls back to ``user_busy``.
        self._user_speaking = user_speaking
        self._user_stopped_at = user_stopped_at
        self._stt_in_flight = stt_in_flight
        # R4b: ASR fixes running now (the fixer's own count). A turn being corrected is a real turn on its way,
        # so the replay of a cut reply waits for it like for the quiet tail (as it does for an STT request in flight).
        self._asr_in_flight = asr_in_flight
        # Live run g2: FINALs the voice agent yielded to LiveKit that no turn has delivered yet. LiveKit commits ~1.5 s
        # after the VAD end with the text it has; a FINAL that arrives right after forms a second turn. While it
        # waits there the answer is not complete, even though the first turn already closed ``_turn_has_text``.
        self._undelivered_finals = undelivered_finals
        self._clock = clock
        # R6: send agent_spoke when the agent finishes speaking, so the server counts the silence
        # window from then. Off by default (Claude chọn): the real worker turns it on.
        self._report_playout = report_playout
        self._reminded = False  # a proctor reminder spoke since the last event: report it on the next tick
        # M1 (Claude chọn): bumped for every response that carries a say (M6: not for ui-only ones); a cut
        # line is not replayed when a newer response arrived meanwhile (its lines are the current ones).
        self._responses = 0
        self._stale_gen: int | None = None  # G2-C: the response whose held line was dropped as stale
        self.session = None  # the LiveKit AgentSession, assigned once the room is joined
        self.ended = False  # stop forwarding events / speaking
        self.away = False  # R13: the network dropped, the candidate may come back (ticks paused)
        self._left_sent = False  # candidate_left reached the server and no rejoin since
        self._end_sent = False  # the backend end (or VoxHire's own end) is done: never twice
        self._end_task: asyncio.Task | None = None  # the (shielded) backend end, kept to be awaited
        self._healed = False  # I2: one self-heal rejoin per fall into disconnected
        self._terminal_seen = False  # a reply carried an end state: the call must end, whatever happens
        self._ui_off = False  # the backend has no ui-command endpoint (404): stop asking this session
        self._ready = asyncio.Event()  # set when bootstrap finishes (success or failed path)
        self._turn_failures = 0  # R6: consecutive candidate-turn failures
        self._tick_down_since: float | None = None  # R6: start of the current tick outage
        self._send_lock = asyncio.Lock()  # one event at a time to the server [Rv22]
        # S4: a candidate turn is "open" from its send (or the wait for bootstrap) until its response is
        # in hand; fragments that arrive meanwhile wait in the buffer and go out as one merged turn.
        self._turn_open = False
        self._merge_buf: list[str] = []
        self._merge_asr: list[dict] = []  # the held fragments' asr segments, in order (parallel to _merge_buf)
        # ASR fixer vocabulary: the session's terms fetched in the background (refresh_vocabulary), pushed to
        # ``on_vocabulary`` when they change; ``_bg`` keeps the fetch tasks alive until they finish.
        self._on_vocabulary = on_vocabulary
        self._vocab_terms: list[str] = []
        self._coding_seen = False
        self._coding_retries = 0  # re-arms of the coding fetch after a failure (at most VOCAB_CODING_RETRIES)
        self._boot_vocab_started = False  # the bootstrap fetch was started (once, as early as the sends allow)
        self._boot_vocab_retries = 0  # re-arms of the bootstrap fetch after a failure (at most VOCAB_BOOTSTRAP_RETRIES)
        self._boot_vocab_due = False  # a failed bootstrap fetch waits for the next response to try again
        self._vocab_lock = asyncio.Lock()  # one refresh at a time (fetch + push)
        self._bg: set[asyncio.Task] = set()
        self.last_said = ""  # the line the agent spoke last (the ASR fixer's "question")
        self._run_lock = asyncio.Lock()  # one action list at a time on the line
        # Called with every view the server returns (the worker mirrors progress and the HR
        # observer's question queue into the room). Must not block; failures are only logged.
        self.on_view: Callable[[dict], None] | None = None
        # R4: the candidate started speaking within MERGE_AFTER_REPLY_S of the agent's playback start and
        # cut the reply off: the next turn continues that answer (sent with merge). ``_cut_gap_s`` is the
        # measured gap (log only), ``_cut_seen_at`` when the cut was observed (for the expiry).
        self._continuation = False
        self._cut_gap_s = 0.0
        self._cut_seen_at = 0.0
        self._cut_candidate_at = 0.0  # when the candidate's speech that caused the cut began
        # R4 timing, once per reply: the first say of the response to a candidate turn was issued at
        # ``_reply_issued_at``; the agent really started playing at ``_reply_playing_at`` (first "speaking"
        # state after that; None -> the issue time stands in); ``_user_speaking_at`` is the latest time
        # the candidate's state turned "speaking". The agent wiring feeds the two via note_*_speaking.
        self._reply_issued_at: float | None = None
        self._reply_playing_at: float | None = None
        self._user_speaking_at: float | None = None
        # R4 expiry: the FIRST "speaking" since the previous candidate turn closed (a turn closes when
        # on_candidate_turn consumes it, when it is empty or dropped, and on drop / rejoin). A fragment
        # held for merging belongs to the same turn, so a hold does not reset it.
        self._turn_speech_at: float | None = None
        # a kept (non-hallucinated) transcript arrived for the open turn: its speech start is real
        self._turn_has_text = False
        # G2: when the last STT outcome (kept FINAL, dropped FINAL, empty segment) arrived (None: none yet);
        # speech that stopped before it already has its outcome, so the quiet window after it is no turn
        self._last_segment_outcome_at: float | None = None
        # R4b: ``(gen, [cut say, the says that were dropped after it])`` of the reply the candidate cut, kept
        # until a dropped / empty turn leaves them with nothing to continue; one check task waits for that.
        self._cut_reply: tuple[int, list[str]] | None = None
        self._cut_task: asyncio.Task | None = None
        self._cut_replaying = False  # the replay is speaking: a soft clear must not cancel its task
        self._cut_refusal = ""  # why the last replay attempt was refused by its guard ("" if it was not)
        self._say_cut_by_user = False  # the last say was cut by the candidate (not a reminder, not a window cut)

    # ----- R4 timing seam (called by the agent wiring on livekit state changes) -----

    def note_agent_speaking(self) -> None:
        """The agent's state turned "speaking": the first one after a reply's first say is its playback start."""
        if self._reply_issued_at is not None and self._reply_playing_at is None:
            self._reply_playing_at = self._clock()

    def note_user_speaking(self) -> None:
        """The candidate's state turned "speaking" (VAD start of speech)."""
        now = self._clock()
        self._user_speaking_at = now
        if self._turn_speech_at is None:  # only the first one since the last turn closed
            self._turn_speech_at = now

    def note_user_text(self) -> None:
        """A kept (non-hallucinated) FINAL transcript arrived: the speech so far is a real turn."""
        self._turn_has_text = True
        self._last_segment_outcome_at = self._clock()

    def _final_waiting(self) -> bool:
        """A FINAL was yielded to LiveKit and no turn has delivered it yet. Never raises: a failing hook counts as
        nothing waiting."""
        if self._undelivered_finals is None:
            return False
        try:
            return self._undelivered_finals() > 0
        except Exception:  # noqa: BLE001 - a hook must never break the pending-turn checks
            return False

    @property
    def turn_has_text(self) -> bool:
        """G2: a kept FINAL is in the open turn (it has not been sent yet), or one yielded to LiveKit is still
        waiting for its turn to be delivered."""
        return self._turn_has_text or self._final_waiting()

    def has_pending_turn(self) -> bool:
        """G2: the candidate has a turn a proctoring reminder must commit, not drop. Pending when: a kept
        FINAL is not sent yet; they speak now; an STT request is running (a segment is being transcribed);
        or they stopped a moment ago (quiet window) and no segment outcome (kept / dropped / empty) has
        come since (``>=``: no outcome yet counts as pending). Whether LiveKit already delivered an
        earlier segment does not matter: a later segment may still be on its way. A FINAL yielded to LiveKit
        and not delivered yet (``undelivered_finals``) keeps the turn pending whatever else says: it forms
        LiveKit's next turn (live run g2)."""
        if self._turn_has_text or self._final_waiting():
            return True
        if self._user_speaking is None or self._user_stopped_at is None or self._stt_in_flight is None:
            return self._user_busy()
        if self._user_speaking() or self._stt_in_flight() > 0:
            return True
        if not self._user_busy():  # outside the quiet window
            return False
        stopped, outcome = self._user_stopped_at(), self._last_segment_outcome_at
        return stopped is not None and (outcome is None or stopped >= outcome)

    def note_segment_empty(self) -> None:
        """A VAD segment ended with no transcript (a cough, a noise): it is not the start of the turn.
        With text already seen, or no start recorded, nothing to undo. A newer "speaking" than the
        recorded start (the next segment, already noted) becomes the start; otherwise the start is
        cleared and the next "speaking" sets it. ``_continuation`` is left alone: real speech soon after
        a cough still continues the cut answer. R4b: the replay check starts at the cut itself; this only
        makes sure one is pending (it re-arms after a quiet-wait that gave up)."""
        self._last_segment_outcome_at = self._clock()
        self._undo_turn_start()
        self._schedule_cut_check()

    def note_dropped_transcript(self) -> None:
        """R4b: a FINAL (or a whole turn) was filtered as an STT hallucination: it is not the start of the
        turn, like an empty segment. It no longer wipes ``_continuation`` (this also fixes the old leftover
        "on_drop clears the continuation when only one fragment is dropped"): real speech soon after still
        continues the cut answer; with silence the cut reply is replayed."""
        self._last_segment_outcome_at = self._clock()
        self._undo_turn_start()
        self._schedule_cut_check()

    def _undo_turn_start(self) -> None:
        at = self._turn_speech_at
        if self._turn_has_text or at is None:
            return
        user_at = self._user_speaking_at
        self._turn_speech_at = user_at if user_at is not None and user_at > at else None

    def _close_turn_speech(self) -> None:
        self._turn_speech_at = None
        self._turn_has_text = False

    def note_dropped_turn(self) -> None:
        """R4b: a whole turn was filtered as a hallucination (``on_user_turn_completed``). Every FINAL of it
        already passed the stt_node, so ``_turn_has_text`` is set and the start was kept: both are stale
        now. The turn closes (its speech start is void, so a real turn later than CONTINUATION_TTL_S after
        the cut is not merged), ``_continuation`` stays, and the cut reply is replayed if it stays quiet."""
        self._close_turn_speech()
        self._schedule_cut_check()

    # ----- R4b: replay of a reply cut by a hallucinated / empty turn -----

    def _clear_cut(self, *, force: bool = False) -> None:
        """Forget the cut reply and cancel a check still waiting. A replay already speaking is only
        cancelled with ``force`` (the call ended)."""
        self._cut_reply = None
        task = self._cut_task
        if task is not None and not task.done() and task is not asyncio.current_task() \
                and (force or not self._cut_replaying):
            task.cancel()

    def _stt_busy(self) -> bool:
        """R4b: the candidate's answer is still on its way: an STT request is running (``stt_in_flight``, which
        the worker wiring already adds the fixer's count to) or an ASR fix is (``asr_in_flight``). A boolean, so
        the hooks never double count. A FINAL yielded to LiveKit and not delivered yet (``undelivered_finals``) is
        a real answer on its way too. Never raises: a failing hook counts as not busy."""
        for hook in (self._stt_in_flight, self._asr_in_flight, self._undelivered_finals):
            if hook is None:
                continue
            try:
                if hook() > 0:
                    return True
            except Exception:  # noqa: BLE001 - a hook must never break the replay check
                pass
        return False

    def _cut_pending(self) -> bool:
        return self._continuation and self._cut_reply is not None

    def _schedule_cut_check(self, grace: float | None = None) -> None:
        """One check task at a time: after the grace, replay the cut reply if the candidate stayed quiet."""
        if self.ended or not self._cut_pending():
            return
        if self._cut_task is not None and not self._cut_task.done():
            return  # already waiting
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller outside the event loop): nothing to schedule on
            return
        wait = CUT_RECOVERY_GRACE_S if grace is None else grace
        self._cut_task = loop.create_task(self._cut_check(wait))

    @_never_raise
    async def _cut_check(self, grace: float) -> None:
        loop = asyncio.get_running_loop()
        await asyncio.sleep(grace)
        # user_busy outlasts the grace: wait for the quiet, but stop at once when real speech settles it.
        # F1: a speaking proctoring reminder is waited for apart (mic locked, nothing ages meanwhile): its
        # time (``held``) is bounded by _REMINDING_MAX_S, counts neither toward the quiet cap nor the TTL.
        # A reminder inside the grace sleep above is not counted (at most the grace: negligible vs the TTL)
        busy = held = 0.0
        while True:
            last = loop.time()
            while self._cut_pending() and not self._turn_has_text and not self.ended and not self.away:
                reminding = self._reminding.is_set()
                if reminding:
                    if held >= _REMINDING_MAX_S:
                        break
                elif not (self._user_busy() or self._stt_busy()) or busy >= CUT_RECOVERY_BUSY_MAX_S:
                    break
                await asyncio.sleep(_CUT_POLL_S)
                now = loop.time()
                if reminding:
                    held += now - last
                else:
                    busy += now - last
                last = now
            if await self._replay_cut(held_s=held):
                return
            # a reminder that started while the replay waited for the line made the guard refuse "reminding":
            # wait for it too (same cap), then try again. Any other refusal ends the check: it would only
            # repeat. (Only while the wait loop above would sleep again: ended/away/text end the check, so
            # a retry never spins without an await.)
            if (self._cut_refusal != "reminding" or not self._cut_pending() or not self._reminding.is_set()
                    or self._turn_has_text or self.ended or self.away or held >= _REMINDING_MAX_S):
                return

    async def _replay_cut(self, held_s: float = 0.0) -> bool:
        """Play the cut reply again, once, when nothing real followed the cut. The conditions are checked
        under the run lock (``guard``), so a response that lands while this waits for the line wins (M1).
        ``held_s`` is the time the check spent waiting for a reminder: it does not age the cut (F1).
        Not a reply (``reply=False``): no new merge window. True when it ran."""
        cut = self._cut_reply
        if cut is None:
            return False
        gen, texts = cut
        started = False
        self._cut_refusal = ""

        def guard() -> bool:
            nonlocal started
            self._cut_refusal = ""
            now_cut = self._cut_reply
            if (now_cut is not None and self._continuation
                    and self._clock() - self._cut_seen_at - held_s > CONTINUATION_TTL_S):
                # M3: past the continuation window the replay would answer a stale moment: no replay. The
                # continuation stays: on_candidate_turn applies the merge TTL from the speech start, and a
                # long real answer (several segments, a late hook) must still merge
                self._cut_reply = None
                self._cut_refusal = "ttl"
                logger.info("cut reply not replayed: ttl")
                return False
            if now_cut is None:
                return False  # another path already settled it (and logged why)
            # F1: one INFO line with a short reason code (no text) when the replay is refused
            if now_cut[0] != gen or gen != self._responses:
                reason = "newer"
            elif not self._continuation:
                reason = "closed"  # a turn already consumed the continuation
            elif self._turn_has_text:
                reason = "text"
            elif self.ended:
                reason = "ended"
            elif self.away:
                reason = "away"
            elif self._reminding.is_set():
                reason = "reminding"  # before "busy": the candidate's busy tail may be on while it plays
            elif self._user_busy() or self._stt_busy():
                reason = "busy"
            else:
                reason = ""
            if reason:
                self._cut_refusal = reason
                logger.info("cut reply not replayed: %s", reason)
                return False
            started = True
            self._continuation = False
            self._close_turn_speech()
            self._cut_reply = None  # once only
            self._cut_replaying = True
            logger.info("cut reply replayed after a dropped or empty turn (%d says)", len(texts))
            return True

        spoke = False
        try:
            spoke = await self.run([{"say": t} for t in texts], gen=gen, reply=False, guard=guard,
                                   stop_on_cut=True)
        finally:
            self._cut_replaying = False
        if spoke and self._report_playout and not self.ended:  # R6: as ``_handle`` does, off the run lock
            if await self._send_and_handle({"type": "agent_spoke"}):
                self._reminded = False
        return started

    # ----- events -----

    async def _post(self, event: dict) -> dict:
        """Send without the lock (caller holds it). Any answer proves the server is reachable."""
        resp = await self._client.send(self._id, event)
        self._tick_down_since = None  # R6: an outage is "failing continuously"
        return resp

    async def _send(self, event: dict) -> dict:
        async with self._send_lock:
            return await self._post(event)

    async def _post_retry(self, event: dict) -> dict:
        """Bootstrap send: one retry after a pause; raises if it fails twice."""
        try:
            return await self._post(event)
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator %s failed, retrying: %s", event["type"], exc)
            await asyncio.sleep(BOOTSTRAP_RETRY_S)
            return await self._post(event)

    async def start(self, body: dict) -> dict:
        """Create the session; two attempts, then ``OrchestratorUnavailable`` (R12)."""
        last: Exception | None = None
        for attempt in range(2):
            try:
                return await self._client.create_session(body)
            except Exception as exc:  # noqa: BLE001 - any failure counts as "unreachable"
                last = exc
                logger.warning("orchestrator create_session attempt %d failed: %s", attempt + 1, exc)
                if attempt == 0:
                    await asyncio.sleep(START_RETRY_S)
        raise OrchestratorUnavailable(str(last)) from last

    async def _handle(self, resp: dict, *, speak: bool = True, heal: bool = True,
                      reply: bool = False) -> None:
        """Run a response's actions; R21: an end state always ends the call, once.

        I2: ``disconnected`` while the candidate is present (a stale candidate_left landed after
        the rejoin) is healed with one candidate_rejoined. ``heal=False`` for replies where
        ``disconnected`` is expected (the left of a drop or of a bootstrap). ``reply=True`` marks the
        response to a candidate turn (R4): only its lines can make the next turn a continuation, and only
        when the response is a plain reply (``mergeable``)."""
        self._notify_view(resp)
        if resp.get("rejected"):
            logger.info("orchestrator rejected: %s", resp["rejected"])
        if resp.get("state") == "in_coding" and not self._coding_seen:
            self._coding_seen = True  # the coding part adds terms (the problem's): fetch them
            self._refresh_vocabulary_soon(coding=True)
        if self._boot_vocab_due and not self._vocab_terms:  # a failed bootstrap fetch: this response retries it
            self._boot_vocab_due = False
            self._refresh_vocabulary_soon(bootstrap=True)
        if resp.get("state") in END_STATES:
            self._terminal_seen = True  # before the actions: a cancel mid-say must not lose the end
        if any("say" in a for a in resp.get("actions") or []):
            self._responses += 1
            self._clear_cut()  # R4b: a newer response: the cut lines are stale (M1)
        actions = resp.get("actions") or []
        spoke = await self.run(actions, speak=speak, gen=self._responses, reply=reply and mergeable(actions))
        if spoke and self._report_playout and not self.ended:
            # R6: failure is harmless, it is optional; M5: this report also covers a past reminder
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

    async def _send_and_handle(self, event: dict, *, speak: bool = True) -> bool:
        """Send, then run the response. False if the send failed (nothing ran)."""
        try:
            resp = await self._send(event)
        except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
            logger.warning("orchestrator %s failed: %s", event["type"], exc)
            return False
        await self._handle(resp, speak=speak)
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
        self._start_bootstrap_vocabulary()  # nothing was sent (precheck, quiz) or the sends failed: still fetch

    async def _bootstrap(self, view: dict) -> None:
        state = view.get("state")
        if state in END_STATES:
            await self.run([{"end": True}])
            return
        if state == "scheduled":
            events = ["candidate_joined"]
        elif state == "disconnected":
            events = ["candidate_rejoined"]
        elif state in ("in_qa", "in_coding", "in_closing"):
            # R20: the previous worker died mid-session; leave then rejoin so the server
            # repeats the open question (and the screen) as it does for any rejoin
            # (M2: the closing part too, where the rejoin re-invites the candidate's questions).
            events = ["candidate_left", "candidate_rejoined"]
        else:
            return  # precheck / in_quiz: wait for the front end (or the server's glue)
        responses: list[dict] = []
        try:
            async with self._send_lock:  # nothing slips in between left and rejoined
                for kind in events:
                    resp = await self._post_retry({"type": kind})
                    responses.append(resp)
                    if resp.get("state") in END_STATES:
                        break  # the session is over: no point in rejoining
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator bootstrap failed: %s", exc)
            if self.ended:  # the candidate already left: nobody to tell
                return
            await self.run([{"say": FAILED_LINE}, {"end": True}])
            return
        # M-3: the worker's own sends have returned (the GET waits for the server's session lock), and the greeting
        # below has not started playing: the fetch runs during it, as a background task that never blocks
        self._start_bootstrap_vocabulary()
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
        self._continuation = False  # R4: whatever was cut before the drop is over
        self._close_turn_speech()
        self._clear_cut()
        if not self.ended:
            await self._send_and_handle({"type": "candidate_rejoined"})

    @_never_raise
    async def on_mic(self, muted: bool) -> None:
        """S2: the candidate muted / unmuted their own mic: raw state to the server (it owns the rules).
        Dropped while away or after the end; the worker reports the mic again after a rejoin."""
        if self.ended or self.away:
            return
        await self._wait_ready()
        if self.ended or self.away:
            return
        await self._send_and_handle({"type": "candidate_mic", "muted": muted})

    @_never_raise
    async def on_dropped(self) -> None:
        """Network dropped, the room is still open (R13): tell the server, but do not end."""
        if self.ended:
            return
        self.away = True  # at once: ticks pause while candidate_left is in flight
        self._continuation = False  # R4: the answer they were continuing is gone with the connection
        self._close_turn_speech()
        self._clear_cut()
        try:
            async with self._send_lock:
                resp = await self._post({"type": "candidate_left"})
                self._left_sent = True  # inside the lock: a close in flight must not send it twice
        except Exception as exc:  # noqa: BLE001 - on_session_closed sends it again
            logger.warning("orchestrator candidate_left failed: %s", exc)
            return
        await self._handle(resp, heal=False)  # R21: a terminal reply still ends

    @_never_raise
    async def on_window_expired(self, *, retry_s: float = EXPIRY_RETRY_S,
                                cap_s: float = EXPIRY_CAP_S) -> None:
        """The rejoin window ran out while away: tick so the server FSM fires its deadline (ticks
        are paused while away). I3: a reply still ``disconnected`` means the server's deadline is
        not due yet, so tick again every ``retry_s`` up to ``cap_s``. A terminal reply ends the
        call as any server-driven end. Not through ``tick_once``: the room is empty."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + cap_s
        while not self.ended:
            try:
                resp = await self._send({"type": "tick"})
            except Exception as exc:  # noqa: BLE001 - unreachable: try again until the cap
                logger.warning("orchestrator tick failed: %s", exc)
            else:
                await self._handle(resp, speak=False, heal=False)  # no speech, no rejoin: away
                if resp.get("state") != "disconnected":
                    return
            if loop.time() + retry_s > deadline:
                break
            await asyncio.sleep(retry_s)
        if not self.ended:
            logger.warning("interview %s: still disconnected %.0f s after the rejoin window; "
                           "giving up", self._id, cap_s)

    def _start_bootstrap_vocabulary(self) -> None:
        """The bootstrap fetch, once: from ``_bootstrap`` right after its sends (before the greeting plays), or
        from ``bootstrap`` when there was nothing to send."""
        if self._boot_vocab_started:
            return
        self._boot_vocab_started = True
        self._refresh_vocabulary_soon(bootstrap=True)

    def _refresh_vocabulary_soon(self, *, coding: bool = False, bootstrap: bool = False) -> None:
        """Fetch the vocabulary as a background task: never on a turn's path (the GET waits for the session
        lock behind a running turn on the server, contract 3.5). Only called once the worker's own send has
        returned. No ``on_vocabulary``: nothing to feed, no GET. ``coding`` / ``bootstrap``: the fetch for the
        coding part / the first one of the session, each re-armed (at most ``VOCAB_CODING_RETRIES`` /
        ``VOCAB_BOOTSTRAP_RETRIES`` times) when it fails, so a tick that held the server lock past the deadline
        does not cost the terms for the whole session."""
        if self._on_vocabulary is None or self.ended:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._vocabulary_task(coding, bootstrap))
        except RuntimeError:  # no loop (a sync caller): nothing to schedule on
            return
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    @_never_raise
    async def _vocabulary_task(self, coding: bool, bootstrap: bool = False) -> None:
        done = await self._refresh_vocabulary()
        if coding and not done and self._coding_retries < VOCAB_CODING_RETRIES:
            self._coding_retries += 1
            self._coding_seen = False  # the next in_coding response tries again
        if bootstrap and not done and not self._vocab_terms and self._boot_vocab_retries < VOCAB_BOOTSTRAP_RETRIES:
            self._boot_vocab_retries += 1
            self._boot_vocab_due = True  # the next response tries again (only while no terms are loaded)

    @_never_raise
    async def refresh_vocabulary(self) -> None:
        """Fetch the session vocabulary; changed terms go to ``on_vocabulary``. The vocabulary is optional: it
        has a hard total deadline (httpx's own timeout is per phase) and any failure keeps the old terms."""
        await self._refresh_vocabulary()

    async def _refresh_vocabulary(self) -> bool:
        """True when nothing is left to do (applied, unchanged, no ``on_vocabulary``, or a 404: an old server
        without the endpoint); False after a failure worth retrying. Refreshes run one at a time, so an older,
        slower fetch can never be applied after a newer one."""
        if self._on_vocabulary is None:
            return True
        async with self._vocab_lock:
            try:
                data = await asyncio.wait_for(self._client.vocabulary(self._id), VOCAB_TIMEOUT_S)
                terms = data.get("terms") if isinstance(data, dict) else None
                if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
                    raise ValueError("terms is not a list of strings")  # a bad shape is a failed fetch
                if terms != self._vocab_terms:
                    await self._on_vocabulary(terms)
                    self._vocab_terms = terms
            except Exception as exc:  # noqa: BLE001 - optional: keep the old terms; the type only, never a message
                logger.warning("vocabulary fetch failed: %s", type(exc).__name__)
                return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404
        return True

    def _drop_held(self) -> None:
        """Forget the fragments waiting to be merged (their turn failed or the call ended)."""
        if self._merge_buf:
            logger.info("held candidate text dropped (%d chars)", sum(len(t) for t in self._merge_buf))
        self._merge_buf.clear()
        self._merge_asr.clear()

    @_never_raise
    async def on_candidate_turn(self, text: str, asr: list[dict] | None = None) -> None:
        """``asr``: what the ASR fixer changed in this turn's segments (audit trail for the server)."""
        if self.ended or not text.strip():
            if not self.ended and self._cut_pending():
                # R4b: an empty turn is not a reason to forget the cut reply. The check scheduled at the cut
                # decides (it waits for the quiet and for a speaking reminder); make sure one is pending.
                self._undo_turn_start()
                self._schedule_cut_check(0.0)
                return
            self._continuation = False  # R4: the cut led to no turn
            self._close_turn_speech()  # the turn closed empty: the next speech starts a new one
            self._clear_cut()
            return
        if self._turn_open:  # S4: a reply is still being made: this is part of the same utterance
            self._merge_buf.append(text)
            self._merge_asr.extend(asr or [])
            # G2-C: the held text is already taken by the merge, so it is no unsent FINAL any more. A stale
            # flag made a later reminder wait the full bound, then commit with timeout 0 and drop the
            # segment in flight. Not _close_turn_speech(): R4 keeps _turn_speech_at across holds on purpose.
            self._turn_has_text = False
            logger.info("candidate turn held for merging (%d chars)", len(text))  # length only
            return
        merge = self._continuation  # R4: read now, a later cut belongs to the next reply
        self._continuation = False
        turn_at = self._turn_speech_at
        self._close_turn_speech()  # this turn closes: the next starts afresh
        if merge:
            # the expiry counts to when the turn's speech STARTED, not to when it arrived and not to its
            # last segment: a long answer with pauses (several "speaking" events) is still the
            # continuation. The start is the first "speaking" since the previous turn closed, when it is
            # not older than the speech that caused the cut; with none, the arrival time stands in.
            started = turn_at if turn_at is not None and turn_at >= self._cut_candidate_at else self._clock()
            if started - self._cut_seen_at > CONTINUATION_TTL_S:
                logger.info("continuation expired: the next speech began more than %.0f s after the cut",
                            CONTINUATION_TTL_S)
                merge = False
        self._turn_open = True  # before the wait: a fragment arriving during bootstrap merges too
        try:
            await self._wait_ready()  # never drop the utterance: wait for bootstrap
            if self.ended:
                return
            logger.info("candidate turn sent (%d chars)", len(text))  # I3: length only, never the words
            resp = await self._send_turn(text, merge=merge, asr=asr)
        finally:
            if self._turn_open:  # every normal path closed it already; this covers an exception / cancel
                self._turn_open = False
                self._drop_held()
        if resp is None:
            return await self._turn_failed()
        resp, merge_failed = resp
        await self._handle(resp, reply=True)
        if merge_failed:
            return await self._turn_failed()
        self._turn_failures = 0

    async def _send_turn(self, text: str, merge: bool = False,
                         asr: list[dict] | None = None) -> tuple[dict, bool] | None:
        """Send the turn, then each merged continuation, under one hold of the send lock.

        Returns ``(response, False)``, ``(held response, True)`` when a merge send failed, or None when
        the first send failed. The window closes in the same synchronous step that finds the buffer
        empty, so a fragment is either in the buffer being merged or starts its own turn. ``merge`` marks
        the first send as the continuation of the previous turn (R4)."""
        started = self._clock()
        fragments = 1
        body = {"type": "candidate_spoke", "text": text, **({"merge": True} if merge else {}), **_asr_body(asr)}
        async with self._send_lock:
            try:
                resp = await self._post(body)
            except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
                logger.warning("orchestrator candidate_spoke failed: %s", exc)
                self._turn_open = False
                self._drop_held()
                return None
            if merge:  # R4: say what the server did, not what we hoped (no text in either line)
                if resp.get("retracted"):
                    logger.info("candidate turn merged after reply started (%.1f s)", self._cut_gap_s)
                else:
                    logger.info("candidate turn merge refused by the server")
            while self._merge_buf:
                held, self._merge_buf = self._merge_buf, []
                held_asr, self._merge_asr = self._merge_asr, []
                fragments += len(held)
                merge_body = {"type": "candidate_spoke", "text": " ".join(held), "merge": True, **_asr_body(held_asr)}
                try:
                    nxt = await self._post(merge_body)
                except Exception as exc:  # noqa: BLE001 - the held response is still the answer so far
                    logger.warning("orchestrator candidate_spoke (merge) failed: %s", exc)
                    self._turn_open = False
                    self._drop_held()
                    return resp, True
                resp = supersede(resp, nxt)
            self._turn_open = False  # no await since the empty check above
        merged = f" (merged {fragments} fragments)" if fragments > 1 else ""
        logger.info("candidate turn answered in %.1f s%s", self._clock() - started, merged)  # no text
        return resp, False

    async def _turn_failed(self) -> None:
        """R6: failures 1..max say sorry, the next one ends; nothing when the candidate already left."""
        if self.ended:  # candidate left meanwhile: no apology, no worker-decided end
            return
        self._turn_failures += 1
        if self._turn_failures <= self._max_failures:
            await self.run([{"say": APOLOGY}])
        else:
            await self.run([{"end": True}])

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
        # R6: the first tick after a reminder reports the playout instead (Claude chọn: the window
        # counts again from the end of the reminder, wider than freezing it)
        event = {"type": "agent_spoke"} if self._reminded else {"type": "tick"}
        if await self._send_and_handle(event):
            self._reminded = False
            return
        if self.ended:  # the candidate left meanwhile: no worker-decided end
            return
        now = self._clock()
        if self._tick_down_since is None:
            self._tick_down_since = now
        if now - self._tick_down_since >= self._unreachable_s:  # R6: silent until it lasts
            await self.run([{"end": True}])

    @_never_raise
    async def on_session_closed(self) -> None:
        """The candidate left the room: tell the server unless the call already ended."""
        was_ended = self.ended
        self.ended = True  # at once: stop forwarding; a terminal response in flight still ends
        self._ready.set()
        self._clear_cut(force=True)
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
        self._clear_cut(force=True)

    # ----- actions -----

    async def run(self, actions: list[dict], *, speak: bool = True, gen: int | None = None,
                  reply: bool = False, guard: Callable[[], bool] | None = None,
                  stop_on_cut: bool = False) -> bool:
        """Run actions in order. ``speak=False`` drops say/switch_mode/ui (nobody in the room).
        ``reply=True``: these answer a candidate turn (R4). ``guard`` (R4b) is asked once the line is ours;
        False runs nothing. ``stop_on_cut`` (R4b replay): a say the candidate cuts drops the remaining says,
        as a cut reply does. True when at least one ``say`` was played."""
        spoke = False
        gen = self._responses if gen is None else gen  # taken before waiting for the lock
        async with self._run_lock:
            if guard is not None and not guard():
                return False
            skip = False  # after a failed say the rest is dropped, but an end still goes through
            skip_say = False  # R4: after a reply the candidate cut, only the remaining says are dropped
            if reply:
                self._reply_issued_at = self._reply_playing_at = None  # a new reply: its own window
                self._clear_cut()  # R4b: the reply it replaces is not replayed
            for i, action in enumerate(actions):
                if action.get("end"):
                    if not self._end_sent:
                        self._end_sent = self.ended = True
                        await self._backend_end()
                    continue
                if skip or self.ended or not speak:
                    continue
                if "say" in action:
                    if skip_say:
                        continue
                    self._say_cut_by_user = False
                    played = await self._say(action["say"], gen, reply)
                    spoke = spoke or played
                    if stop_on_cut and self._say_cut_by_user:
                        skip_say = True  # no new continuation: the candidate's next turn is a plain turn
                    if not played:
                        if reply and self._continuation:
                            skip_say = True
                            # R4b: keep the cut say and the says dropped after it, for a possible replay
                            self._cut_reply = (gen, [action["say"]]
                                               + [a["say"] for a in actions[i + 1:] if "say" in a])
                            # a cut with no hook after it (a cough: livekit drops empty recognitions with no
                            # event) must still be replayed: the check starts at the cut, not at a hook
                            self._schedule_cut_check()
                        else:
                            skip = True
                elif "switch_mode" in action:
                    await self._backend.switch_mode(self._id, action["switch_mode"])
                elif "ui" in action:
                    await self._ui(action["ui"])
                else:
                    logger.warning("unknown orchestrator action: %s", action)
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

    async def _hold_for_reminder(self) -> bool:
        """R19: a proctoring reminder holds the line, for at most ``_REMINDING_MAX_S``. G2-C: also while a
        reminder is deferred (``reminder_due``): the reply made meanwhile waits for it instead of starting
        and being cut. Only this hold reads ``reminder_due``: whether a cut was the candidate's or the
        reminder's is still decided by ``reminding`` alone.

        G2-C: the due hold applies only while the candidate is NOT speaking (re-checked on every poll;
        ``reminding`` holds unconditionally). A reply the candidate talks over must be able to play and be
        cut, so R4 merges their next part; holding it would send the next part as a separate turn.
        ``_REMINDING_MAX_S`` is one budget for the deferral (up to ``_PROCTOR_DEFER_MAX_S``) and the
        reminder together. True when the hold waited at all."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _REMINDING_MAX_S
        waited = False
        while self._reminding.is_set() or self._due_hold():
            if loop.time() >= deadline:
                logger.warning("proctoring reminder held the line over %.0f s; speaking anyway",
                               _REMINDING_MAX_S)
                return True
            waited = True
            await asyncio.sleep(_REMINDING_POLL_S)
        return waited

    def _due_hold(self) -> bool:
        """G2-C: a reminder is deferred and the candidate is quiet (no ``user_speaking`` hook: hold)."""
        due = self._reminder_due
        if due is None or not due.is_set():
            return False
        return not (self._user_speaking is not None and self._user_speaking())

    def _cut_window(self, reply: bool) -> tuple[float, float] | None:
        """``(gap, candidate_start)``: seconds from the reply's playback start to the candidate starting
        to speak, and when that was; None when this say is not part of a reply. Fallbacks: no "speaking"
        state seen -> the first say's issue time; no candidate "speaking" since then -> now (when the cut
        was observed). A candidate who began between the say call and the playback start is a gap of 0."""
        issued = self._reply_issued_at
        if not reply or issued is None:
            return None
        started = self._reply_playing_at if self._reply_playing_at is not None else issued
        user_at = self._user_speaking_at
        candidate = user_at if user_at is not None and user_at >= issued else self._clock()
        return max(0.0, candidate - started), candidate

    async def _say(self, text: str, gen: int | None = None, reply: bool = False) -> bool:
        """Speak and wait until played out. False when the session is gone [Rv21], or (R4) when the
        candidate started speaking within MERGE_AFTER_REPLY_S of the reply's playback start and cut it
        off: they were only pausing, so the response's remaining says are dropped and their next turn is
        sent as a continuation. The window is measured once per reply (its first say), not per say.

        R8: a line a proctoring reminder cut off is played again once, after the reminder."""
        for attempt in range(2):
            waited = await self._hold_for_reminder()
            if self.ended:  # the call ended while we waited
                return False
            if attempt == 1 and gen is not None and self._responses != gen:
                logger.info("cut line not replayed: newer response pending")  # M1
                return True
            # G2-C: a line that waited for a reminder is stale when the server moved on meanwhile (also the
            # R4b replay, whose guard passed before the wait). The rest of that response is stale too:
            # ``_stale_gen`` remembers it, as the next say of it no longer waits.
            if attempt == 0 and gen is not None and (waited or self._stale_gen == gen):
                if self._responses != gen:
                    self._stale_gen = gen
                    logger.info("held line not played: newer response pending")
                    return True
            try:
                if self.session is None:
                    raise RuntimeError("no session")
                if reply and self._reply_issued_at is None:
                    self._reply_issued_at = self._clock()  # first say of this reply
                self.last_said = text
                handle = self.session.say(text, allow_interruptions=True)  # R7
                await handle.wait_for_playout()
            except RuntimeError as exc:
                logger.warning("say skipped (session closed): %s", exc)
                return False
            if not handle.interrupted:
                return True
            if not self._reminding.is_set():  # the candidate talked over it: their turn is next
                window = self._cut_window(reply)
                if window is not None and window[0] <= MERGE_AFTER_REPLY_S:
                    gap, self._cut_candidate_at = window
                    # the turn's speech starts at the speech that cut the reply (when a real "speaking"
                    # event gave it); anything recorded before the cut (a noise, a turn already
                    # consumed) does not belong to this turn
                    user_at, issued = self._user_speaking_at, self._reply_issued_at
                    self._close_turn_speech()
                    if user_at is not None and issued is not None and user_at >= issued:
                        self._turn_speech_at = self._cut_candidate_at
                    self._continuation, self._cut_gap_s, self._cut_seen_at = True, gap, self._clock()
                    logger.info("reply cut off by the candidate %.1f s after playback began: "
                                "their next turn may continue the answer", gap)
                    return False
                logger.info("say cut off by the candidate speaking: not replayed")
                self._say_cut_by_user = True
                return True
            if attempt == 1:
                logger.warning("say cut off by a proctoring reminder again: not replayed twice")
                return True
            logger.warning("say cut off by a proctoring reminder: replaying once after it")
        return True  # unreachable: the loop returns on its last attempt
