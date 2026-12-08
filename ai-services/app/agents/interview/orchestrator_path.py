"""Voice worker side of the AI Orchestrator: send events, run the actions that come back.

The worker knows no FSM rule (what to say, when a part ends, how a rejoin goes): it forwards what
the candidate does as events and carries out ``say`` / ``switch_mode`` / ``ui`` / ``end`` in the order
the server returns them.
"""

import asyncio
import functools
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Literal

import httpx

from app.contracts import INTERVIEWER_ID_PATTERN, trim_asr
from app.orchestrator.actions import END_STATES, failed_line

logger = logging.getLogger(__name__)

APOLOGY = "Xin lỗi, mình gặp chút trục trặc. Bạn nói lại giúp mình nhé?"  # (Claude chọn)
APOLOGY_EN = "Sorry, I ran into a small problem. Could you say that again?"
START_RETRY_S = 1.0  # R12: pause between the two create_session attempts
END_RETRY_S = 1.0  # a backend end that returned False is retried once after this pause
# I2: ui:problem is the backend's only sync point for current_problem_index, so a ui command that
# failed (False: 5xx, timeout) is retried once after this pause; a 404 (None) is not.
UI_RETRY_S = 0.5  # (Claude chọn)
BOOTSTRAP_RETRY_S = 1.0  # a failed bootstrap send is retried once after this pause
VOCAB_TIMEOUT_S = 2.0  # the session vocabulary is optional: a slow Orchestrator must not hold the worker (Claude chọn)
VOCAB_CODING_RETRIES = 2  # a failed coding-part fetch is tried again on later in_coding responses, this often (Claude chọn)
VOCAB_BOOTSTRAP_RETRIES = 2  # same for the bootstrap (Q&A) fetch, on later responses, while no terms are loaded (Claude chọn)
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
# R4c: the reply to a turn arrives (~2 s of Orchestrator / LLM) while the candidate, who only paused, has spoken
# again since the turn closed and still is (livekit "speaking", the STT stream's VAD segment still open, an STT
# request for it running, or its text on the way). It is not played over them: it is held like a reply cut at once
# (gap 0, R4), so their next turn goes out with merge, and replayed once by R4b when that speech brings nothing real.
# A silent candidate (user_busy's quiet tail included) hears the reply at once, as before. Not held: a reply that
# changes the part (new state, or a new current coding problem): the server could not take it back. A held reply
# (never heard) is released by the signals that held it, not by user_busy's quiet tail: a segment coming back empty or
# dropped, an empty turn, or the words LiveKit lost (``note_turn_lost``), check at once, without the grace.
# R4c: the ttl of every held, never-played reply, measured from the hold, in place of CONTINUATION_TTL_S (the
# candidate never heard the question: better late than silent); past it the replay guard refuses it ("ttl"), so a
# late hook cannot ask it arbitrarily late. A reply the candidate cut keeps CONTINUATION_TTL_S.
HELD_REPLY_MAX_S = 30.0  # (Claude chọn)
# R4b / R4c: a check refused "busy" looks again after the grace while the reply is pending (no hook may follow: a
# noise LiveKit drops silently, an undelivered FINAL that expires). The replay guard ends it with "ttl" (after
# CONTINUATION_TTL_S, or HELD_REPLY_MAX_S for a held reply); this cap on the task's own clock ends each check task's
# re-checks in any case (a later hook may start a new one, still under the guard).
CUT_RECHECK_MAX_S = CONTINUATION_TTL_S  # (Claude chọn)
# C1: end states after which the worker leaves but does not end the backend interview: the candidate left and
# did not come back, so HR decides (a clean leave and a network drop behave the same).
NO_BACKEND_END = frozenset({"awaiting_hr"})
# F1 (v2, screening/ai): while a tick is held back (the candidate or the AI is speaking) the worker would send nothing
# for tens of seconds, and the server reads that as a lost worker (spec 3.6, 15 s). After this long without any call
# it reads the session with the worker key instead: a sighting of the worker, no event, no FSM effect.
KEEPALIVE_S = 5.0  # (Claude chọn)
KEEPALIVE_POLL_S = 1.0  # how often the keepalive loop looks at the clock (Claude chọn)
OBSERVED_TEXT_MAX = 4000  # InterviewerSpoke.text
OBSERVED_NAME_MAX = 200  # InterviewerSpoke.name
_INTERVIEWER_ID = re.compile(INTERVIEWER_ID_PATTERN)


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


def _why(exc: Exception) -> str:
    """What to log about a failed call: the class and, for an HTTP answer, its status; never the message (it can
    carry a URL) and never the body."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"{type(exc).__name__}({status})" if status is not None else type(exc).__name__


def v2_bootstrap_events(state: str, silent: bool, t0: float | None) -> list[dict]:
    """The events a v2 worker sends first, by the state it finds (spec 11.9, R20); ``silent`` is oa / quan_sat.

    screening/ai: as v1 (a new worker mid-session leaves and rejoins so the server repeats the open question).
    oa / quan_sat: nobody is told the candidate left; one ``tick`` is enough to clear ``worker_lost``, also in the
    quiz. Nothing in ``precheck`` (the front end drives it) and nothing in an end state (the worker just leaves).
    ``t0`` (the room's proctor origin) goes into ``candidate_joined`` only when known."""
    if state in END_STATES:
        return []
    if state == "scheduled":
        return [{"type": "candidate_joined", **({"t0": t0} if t0 is not None else {})}]
    if state == "disconnected":
        return [{"type": "candidate_rejoined"}]
    if state in ("in_qa", "in_coding", "in_closing"):
        if silent:
            return [{"type": "tick"}]
        return [{"type": "candidate_left"}, {"type": "candidate_rejoined"}]
    if state == "in_quiz":
        return [{"type": "tick"}] if silent else []
    return []  # precheck and anything unknown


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


def _speech_body(started_at: float | None, now: float) -> dict:
    """The ``speech_s`` key of a candidate_spoke body: how long the candidate had been speaking (since their first
    "speaking" of the turn) when it goes out. A duration, not a time: the Orchestrator subtracts it from its own clock, so
    the two machines' clocks never meet. Nothing to send without a start, or with one in the future (a clock that went
    backwards); the Orchestrator drops an impossible value anyway, this only keeps the body honest."""
    if started_at is None or now < started_at:
        return {}
    return {"speech_s": round(now - started_at, 2)}


def _parts_body(texts: list[str], refs: list[str | None]) -> dict:
    """``parts`` of a candidate_spoke: one piece per committed turn it carries (its ref, its text as sent), in order,
    so the pieces joined with a space are the event's text. None at all when no piece has a ref (report STT off)."""
    if not any(refs):
        return {}
    return {"parts": [{"ref": ref, "text": text} for text, ref in zip(texts, refs)]}


def _never_raise(fn):
    """Entry points run as background tasks: log anything unexpected instead of raising."""
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        try:
            return await fn(self, *args, **kwargs)
        except Exception:  # noqa: BLE001 - a crashed task would leave the call silent
            logger.exception("orchestrator driver %s failed", fn.__name__)
    return wrapper


CONTRACT_VERSION_HEADER = "2.0"  # value of ``X-Contract-Version`` on every v2 request (== server CONTRACT_VERSION)
_EVENT_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
_EVENT_ID_JOB_MAX = 80  # job id part of an event id; keeps ``w-<job>-<n>`` far below the 128-char limit


class EventIds:
    """Event ids ``w-<job>-<n>`` for the v2 contract: one instance per job (the server dedupes per session)."""

    def __init__(self, job_id: str) -> None:
        self._safe = _EVENT_ID_UNSAFE.sub("", job_id or "")[:_EVENT_ID_JOB_MAX] or "job"
        self._n = 0

    def next(self) -> str:
        self._n += 1
        return f"w-{self._safe}-{self._n}"


class OrchestratorClient:
    """HTTP client of the Orchestrator service (``POST /sessions``, ``POST /sessions/{id}/events``).

    ``contract="v2"`` adds ``X-Contract-Version`` and the worker key ``X-Service-Key`` to every request.
    """

    def __init__(self, base_url: str, timeout: float = 75.0, *,
                 transport: httpx.AsyncBaseTransport | None = None,
                 contract: Literal["v1", "v2"] = "v1", service_key: str = "") -> None:
        self._base = base_url.rstrip("/")
        # R15: one event can take up to 3 x 15 s (agent turn retries) plus the wait for the
        # session lock when another event is running.
        self._timeout = timeout
        self._transport = transport  # (Claude chọn) injected by tests
        self._headers: dict[str, str] = {}
        if contract == "v2":
            key = service_key.strip()  # as the server strips ORCH_KEY_WORKER: a trailing newline must not 401
            if not key:
                raise ValueError("ORCH_KEY_WORKER must be set when ORCHESTRATOR_CONTRACT=v2")
            self._headers = {"X-Contract-Version": CONTRACT_VERSION_HEADER, "X-Service-Key": key}

    def __repr__(self) -> str:
        return f"OrchestratorClient(base_url={self._base!r}, v2={bool(self._headers)})"

    async def _post(self, path: str, body: dict) -> dict:
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                     headers=self._headers) as client:
            r = await client.post(f"{self._base}{path}", json=body)
            r.raise_for_status()
            return r.json()

    async def _get(self, path: str, *, timeout: float | None = None) -> dict:
        async with httpx.AsyncClient(timeout=self._timeout if timeout is None else timeout,
                                     transport=self._transport, headers=self._headers) as client:
            r = await client.get(f"{self._base}{path}")
            r.raise_for_status()
            return r.json()

    async def get_session(self, session_id: str) -> dict:
        """``GET /sessions/{id}``: the session view; raises on any failure."""
        return await self._get(f"/sessions/{session_id}")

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
                 unreachable_s: float, user_busy: Callable[[], bool],
                 agent_busy: Callable[[], bool] = lambda: False,
                 stt_in_flight: Callable[[], int] | None = None,
                 clock: Callable[[], float] = time.monotonic, report_playout: bool = False,
                 on_vocabulary: Callable[[list[str]], Awaitable[None]] | None = None,
                 asr_in_flight: Callable[[], int] | None = None,
                 undelivered_finals: Callable[[], int] | None = None,
                 contract: Literal["v1", "v2"] = "v1", event_ids: EventIds | None = None,
                 t0: Callable[[], float | None] = lambda: None,
                 candidate_in_room: Callable[[], bool] = lambda: True,
                 speech_open: Callable[[], bool] | None = None, language: str | None = "vi") -> None:
        self._client = client
        # R2: the session language (the config's); the worker's own lines (apology, failure) are said in it
        self._language = "vi" if str(language or "vi").strip().lower().startswith("vi") else "en"
        # v2: every event but ``tick`` carries an ``event_id`` (one EventIds per job, shared by all senders)
        self._v2 = contract == "v2"
        self._event_ids = (event_ids or EventIds(interview_id)) if self._v2 else None
        # v2: the room's proctor origin for ``candidate_joined``; whether the candidate is in the room now (F4: a
        # disconnected reply is only healed with candidate_rejoined when they are)
        self._t0 = t0
        self._candidate_in_room = candidate_in_room
        # oa / quan_sat (``set_mode``): the worker never speaks and keeps ticking whatever anyone does (spec 3.1)
        self.silent = False
        self._last_call_at: float | None = None  # when the worker last called the Orchestrator (F1 keepalive)
        self._keepalive_task: asyncio.Task | None = None
        self._backend = backend
        self._id = interview_id
        self._max_failures = max_failures
        self._unreachable_s = unreachable_s
        self._user_busy = user_busy
        self._agent_busy = agent_busy
        # G2: "STT requests running" (a segment is being transcribed); ``_stt_busy`` reads it.
        self._stt_in_flight = stt_in_flight
        # R4b: ASR fixes running now (the fixer's own count). A turn being corrected is a real turn on its way,
        # so the replay of a cut reply waits for it like for the quiet tail (as it does for an STT request in flight).
        self._asr_in_flight = asr_in_flight
        # Live run g2: FINALs the voice agent yielded to LiveKit that no turn has delivered yet. LiveKit commits ~1.5 s
        # after the VAD end with the text it has; a FINAL that arrives right after forms a second turn. While it
        # waits there the answer is not complete, even though the first turn already closed ``_turn_has_text``.
        self._undelivered_finals = undelivered_finals
        # R4c (final review I2): the STT stream's own VAD segment is open (the voice agent's view). The session's VAD
        # can end first, and the STT request only starts at the stream's END: in between only this shows the speech.
        self._speech_open = speech_open
        self._clock = clock
        # R6: send agent_spoke when the agent finishes speaking, so the server counts the silence
        # window from then. Off by default (Claude chọn): the real worker turns it on.
        self._report_playout = report_playout
        # M1 (Claude chọn): bumped for every response that carries a say (M6: not for ui-only ones); a cut
        # line is not replayed when a newer response arrived meanwhile (its lines are the current ones).
        self._responses = 0
        self.session = None  # the LiveKit AgentSession, assigned once the room is joined
        # v2: called (no arguments, never raises into the run) when a ``say`` fails; the worker reports ``tts`` degraded
        self.on_say_failed: Callable[[], None] | None = None
        self.ended = False  # stop forwarding events / speaking
        self.away = False  # R13: the network dropped, the candidate may come back (ticks paused)
        self._left_sent = False  # candidate_left reached the server and no rejoin since
        self._observed_dropped = 0  # quan_sat lines heard before the bootstrap (dropped, M1)
        self._end_sent = False  # the backend end (or VoxHire's own end) is done: never twice
        self._end_task: asyncio.Task | None = None  # the (shielded) backend end, kept to be awaited
        self._healed = False  # I2: one self-heal rejoin per fall into disconnected
        self._server_state: str | None = None  # state of the newest server reply (decides ``_backend_end``)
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
        self._merge_refs: list[str | None] = []  # the held fragments' refs (report STT), parallel to _merge_buf
        self._merge_speech_at: float | None = None  # when the first held fragment's speech began (None: not known)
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
        # Where ``speech_s`` is measured from: the first "speaking" since the last send OR hold took it. Unlike
        # ``_turn_speech_at`` (kept across holds for R4/R4c), it is consumed by a hold, so the answer after a held merge
        # starts from its own first "speaking". Follows ``_turn_speech_at`` otherwise (undo, close, cut re-seed).
        self._speech_s_at: float | None = None
        # a kept (non-hallucinated) transcript arrived for the open turn: its speech start is real
        self._turn_has_text = False
        # R4b: ``(gen, [cut say, the says that were dropped after it])`` of the reply the candidate cut, kept
        # until a dropped / empty turn leaves them with nothing to continue; one check task waits for that.
        self._cut_reply: tuple[int, list[str]] | None = None
        self._cut_task: asyncio.Task | None = None
        self._cut_replaying = False  # the replay is speaking: a soft clear must not cancel its task
        self._say_cut_by_user = False  # the last say was cut by the candidate (not a window cut)
        self._cut_held = False  # R4c: the pending reply was held, never played (not cut by the candidate)
        self._part: tuple | None = None  # R4c: the part the newest response stands in (``_part_of``)

    # ----- v2: mode, view, public sends -----

    def set_mode(self, view: dict) -> None:
        """oa and ``quan_sat`` sessions are silent (spec 3.1, 6.1); screening/ai is the voice interview."""
        self.silent = view.get("session_type") == "oa" or view.get("mode") == "quan_sat"

    async def fetch_view(self) -> dict:
        """``GET /sessions/{id}`` with the worker key; one more try after ``BOOTSTRAP_RETRY_S``, then
        ``OrchestratorUnavailable`` (the message carries the class and status only)."""
        last: Exception | None = None
        for attempt in range(2):
            try:
                return await self._client.get_session(self._id)
            except Exception as exc:  # noqa: BLE001 - any failure counts as "unreachable"
                last = exc
                logger.warning("orchestrator get_session attempt %d failed: %s", attempt + 1, _why(exc))
                if attempt == 0:
                    await asyncio.sleep(BOOTSTRAP_RETRY_S)
        raise OrchestratorUnavailable(_why(last)) from None

    async def send_event(self, event: dict) -> dict | bool:
        """Send an event of the worker's own (proctoring marks, interviewer presence, ``worker_degraded``,
        ``worker_closed``) and run what comes back; speech only outside the silent modes. Returns the server's reply
        (a non-empty dict, so it is truthy; F15: a refusal comes inside a 200) or False when the send failed."""
        try:
            resp = await self._send(event)
        except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
            logger.warning("orchestrator %s failed: %s", event["type"], self._why(exc))
            return False
        await self._handle(resp, speak=not self.silent)
        return resp or True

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
        if self._speech_s_at is None:  # only the first one since the last send or hold
            self._speech_s_at = now

    def note_user_text(self) -> None:
        """A kept (non-hallucinated) FINAL transcript arrived: the speech so far is a real turn."""
        self._turn_has_text = True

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
        """A kept FINAL is in the open turn (it has not been sent yet), or one yielded to LiveKit is still
        waiting for its turn to be delivered."""
        return self._turn_has_text or self._final_waiting()

    def note_segment_empty(self) -> None:
        """A VAD segment ended with no transcript (a cough, a noise): it is not the start of the turn.
        With text already seen, or no start recorded, nothing to undo. A newer "speaking" than the
        recorded start (the next segment, already noted) becomes the start; otherwise the start is
        cleared and the next "speaking" sets it. ``_continuation`` is left alone: real speech soon after
        a cough still continues the cut answer. R4b: the replay check starts at the cut itself; this only
        makes sure one is pending (it re-arms after a quiet-wait that gave up)."""
        self._undo_turn_start()
        self._words_settled()

    def note_dropped_transcript(self) -> None:
        """R4b: a FINAL (or a whole turn) was filtered as an STT hallucination: it is not the start of the
        turn, like an empty segment. It no longer wipes ``_continuation`` (this also fixes the old leftover
        "on_drop clears the continuation when only one fragment is dropped"): real speech soon after still
        continues the cut answer; with silence the cut reply is replayed."""
        self._undo_turn_start()
        self._words_settled()

    def _undo_turn_start(self) -> None:
        if self._turn_has_text:
            return
        user_at = self._user_speaking_at
        at = self._turn_speech_at
        if at is not None:
            self._turn_speech_at = user_at if user_at is not None and user_at > at else None
        at = self._speech_s_at
        if at is not None:
            self._speech_s_at = user_at if user_at is not None and user_at > at else None

    def _close_turn_speech(self) -> None:
        self._turn_speech_at = None
        self._speech_s_at = None
        self._turn_has_text = False

    def note_dropped_turn(self) -> None:
        """R4b: a whole turn was filtered as a hallucination (``on_user_turn_completed``). Every FINAL of it
        already passed the stt_node, so ``_turn_has_text`` is set and the start was kept: both are stale
        now. The turn closes (its speech start is void, so a real turn later than CONTINUATION_TTL_S after
        the cut is not merged), ``_continuation`` stays, and the cut reply is replayed if it stays quiet."""
        self._close_turn_speech()
        self._words_settled()

    def note_turn_lost(self) -> None:
        """R4c: FINALs yielded to LiveKit expired undelivered (LiveKit lost that turn). With a cut or held reply
        pending, the turn closes like a dropped one, so the reply can be replayed (a held one at once, with
        HELD_REPLY_MAX_S in place of CONTINUATION_TTL_S); otherwise nothing changes."""
        if self._cut_pending():
            self.note_dropped_turn()

    def _words_settled(self) -> None:
        """A segment came back empty or dropped. R4c: a held reply is checked at once: the wait still pending is
        replaced by one with no grace (the quiet checks still apply). Otherwise make sure a check is pending."""
        if self._cut_held and self._cut_pending():
            task = self._cut_task
            if task is not None and not task.done() and not self._cut_replaying:
                task.cancel()
            self._schedule_cut_check(0.0)
            return
        self._schedule_cut_check()

    # ----- R4b: replay of a reply cut by a hallucinated / empty turn -----

    def _clear_cut(self, *, force: bool = False) -> None:
        """Forget the cut reply and cancel a check still waiting. A replay already speaking is only
        cancelled with ``force`` (the call ended)."""
        self._cut_reply = None
        self._cut_held = False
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

    def _cut_busy(self) -> bool:
        """The pending reply must still wait. R4b: a reply the candidate cut (they heard part of it) waits for the
        quiet, user_busy's tail included. R4c: a held reply is released by the signals that held it: livekit not
        "speaking" and no STT work (text pending is checked by the callers)."""
        if self._cut_held:
            return self._livekit_speaking() or self._segment_open() or self._stt_busy()
        return self._user_busy() or self._stt_busy()

    def _schedule_cut_check(self, grace: float | None = None) -> None:
        """One check task at a time: after the grace, replay the cut reply if the candidate stayed quiet."""
        if self.ended or not self._cut_pending():
            return
        task = self._cut_task
        if task is not None and not task.done() and not task.cancelling():
            return  # already waiting (one just cancelled by _clear_cut is not: R4c holds in the same step)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller outside the event loop): nothing to schedule on
            return
        wait = CUT_RECOVERY_GRACE_S if grace is None else grace
        self._cut_task = loop.create_task(self._cut_check(wait))

    @_never_raise
    async def _cut_check(self, grace: float) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        while True:
            await asyncio.sleep(grace)
            # user_busy outlasts the grace: wait for the quiet, but stop at once when real speech settles it.
            busy = 0.0
            last = loop.time()
            while self._cut_pending() and not self._turn_has_text and not self.ended and not self.away:
                if not self._cut_busy() or busy >= CUT_RECOVERY_BUSY_MAX_S:
                    break
                await asyncio.sleep(_CUT_POLL_S)
                now = loop.time()
                busy += now - last
                last = now
            if not await self._replay_cut() or loop.time() - started >= CUT_RECHECK_MAX_S:
                return
            grace = CUT_RECOVERY_GRACE_S  # refused "busy" and no hook may follow: look again

    async def _replay_cut(self) -> bool:
        """Play the cut reply again, once, when nothing real followed the cut. The conditions are checked
        under the run lock (``guard``), so a response that lands while this waits for the line wins (M1).
        Not a reply (``reply=False``): no new merge window. True when it was refused "busy" and the reply is
        still pending: the caller looks again (the ``ttl`` refusal ends that)."""
        cut = self._cut_reply
        if cut is None:
            return False
        gen, texts = cut
        refused = ""

        def guard() -> bool:
            nonlocal refused
            now_cut = self._cut_reply
            ttl = HELD_REPLY_MAX_S if self._cut_held else CONTINUATION_TTL_S  # R4c: a held reply was never heard
            if (now_cut is not None and self._continuation
                    and self._clock() - self._cut_seen_at > ttl):
                # M3: past the continuation window the replay would answer a stale moment: no replay. The
                # continuation stays: on_candidate_turn applies the merge TTL from the speech start, and a
                # long real answer (several segments, a late hook) must still merge
                self._cut_reply = None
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
            elif self._cut_busy():
                reason = "busy"
            else:
                reason = ""
            if reason:
                logger.info("cut reply not replayed: %s", reason)
                refused = reason
                return False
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
            await self._send_and_handle({"type": "agent_spoke"})
        return refused == "busy" and self._cut_pending() and not self.ended and not self.away

    # ----- events -----

    def _stamp(self, event: dict) -> None:
        """v2: give a non-tick event its ``event_id`` once; a resend of the same dict keeps it (server dedupes)."""
        if self._v2 and event.get("type") != "tick" and not event.get("event_id"):
            event["event_id"] = self._event_ids.next()

    async def _post(self, event: dict) -> dict:
        """Send without the lock (caller holds it). Any answer proves the server is reachable."""
        self._stamp(event)
        try:
            resp = await self._client.send(self._id, event)
        finally:
            self._last_call_at = self._clock()  # a failed attempt counts too: the keepalive does not hammer
        self._tick_down_since = None  # R6: an outage is "failing continuously"
        return resp

    async def _send(self, event: dict) -> dict:
        async with self._send_lock:
            return await self._post(event)

    async def _post_retry(self, event: dict) -> dict:
        """Bootstrap send: one retry after a pause; raises if it fails twice."""
        self._stamp(event)  # before the first attempt: the retry carries the same id
        try:
            return await self._post(event)
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator %s failed, retrying: %s", event["type"], self._why(exc))
            await asyncio.sleep(BOOTSTRAP_RETRY_S)
            return await self._post(event)

    def _why(self, exc: Exception):
        """v1 logs the failure as it always did; v2 only the class and status."""
        return _why(exc) if self._v2 else exc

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
        prev, self._part = self._part, self._part_of(resp)
        # R4c: a reply that changes the part (v2 strips switch_mode / ui, so it looks mergeable) is never held
        same_part = prev is None or (prev[0] == self._part[0]
                                     and (prev[1] is None or self._part[1] is None or prev[1] == self._part[1]))
        self._server_state = resp.get("state")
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
        spoke = await self.run(actions, speak=speak, gen=self._responses,
                               reply=reply and same_part and mergeable(actions))
        if spoke and self._report_playout and not self.ended:
            # R6: failure is harmless, it is optional
            await self._send_and_handle({"type": "agent_spoke"})
        if resp.get("state") in END_STATES and not self._end_sent:
            await self.run([{"end": True}])
        if resp.get("state") != "disconnected":
            self._healed = False  # recovered: a later fall may be healed again
        elif (heal and not self._healed and not self.away and not self.ended
              and (not self._v2 or self._candidate_in_room())):  # F4: v2 rejoins only when they are there
            self._healed = True  # before the send: its own reply must not loop
            logger.warning("orchestrator is disconnected while the candidate is present: rejoining")
            if not await self._send_and_handle({"type": "candidate_rejoined"}):
                self._healed = False  # the send failed: the next disconnected reply may heal again

    @staticmethod
    def _part_of(resp: dict) -> tuple:
        """R4c: ``(state, current item)``: the response's state and its progress's current part with its index,
        except Q&A (the next main question is a reply the server can take back); None when the view has none."""
        current = None
        progress = resp.get("progress")
        if isinstance(progress, dict):
            for part in progress.get("parts") or []:
                if isinstance(part, dict) and part.get("status") == "current" and part.get("phase") != "qa":
                    current = (part.get("phase"), part.get("index"))
        return resp.get("state"), current

    async def _send_and_handle(self, event: dict, *, speak: bool = True) -> bool:
        """Send, then run the response. False if the send failed (nothing ran)."""
        try:
            resp = await self._send(event)
        except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
            logger.warning("orchestrator %s failed: %s", event["type"], self._why(exc))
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
        if self._v2 and "session_type" in view:
            self.set_mode(view)
        self.start_keepalive()  # before the bootstrap: its own replay (R20) can play for longer than 15 s
        if self._v2:
            self._left_sent = False  # I1: a candidate_left sent while waiting for them is answered by this bootstrap
        try:
            await self._bootstrap(view)
        finally:
            self._ready.set()
        self._start_bootstrap_vocabulary()  # nothing was sent (precheck, quiz) or the sends failed: still fetch

    async def _bootstrap(self, view: dict) -> None:
        state = view.get("state")
        self._server_state = state
        if state in END_STATES:
            await self.run([{"end": True}])
            return
        if self._v2:
            await self._bootstrap_v2(state)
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
            await self.run([{"say": failed_line(self._language)}, {"end": True}])
            return
        # M-3: the worker's own sends have returned (the GET waits for the server's session lock), and the greeting
        # below has not started playing: the fetch runs during it, as a background task that never blocks
        self._start_bootstrap_vocabulary()
        for resp in responses:
            await self._handle(resp, heal=resp is responses[-1])  # the left reply is disconnected

    async def _bootstrap_v2(self, state: str) -> None:
        """``_bootstrap`` of a v2 session: the events of ``v2_bootstrap_events``. A failed bootstrap leaves a silent
        session without a word (nobody is told by voice in oa / quan_sat); screening/ai ends as v1 does."""
        events = v2_bootstrap_events(state, self.silent, self._t0())
        if not events:
            return  # precheck: wait for the front end
        responses: list[dict] = []
        try:
            async with self._send_lock:  # nothing slips in between left and rejoined
                for event in events:
                    resp = await self._post_retry(event)
                    responses.append(resp)
                    if resp.get("state") in END_STATES:
                        break
        except Exception as exc:  # noqa: BLE001
            logger.warning("orchestrator bootstrap failed: %s", _why(exc))
            if self.ended:
                return
            await self.run([{"end": True}] if self.silent else [{"say": failed_line(self._language)}, {"end": True}])
            return
        self._start_bootstrap_vocabulary()
        for resp in responses:
            await self._handle(resp, heal=resp is responses[-1])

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
            logger.warning("orchestrator candidate_left failed: %s", self._why(exc))
            return
        await self._handle(resp, heal=False)  # R21: a terminal reply still ends

    @_never_raise
    async def on_candidate_absent(self) -> bool:
        """v2 (I1): the candidate has not shown up for a re-dispatched job that waits for them in a part: tell the server
        once (``candidate_left``, through the one driver) so its rejoin window takes over instead of the session sitting
        in the part for ever. Not a drop: ``away`` stays as it is and ticks are not paused (nothing runs before the
        bootstrap, which answers with ``candidate_rejoined`` if they come). True when done (or already told), False when
        the send failed (the caller may try again)."""
        if not self._v2 or self.ended:
            return False
        if self._left_sent:
            return True
        try:
            async with self._send_lock:
                if self._left_sent or self.ended:
                    return self._left_sent
                resp = await self._post({"type": "candidate_left"})
                self._left_sent = not resp.get("rejected")  # inside the lock: a close in flight must not send it twice
        except Exception as exc:  # noqa: BLE001 - the wait tries again at its next poll
            logger.warning("orchestrator candidate_left (absent) failed: %s", self._why(exc))
            return False
        await self._handle(resp, speak=False, heal=False)  # a terminal reply still ends
        return True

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
                logger.warning("orchestrator tick failed: %s", self._why(exc))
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
        self._merge_refs.clear()
        self._merge_speech_at = None

    @_never_raise
    async def on_candidate_turn(self, text: str, asr: list[dict] | None = None, ref: str | None = None) -> None:
        """``asr``: what the ASR fixer changed in this turn's segments (audit trail for the server). ``ref``: the
        voice agent's name for this committed turn (report STT), sent as its piece (``parts``)."""
        if self.ended or not text.strip():
            if not self.ended and self._cut_pending():
                # R4b: an empty turn is not a reason to forget the cut reply. The check scheduled at the cut
                # decides (it waits for the quiet); make sure one is pending. R4c: a held reply re-checks at once.
                self._undo_turn_start()
                if self._cut_held:
                    self._words_settled()
                else:
                    self._schedule_cut_check(0.0)
                return
            self._continuation = False  # R4: the cut led to no turn
            self._close_turn_speech()  # the turn closed empty: the next speech starts a new one
            self._clear_cut()
            return
        if self._turn_open:  # S4: a reply is still being made: this is part of the same utterance
            self._merge_buf.append(text)
            self._merge_asr.extend(asr or [])
            self._merge_refs.append(ref)
            if self._merge_speech_at is None:  # the held fragments are one answer: it began with the first of them
                self._merge_speech_at = self._speech_s_at
            self._speech_s_at = None  # taken: the next answer measures from its own first "speaking"
            # The held text is already taken by the merge, so it is no unsent FINAL any more (a stale flag
            # would keep the turn pending). Not _close_turn_speech(): R4 keeps _turn_speech_at across holds
            # on purpose.
            self._turn_has_text = False
            logger.info("candidate turn held for merging (%d chars)", len(text))  # length only
            return
        merge = self._continuation  # R4: read now, a later cut belongs to the next reply
        self._continuation = False
        turn_at, speech_at = self._turn_speech_at, self._speech_s_at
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
            resp = await self._send_turn(text, merge=merge, asr=asr, ref=ref, speech_at=speech_at)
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

    async def _send_turn(self, text: str, merge: bool = False, asr: list[dict] | None = None,
                         ref: str | None = None, speech_at: float | None = None) -> tuple[dict, bool] | None:
        """Send the turn, then each merged continuation, under one hold of the send lock.

        Returns ``(response, False)``, ``(held response, True)`` when a merge send failed, or None when
        the first send failed. The window closes in the same synchronous step that finds the buffer
        empty, so a fragment is either in the buffer being merged or starts its own turn. ``merge`` marks
        the first send as the continuation of the previous turn (R4). ``speech_at``: when the candidate began speaking
        this turn; the held fragments send their own (the first one's), the server keeps the earliest."""
        started = self._clock()
        fragments = 1
        async with self._send_lock:
            # the duration is measured here, not before the wait for the lock: the server stamps the event when it arrives
            body = {"type": "candidate_spoke", "text": text, **({"merge": True} if merge else {}), **_asr_body(asr),
                    **_parts_body([text], [ref]), **_speech_body(speech_at, self._clock())}
            try:
                resp = await self._post(body)
            except Exception as exc:  # noqa: BLE001 - the caller decides what a failure means
                logger.warning("orchestrator candidate_spoke failed: %s", self._why(exc))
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
                held_refs, self._merge_refs = self._merge_refs, []
                held_at, self._merge_speech_at = self._merge_speech_at, None
                fragments += len(held)
                merge_body = {"type": "candidate_spoke", "text": " ".join(held), "merge": True, **_asr_body(held_asr),
                              **_parts_body(held, held_refs), **_speech_body(held_at, self._clock())}
                try:
                    nxt = await self._post(merge_body)
                except Exception as exc:  # noqa: BLE001 - the held response is still the answer so far
                    logger.warning("orchestrator candidate_spoke (merge) failed: %s", self._why(exc))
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
            await self.run([{"say": APOLOGY_EN if self._language == "en" else APOLOGY}])
        else:
            await self.run([{"end": True}])

    @_never_raise
    async def tick_once(self) -> None:
        # F5: a silent session keeps ticking while the candidate is away (the server decides when it ends)
        if self.ended or (self.away and not self.silent) or not self._ready.is_set():
            return
        # R7 / I1 / M2 only mean something when the AI talks: a silent session ticks whatever anyone does
        if not self.silent and self._tick_blocked():
            return  # v2 screening/ai: the keepalive loop tells the server the worker is alive meanwhile
        if await self._send_and_handle({"type": "tick"}, speak=not self.silent):
            return
        if self.ended:  # the candidate left meanwhile: no worker-decided end
            return
        now = self._clock()
        if self._tick_down_since is None:
            self._tick_down_since = now
        if now - self._tick_down_since >= self._unreachable_s:  # R6: silent until it lasts
            await self.run([{"end": True}])

    def _tick_blocked(self) -> bool:
        """The v1 guards: no tick while a run is speaking (M2), the candidate speaks (R7) or the agent does (I1)."""
        if self._report_playout and self._run_lock.locked():
            return True
        return bool(self._user_busy() or self._agent_busy())

    def start_keepalive(self) -> None:
        """F1, v2 screening/ai only (no-op otherwise, and when already running): a background loop that keeps the
        server's worker-lost watch fed while the worker has nothing to send because a line plays (bootstrap replay,
        a tick's reply) or the candidate speaks. Independent of the tick loop and of ``_ready``. Started by
        ``bootstrap``; call it earlier to cover a wait before bootstrap. Stopped by the end / close."""
        if not self._v2 or self.silent or self.ended:
            return
        if self._keepalive_task is not None and not self._keepalive_task.done():
            return
        if self._last_call_at is None:
            self._last_call_at = self._clock()  # the first beat comes one interval from now, not at once
        try:
            self._keepalive_task = asyncio.get_running_loop().create_task(self._keepalive_loop())
        except RuntimeError:  # no loop (a sync caller): nothing to schedule on
            return

    def _stop_keepalive(self) -> None:
        task, self._keepalive_task = self._keepalive_task, None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _keepalive_loop(self) -> None:
        while not self.ended:
            await self._keepalive()
            await asyncio.sleep(KEEPALIVE_POLL_S)

    async def _keepalive(self) -> None:
        """F1: if the Orchestrator has heard nothing from this worker for ``KEEPALIVE_S`` read the
        session with the worker key. The server counts that as seeing the worker (spec 3.6); it is no event and
        changes nothing, so the reply is not acted on. Not while a send is running (that call is the sign of life)."""
        if self._send_lock.locked():
            return
        now = self._clock()
        if self._last_call_at is not None and now - self._last_call_at < KEEPALIVE_S:
            return
        self._last_call_at = now  # a failure waits the full interval too
        try:
            await self._client.get_session(self._id)
        except Exception as exc:  # noqa: BLE001 - a missed keepalive is harmless; the next one comes soon
            logger.warning("orchestrator keepalive failed: %s", _why(exc))
        self._last_call_at = self._clock()

    @_never_raise
    async def on_session_closed(self, *, candidate_gone: bool = True) -> None:
        """The candidate left the room: tell the server unless the call already ended.

        v2 (F6): ``candidate_gone=False`` is the worker's own close (kicked by a newer job, the room closing): it says
        nothing, the candidate is still there."""
        was_ended = self.ended
        self.ended = True  # at once: stop forwarding; a terminal response in flight still ends
        self._stop_keepalive()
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
        if self._v2 and not candidate_gone:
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
            logger.warning("orchestrator candidate_left failed: %s", self._why(exc))
        finally:
            self._send_lock.release()

    @_never_raise
    async def on_observed_turn(self, role: Literal["candidate", "interviewer"], text: str, *,
                               participant_id: str | None = None, name: str = "",
                               asr: list[dict] | None = None) -> None:
        """quan_sat: a line of the candidate or of an interviewer, forwarded as it is said (transcript only, the
        server never answers with speech). No merging, no holding. An interviewer line needs the speaker's LiveKit
        identity (``iv-`` / ``hr-``); one over 4000 chars goes out as several events. Failures are only logged."""
        if self.ended or not text.strip():
            return
        events: list[dict]
        if role == "candidate":
            events = [{"type": "candidate_spoke", "text": text, "merge": False, **_asr_body(asr)}]
        else:
            if not participant_id or not _INTERVIEWER_ID.match(participant_id):
                logger.warning("interviewer line dropped: no valid participant id")
                return
            parts = [text[i:i + OBSERVED_TEXT_MAX] for i in range(0, len(text), OBSERVED_TEXT_MAX)]
            events = [{"type": "interviewer_spoke", "participant_id": participant_id, "name": name[:OBSERVED_NAME_MAX],
                       "text": part, **(_asr_body(asr) if i == 0 else {})} for i, part in enumerate(parts)]
        if not self._ready.is_set():
            # M1: never hold the speaker's STT loop on the bootstrap (it can take minutes, the server would refuse the
            # line anyway): a line heard before it is dropped, counts only
            self._observed_dropped += 1
            logger.info("observed %s line before the bootstrap dropped (%d so far)", role, self._observed_dropped)
            return
        for event in events:
            if self.ended:
                return
            await self._send_and_handle(event, speak=False)

    def mark_ended(self) -> None:
        """VoxHire ended the session itself (R14): stop forwarding, call nothing."""
        self.ended = True
        self._end_sent = True
        self._stop_keepalive()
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
        speak = speak and not self.silent  # oa / quan_sat: the worker never speaks
        gen = self._responses if gen is None else gen  # taken before waiting for the lock
        async with self._run_lock:
            if guard is not None and not guard():
                return False
            skip = False  # after a failed say the rest is dropped, but an end still goes through
            skip_say = False  # R4: after a reply the candidate cut, only the remaining says are dropped
            if reply:
                self._reply_issued_at = self._reply_playing_at = None  # a new reply: its own window
                self._clear_cut()  # R4b: the reply it replaces is not replayed
                if speak and not self.ended and self._speaking_again():
                    skip_say = self._hold_reply(gen, actions)  # R4c: only the says are held
            for i, action in enumerate(actions):
                if action.get("end"):
                    if not self._end_sent:
                        self._end_sent = self.ended = True
                        self._stop_keepalive()
                        await self._backend_end()  # v2: nothing to call, the worker only leaves the room
                    continue
                if self._v2 and ("switch_mode" in action or "ui" in action):
                    logger.debug("v2: action %s ignored", next(iter(action)))  # the screen follows session.progress
                    continue
                if skip or self.ended or not speak:
                    continue
                if "say" in action:
                    if skip_say:
                        continue
                    self._say_cut_by_user = False
                    played = await self._say(action["say"], reply)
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
        tick on close) must not leave the interview IN_PROGRESS with no report.

        C1: not for ``NO_BACKEND_END`` states (``awaiting_hr``): the worker stops, HR decides how it ends.
        v2: the backend learns of the end by webhook, the worker only leaves the room (spec 5.4)."""
        if self._v2:
            return
        if self._server_state in NO_BACKEND_END:
            logger.info("session awaiting HR decision: backend interview left open")
            return
        self._end_task = asyncio.ensure_future(self._end_with_retry())
        await asyncio.shield(self._end_task)

    async def _await_end(self) -> None:
        task = self._end_task
        if task is not None and not task.done():
            await asyncio.shield(task)

    def _speaking_again(self) -> bool:
        """R4c: the candidate began speaking after their turn closed (and it was not undone as noise) and still
        is: livekit's state says "speaking", an STT request for it is running, or its text is on its way. Not
        ``user_busy`` (its quiet tail is still true when most replies arrive). Never raises."""
        if self._turn_speech_at is None:
            return False
        return self._livekit_speaking() or self._segment_open() or self._stt_busy() or self.turn_has_text

    def _segment_open(self) -> bool:
        """The STT stream's VAD segment is open (``speech_open``). Never raises: a failing hook counts as closed."""
        if self._speech_open is None:
            return False
        try:
            return bool(self._speech_open())
        except Exception:  # noqa: BLE001 - a hook must never break the hold checks
            return False

    def _livekit_speaking(self) -> bool:
        """livekit's ``user_state`` is "speaking". Never raises: no session or an odd one counts as not speaking."""
        try:
            return getattr(self.session, "user_state", None) == "speaking"
        except Exception:  # noqa: BLE001 - a session in an odd state counts as not speaking
            return False

    def _hold_reply(self, gen: int, actions: list[dict]) -> bool:
        """R4c: hold the reply's says as if the candidate cut it at once (R4, gap 0): their next turn goes out with
        merge, and R4b replays the says once if nothing real follows. The open turn's start and text stay. True
        when there were says to hold."""
        says = [a["say"] for a in actions if "say" in a]
        if not says:
            return False
        self._continuation, self._cut_gap_s, self._cut_seen_at = True, 0.0, self._clock()
        self._cut_candidate_at = self._turn_speech_at
        self._cut_reply = (gen, says)
        self._cut_held = True
        logger.info("reply held: the candidate is speaking again")  # no text
        self._schedule_cut_check()
        return True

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

    async def _say(self, text: str, reply: bool = False) -> bool:
        """Speak and wait until played out. False when the session is gone [Rv21], or (R4) when the
        candidate started speaking within MERGE_AFTER_REPLY_S of the reply's playback start and cut it
        off: they were only pausing, so the response's remaining says are dropped and their next turn is
        sent as a continuation. The window is measured once per reply (its first say), not per say."""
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
            if self.on_say_failed is not None:
                try:
                    self.on_say_failed()
                except Exception:  # noqa: BLE001 - a report must never break the run
                    logger.exception("on_say_failed failed")
            return False
        if not handle.interrupted:
            return True
        # the candidate talked over it: their turn is next
        window = self._cut_window(reply)
        if window is not None and window[0] <= MERGE_AFTER_REPLY_S:
            gap, self._cut_candidate_at = window
            # the turn's speech starts at the speech that cut the reply (when a real "speaking"
            # event gave it); anything recorded before the cut (a noise, a turn already
            # consumed) does not belong to this turn
            user_at, issued = self._user_speaking_at, self._reply_issued_at
            resumed_at, resumed_text, resumed_s = self._turn_speech_at, self._turn_has_text, self._speech_s_at
            self._close_turn_speech()
            if user_at is not None and issued is not None and user_at >= issued:
                self._turn_speech_at = self._speech_s_at = self._cut_candidate_at
            elif resumed_at is not None:
                # the candidate resumed after their turn closed but before this say was issued: that speech is
                # the continuation, and the merge expiry counts from its start, not from the observed cut
                self._turn_speech_at = self._cut_candidate_at = resumed_at
                self._speech_s_at = resumed_s  # None when a hold already took it
                self._turn_has_text = resumed_text
            self._continuation, self._cut_gap_s, self._cut_seen_at = True, gap, self._clock()
            logger.info("reply cut off by the candidate %.1f s after playback began: "
                        "their next turn may continue the answer", gap)
            return False
        logger.info("say cut off by the candidate speaking: not replayed")
        self._say_cut_by_user = True
        return True
