import asyncio
import dataclasses
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import NamedTuple

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    JobContext,
    WorkerOptions,
    cli,
    room_io,
    stt,
)
from livekit.agents.voice.room_io.types import DEFAULT_CLOSE_ON_DISCONNECT_REASONS
from livekit.plugins import silero

from app.agents.interview.log_redact import install_log_redaction
from app.agents.interview.mic_watch import MicWatch
from app.agents.interview.v2.proctor_v2 import wire_proctoring_v2
from app.agents.interview.v2.room_v2 import HrMirrorV2, accept_job
from app.agents.interview.speech_meter import SpeechMeter
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.lifecycle import load_mock_session, prepare_session
from app.agents.interview.v2.speakers_v2 import wire_interviewer_presence
from app.agents.interview.v2.worker_v2 import (
    CLOSE_TIMEOUT_S as V2_CLOSE_TIMEOUT_S,
    V2Start,
    await_candidate_view,
    candidate_present,
    reject_v2_job,
    run_v2_session,
    wire_voice_reports,
)
from app.asr_fix import phonetic
from app.asr_fix.dual_stt import DEFAULT_SILENCE_THRESHOLD_S, DualPromptSTT
from app.asr_fix.fixer import AsrFixer
from app.asr_fix.llm_fix import LlmCorrector, build_llm_client
from app.asr_fix.prompt import build_whisper_prompt
from app.config import settings
from app.contracts import ASR_MAX_RAW, AsrSegment
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.orchestrator_path import (
    OrchestratorClient,
    OrchestratorDriver,
    OrchestratorUnavailable,
)
from app.infra.backend_client import BackendClient
from app.infra.mcp_client import build_mcp_server
from app.infra.stt import build_stt
from app.infra.tts import build_tts
from app.orchestrator.config import TimingRules
from app.orchestrator.utterance import is_hallucination
from app.agents.interview.legacy.session import run_legacy_session
from app.agents.interview.room.publish import _hr_identity, _RoomMirror
from app.agents.interview.room.wiring import (
    _AUTO_SUBSCRIBE,
    _build_turn_handling,
    _wire_transcript,
    _wire_end_control,
    _wire_proctoring,
)

logger = logging.getLogger("interview-agent")

_ORCH_TICK_S = 1.0  # Orchestrator path: pause between two ticks
_ORCH_USER_QUIET_S = 3.0  # R7: the candidate counts as busy this long after they stop speaking
_ORCH_CLOSE_TIMEOUT_S = 10.0  # R13: how long to wait for candidate_left after leaving the room
_ORCH_DISCONNECT_TIMEOUT_S = 5.0  # bound for ctx.room.disconnect() when leaving
_ORCH_BACKGROUND_WAIT_S = 5.0  # bound for in-flight drop/rejoin calls at cleanup
_REJOIN_GRACE_S = 2.0  # the window timer fires this long after rejoin_window_s (server clock)


async def entrypoint(ctx: JobContext) -> None:
    install_log_redaction()  # LiveKit's records carry candidate words: lengths only (idempotent)
    metadata = json.loads(ctx.job.metadata) if ctx.job.metadata else {}
    if metadata.get("session_id"):  # a v2 dispatch (spec 6.1): never the v1 / console path below
        if settings.orchestrator_contract == "v2":
            await run_v2_session(ctx, metadata)
        else:
            reject_v2_job(ctx, metadata)  # F9
        return
    backend = BackendClient(
        settings.backend_url, service_key=settings.internal_service_key
    )

    # Real dispatch (backend-scheduled interview) vs console/dev mode — the
    # P14 pin + HR sidecar apply only to real dispatch: console testers join
    # with arbitrary identities, so pinning to candidate-{id} would break them.
    real_dispatch = bool(metadata.get("interview_id"))
    if real_dispatch:
        # Language switch [Rv23]: before prepare_session, so a session the Orchestrator
        # runs never touches the legacy plan.
        language = (metadata.get("config") or {}).get("language")
        if uses_orchestrator(language, settings.orchestrator_languages):
            handled = await _run_orchestrator_session(ctx, metadata, backend)
            if handled:
                return
            if not settings.orchestrator_fallback_legacy:  # R12
                logger.warning(
                    "orchestrator unavailable for interview %s; fallback disabled — ending",
                    metadata["interview_id"],
                )
                await backend.end_interview(metadata["interview_id"])
                return
            logger.warning(
                "orchestrator unavailable for interview %s; falling back to the legacy path",
                metadata["interview_id"],
            )
        plan, config = await prepare_session(
            metadata, backend.fetch_interview_context
        )
        mcp_servers = [build_mcp_server(settings.mcp_sse_url)]
    else:
        # No dispatch metadata (e.g. `python -m app.agents.interview.agent`
        # without a job): run a bundled mock plan with MCP disabled so the
        # worker starts fully standalone. The
        # session language comes from settings (LANGUAGE=vi runs a Vietnamese
        # console interview); the real path gets it from dispatch metadata.
        console_meta = {
            **metadata,
            "config": {"language": settings.language, **(metadata.get("config") or {})},
        }
        plan, config = load_mock_session(
            settings.mock_plan_path or None, metadata=console_meta
        )
        mcp_servers = []
        logger.warning(
            "no dispatch metadata; dev/console mode — mock plan, MCP disabled "
            "(interview %s)",
            config.interview_id,
        )
    await run_legacy_session(ctx, backend, plan, config, mcp_servers, real_dispatch)


def uses_orchestrator(language: str | None, languages: list[str]) -> bool:
    """True when ``language`` starts with one of ``languages`` (case-insensitive); None → False."""
    lang = str(language or "").lower()
    return bool(lang) and any(lang.startswith(p.lower()) for p in languages if p)


# A FINAL the stt_node yielded and no ``deliver_turn`` consumed yet is a candidate turn still on its way inside LiveKit.
# It counts as lost (LiveKit skipped its end-of-turn) when this long has passed
# since the candidate's LAST activity (the newest FINAL, the last start / end of a speech segment) with nobody speaking
# and no STT request or fix running: it is then forgotten and ONE warning with counts is logged, so a dropped turn can
# never keep the session pending. Measured from the newest activity, not the oldest FINAL: a long answer in several
# segments commits 1.5 s after its last one, long after the first FINAL (review I1). Claude chọn: 8 s.
UNDELIVERED_TTL_S = 8.0
_BUSY_RECHECK_S = 1.0  # a busy candidate / STT holds the expiry; it is looked at again this often
_OPEN_SPEECH_MAX_S = 60.0  # a START_OF_SPEECH without its end holds the expiry at most this long (a lost END event)


def _norm(text: str) -> str:
    """Whitespace collapsed: how a turn's words are compared with the FINALs that make it."""
    return " ".join(text.split())


class _Seg(NamedTuple):
    """One corrected STT segment of the open turn: its words as yielded, the audit record, the fix time."""

    fixed: str
    segment: AsrSegment
    total_ms: int = 0


class _Held(NamedTuple):
    """One FINAL handed to LiveKit and not yet delivered: the words as yielded (the fixed ones), when it was yielded
    (``time.monotonic``) and, with the fixer on, its audit record. One list for the fixer's segments and the
    tracking, so a take, a clear and an expiry treat both alike."""

    text: str
    at: float
    seg: "_Seg | None" = None


def _build_asr_fixer(language: str | None) -> AsrFixer | None:
    """The ASR fixer of a session: only with the flag on and a Vietnamese session (same test as ``build_stt``,
    where ``"vi-VN"`` does not get the Vietnamese STT either). Layer 3 (a small LLM) joins only when ``asr_fix_llm_model`` is set."""
    if not settings.asr_fix_enabled or (language or "").strip().lower() != "vi":
        return None
    client = build_llm_client(settings)  # layer 3: None unless asr_fix_llm_model is set
    if client is None:
        return AsrFixer()
    return AsrFixer(corrector=LlmCorrector(client, vi_fixes=settings.asr_fix_vi_fixes),
                    llm_timeout_s=settings.asr_fix_llm_timeout_s)


def _build_dual_stt(language: str | None, fixer: AsrFixer | None,
                    silence_threshold_s: float = DEFAULT_SILENCE_THRESHOLD_S) -> DualPromptSTT | None:
    """Layer 1: the session's STT as two Groq requests per segment (plain + vocabulary prompt). Only with a fixer (flag on,
    Vietnamese) and a prompt style other than "off"; otherwise None and the STT is built exactly as before.
    ``silence_threshold_s``: the session's end-of-turn silence, which sets how long the dual waits for its slower request."""
    if fixer is None or settings.asr_fix_whisper_prompt == "off":
        return None
    return DualPromptSTT(build_stt(settings, language), build_stt(settings, language),
                         silence_threshold_s=silence_threshold_s)


def _vocabulary_handler(fixer: AsrFixer, dual: DualPromptSTT | None):
    """``on_vocabulary`` of the driver: the fixer's vocabulary, and (layer 1 on) the prompt built from the same terms."""
    if dual is None:
        return fixer.set_vocabulary
    style = settings.asr_fix_whisper_prompt

    async def on_vocabulary(terms: list[str]) -> None:
        await fixer.set_vocabulary(terms)
        dual.set_prompt(build_whisper_prompt(terms, style))

    return on_vocabulary


def _with_text(ev, text: str):  # noqa: ANN001 (livekit SpeechEvent or str)
    """``ev`` with the first alternative's words replaced (a str item is just the new string)."""
    if isinstance(ev, str):
        return text
    first, *rest = ev.alternatives
    return dataclasses.replace(ev, alternatives=[dataclasses.replace(first, text=text), *rest])


class OrchestratorVoiceAgent(Agent):
    """Voice shell for the Orchestrator path: no LLM, it only forwards each final turn."""

    def __init__(self, on_turn: Callable[..., Awaitable[None]],
                 on_drop: Callable[[], None] | None = None,
                 on_empty: Callable[[], None] | None = None,
                 on_text: Callable[[], None] | None = None,
                 on_drop_turn: Callable[[], None] | None = None,
                 *, fixer: AsrFixer | None = None,
                 last_question: Callable[[], str] = lambda: "",
                 busy: Callable[[], bool] | None = None) -> None:
        super().__init__(instructions="")
        # ``on_turn(text)``; with a ``fixer`` it is ``on_turn(text, asr)`` (what the fixer changed, or None)
        self._on_turn = on_turn
        self._on_empty = on_empty  # R4: a VAD segment ended with no transcript (a cough, a noise)
        self._on_text = on_text  # R4: a kept (non-hallucinated) transcript arrived
        self._on_drop = on_drop  # R4: one FINAL was dropped as a hallucination (the turn may go on)
        self._on_drop_turn = on_drop_turn  # R4b: a whole turn was dropped as a hallucination
        self._fixer = fixer
        self._last_question = last_question  # the line the agent spoke last: context for the fixer
        # The FINALs yielded to LiveKit that no deliver_turn has taken yet, with or without a fixer (live run g2: a
        # FINAL that reaches LiveKit just after its commit forms a second turn; until that one is delivered the
        # candidate's answer is not complete). With the fixer each carries its audit record (``_segments``). LiveKit
        # does not say when it clears a turn (an interrupted answer), so deliver_turn takes the turn's
        # run of FINALs and reports the older ones it steps over (Claude chọn). In memory only, never logged.
        self._held: list[_Held] = []
        self._undelivered_handle: asyncio.TimerHandle | None = None  # the expiry check
        self._busy = busy  # the candidate speaks / an STT request runs (the worker's view); the fixer is read here
        self._speech_open_at: float | None = None  # a VAD segment is open (START seen, END not yet)
        self._activity_at = 0.0  # the last start / end of a speech segment
        self._tasks: set[asyncio.Task] = set()  # [Rv21] keep references so tasks are not GC'd

    @staticmethod
    def _call_hook(hook: Callable[[], None] | None, name: str) -> None:
        """A hook must never break the stt_node or the turn pipeline."""
        if hook is None:
            return
        try:
            hook()
        except Exception:  # noqa: BLE001
            logger.warning("%s hook failed", name, exc_info=True)

    @property
    def _segments(self) -> list[_Seg]:
        """The fixer's records of the FINALs not delivered yet, in order."""
        return [h.seg for h in self._held if h.seg is not None]

    async def _fix_final(self, ev, raw: str):  # noqa: ANN001 (livekit SpeechEvent or str)
        """Run the ASR fixer on one kept FINAL: returns ``(event, record)``: the event with the corrected words (the
        raw ones when nothing changed or the fix failed) and the segment record for ``deliver_turn``. ``fix`` never
        raises except on cancel; the catch below only guards against a bug costing the candidate's words. The time
        spent here counts as an STT request in flight (``fixer.in_flight``, read by the driver's ``stt_in_flight``)."""
        try:
            earlier = [seg.fixed for seg in self._segments]
            result = await self._fixer.fix(raw, question=self._last_question(), earlier=earlier)
        except Exception as exc:  # noqa: BLE001
            logger.warning("asr fix failed unexpectedly: %s", type(exc).__name__)  # the type only, no text
            return ev, _Seg(raw, AsrSegment(raw=raw[:ASR_MAX_RAW]))  # the raw words stay on record
        logger.info(result.log_line())  # counts only
        seg = _Seg(result.text, result.segment, result.total_ms)
        return (_with_text(ev, result.text) if result.text != raw else ev), seg

    # ----- FINALs waiting inside LiveKit (live run g2) -----

    def undelivered_finals(self) -> int:
        """How many FINALs the stt_node yielded that no ``deliver_turn`` has taken yet (the driver reads this as
        "a turn is still on its way"). Expired ones (see ``UNDELIVERED_TTL_S``) are dropped first."""
        self._expire_if_idle()
        return len(self._held)

    def clear_undelivered(self) -> None:
        """Forget the tracked FINALs without a word (the session closed: nothing is lost any more)."""
        self._held = []
        self._arm_undelivered_timer()

    @staticmethod
    def _report_lost(entries: list[_Held]) -> None:
        if entries:
            logger.warning("candidate text not delivered: %d segments, %d chars", len(entries),
                           sum(len(h.text) for h in entries))

    def _track_yielded(self, text: str, seg: _Seg | None) -> None:
        self._held.append(_Held(text, time.monotonic(), seg))
        self._arm_undelivered_timer()

    @staticmethod
    def _ordered_run(held: list[_Held], want: str) -> tuple[int, int] | None:
        """``(i, j)``: the first run ``held[i:j]`` whose words, joined in order the way LiveKit joins FINALs
        (``f"{a} {b}"``), equal ``want`` (whitespace normalised). None when no run does."""
        for i in range(len(held)):
            got = ""
            for j in range(i, len(held)):
                got = f"{got} {_norm(held[j].text)}".strip()
                if got == want:
                    return i, j + 1
                if not want.startswith(got):
                    break
        return None

    def _take_held(self, text: str) -> list[_Held]:
        """A turn was delivered: take its FINALs. The first run whose joined words equal the turn's text (ordered,
        whitespace-normalised); a short follow-up that is merely contained in the text (``Dạ.``) is not part of it.
        Without such a run (a G2 commit text with interim words) the ones whose words are inside ``text`` (plain
        containment). FINALs before the match never reached a turn (stale) and are reported; the ones after it are
        newer than this turn and stay for the next. An empty turn takes nothing (LiveKit committed no words);
        a turn with no match drops and reports everything."""
        want = _norm(text)
        if not self._held or not want:
            return []
        held = self._held
        run = self._ordered_run(held, want)
        if run is not None:
            stale, taken, rest = held[:run[0]], held[run[0]:run[1]], held[run[1]:]
        else:
            hits = [k for k, h in enumerate(held) if h.text.strip() and h.text.strip() in text]
            if hits:
                stale = [h for k, h in enumerate(held[:hits[-1]]) if k not in hits]
                taken, rest = [held[k] for k in hits], held[hits[-1] + 1:]
            else:
                stale, taken, rest = held, [], []
        self._held = rest
        self._report_lost(stale)
        self._arm_undelivered_timer()
        return taken

    def _busy_now(self) -> bool:
        """The candidate speaks (a segment is open, or the worker says so) or an STT request / fix is running."""
        if self._speech_open_at is not None and time.monotonic() - self._speech_open_at < _OPEN_SPEECH_MAX_S:
            return True
        if self._fixer is not None and self._fixer.in_flight > 0:
            return True
        if self._busy is not None:
            try:
                return bool(self._busy())
            except Exception:  # noqa: BLE001 - a hook must never break the expiry
                return False
        return False

    def _expire_if_idle(self) -> None:
        """Forget the tracked FINALs when ``UNDELIVERED_TTL_S`` passed since the candidate's last activity and
        nobody is speaking or being transcribed: ONE warning (counts only) that this candidate text was lost."""
        if not self._held:
            return
        idle_since = max(self._held[-1].at, self._activity_at)
        if time.monotonic() - idle_since < UNDELIVERED_TTL_S or self._busy_now():
            return
        self._report_lost(self._held)
        self._held = []
        self._arm_undelivered_timer()

    def _on_undelivered_timer(self) -> None:
        self._undelivered_handle = None
        self._expire_if_idle()
        self._arm_undelivered_timer()

    def _arm_undelivered_timer(self) -> None:
        """One timer for the expiry check; re-armed after any change (none when nothing is tracked)."""
        if self._undelivered_handle is not None:
            self._undelivered_handle.cancel()
            self._undelivered_handle = None
        if not self._held:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller): the next read expires them
            return
        due = max(self._held[-1].at, self._activity_at) + UNDELIVERED_TTL_S - time.monotonic()
        delay = due if due > 0 else _BUSY_RECHECK_S  # overdue means busy: look again soon
        self._undelivered_handle = loop.call_later(delay + 0.001, self._on_undelivered_timer)

    async def stt_node(self, audio, model_settings) -> AsyncIterator:  # noqa: ANN001
        """R1: drop a FINAL transcript that is a known STT hallucination; other events pass.

        S3: log VAD segment length and STT latency / empty answers (lengths only, no text).

        ASR fixer (only with a ``fixer``): a kept FINAL is corrected after the hallucination filter and before
        ``on_text`` (so the driver sees the turn as pending the whole time: the fix counts as an STT request in
        flight). The generator is sequential: events after a FINAL wait for its fix (at most the fixer's cap), so
        the next segment's ``vad segment`` log line can come up to that much late; the audio and the next STT
        request keep running in StreamAdapter meanwhile (Claude chọn: no second task, no reordering of FINALs).
        """
        meter = SpeechMeter(on_empty=self._on_empty)

        def _log(line: str | None) -> None:
            if line is not None:
                logger.info(line)

        try:
            async for ev in Agent.default.stt_node(self, audio, model_settings):
                if not isinstance(ev, str):
                    if ev.type == stt.SpeechEventType.START_OF_SPEECH:
                        self._speech_open_at = self._activity_at = time.monotonic()
                        _log(meter.start())
                    elif ev.type == stt.SpeechEventType.END_OF_SPEECH:
                        self._speech_open_at, self._activity_at = None, time.monotonic()
                        _log(meter.end())
                text = ev if isinstance(ev, str) else (
                    ev.alternatives[0].text
                    if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives
                    else ""
                )
                if text:
                    _log(meter.final(len(text)))
                if text and is_hallucination(text):
                    logger.info("dropped a hallucinated STT transcript (%d chars)", len(text))
                    self._call_hook(self._on_drop, "on_drop")
                    continue
                seg = None
                if text and self._fixer is not None:
                    ev, seg = await self._fix_final(ev, text)
                if text:  # what LiveKit now holds for its turn: the fixed words, or the raw ones
                    self._track_yielded(ev if isinstance(ev, str) else ev.alternatives[0].text, seg)
                if text and self._on_text is not None:
                    try:
                        self._on_text()
                    except Exception:  # noqa: BLE001 - a hook must never break the stt_node
                        logger.warning("on_text hook failed", exc_info=True)
                yield ev
        finally:
            self._speech_open_at = None  # the stream ended: no segment is open any more
            _log(meter.close())

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:  # noqa: ANN001
        self.deliver_turn(new_message.text_content or "")

    def deliver_turn(self, text: str) -> None:
        """Hand one finished turn on: the whole-turn hallucination filter, then ``on_turn``."""
        # first: a dropped turn must not leave its FINALs (and their fixer records) for the next one
        segs = [h.seg for h in self._take_held(text) if h.seg is not None]
        if is_hallucination(text):  # R1 lớp C: lọt qua stt_node (turn ghép) thì chặn ở đây
            logger.info("dropped a hallucinated turn (%d chars)", len(text))
            self._call_hook(self._on_drop_turn, "on_drop_turn")
            return
        if self._fixer is None:
            coro = self._on_turn(text)
        else:
            # the audit trail goes along only when something was replaced (every segment then, in order)
            asr = [s.segment.model_dump(mode="json") for s in segs] if any(
                s.segment.replacements for s in segs) else None
            ms = segs[-1].total_ms if segs else 0  # the last segment's fix time (Task 13 reads this line)
            logger.info("asr fix turn: %d segments, last %d ms", len(segs), ms)
            coro = self._on_turn(text, asr)
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _build_orchestrator_session(config: SessionConfig, stt_inner: DualPromptSTT | None = None) -> AgentSession:
    """STT + TTS + VAD only: the words come from the Orchestrator, so no llm, no MCP. ``stt_inner``: the layer-1 dual STT
    (it sits inside the probe, so one segment is still one request in flight)."""
    return AgentSession(
        stt=ProbedSTT(stt_inner if stt_inner is not None else build_stt(settings, config.language)),
        tts=build_tts(settings, config.language),
        vad=silero.VAD.load(min_speech_duration=settings.orchestrator_vad_min_speech_s),
        turn_handling=_build_turn_handling(config),
    )


def _stt_in_flight(session) -> int:  # noqa: ANN001
    """G2: STT requests running on the session's probe (0 before the session exists)."""
    return getattr(getattr(session, "stt", None), "in_flight", 0)


class _UserBusy:
    """R7: busy while the candidate speaks, and for a short while after they stop."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._session = None
        self._stopped_at: float | None = None

    def attach(self, session: AgentSession) -> None:
        self._session = session

        @session.on("user_state_changed")
        def _on_state(ev) -> None:  # noqa: ANN001 (livekit event type)
            if ev.old_state == "speaking" and ev.new_state != "speaking":
                self._stopped_at = self._clock()

    def speaking_now(self) -> bool:
        """G2: the candidate speaks right now (no quiet window)."""
        return self._session is not None and self._session.user_state == "speaking"

    def __call__(self) -> bool:
        if self._session is None:
            return False
        if self._session.user_state == "speaking":
            return True
        return (
            self._stopped_at is not None
            and self._clock() - self._stopped_at < _ORCH_USER_QUIET_S
        )


class _AgentBusy:
    """I1: busy while the agent speaks, so no tick (and no silence nudge) lands during a question."""

    def __init__(self) -> None:
        self._session = None

    def attach(self, session: AgentSession) -> None:
        self._session = session

    def __call__(self) -> bool:
        return self._session is not None and self._session.agent_state == "speaking"


def _rejoin_window_s() -> float:
    return float(TimingRules().rejoin_window_s)


def _is_candidate(participant) -> bool:  # noqa: ANN001 (livekit Participant)
    """Only the candidate counts (join-token identity ``candidate-<interview_id>``), not HR/agents."""
    return str(getattr(participant, "identity", "") or "").startswith("candidate-")


async def _leave_orchestrator_room(
    ctx: JobContext,
    driver: OrchestratorDriver,
    *,
    candidate_gone: bool | None = None,
    close_timeout_s: float | None = None,
) -> None:
    """Leave sequence (R13): disconnect the room (ctx.shutdown() alone does not, in livekit-agents
    1.6.9, so join-token could still see this agent on a reload), then tell the server the
    candidate left, then let the job end.

    v2 (F6) passes ``candidate_gone``: True only when the candidate left on their own, so the worker's own disconnect
    says nothing about them; ``close_timeout_s`` bounds the wait for that call. v1 passes neither."""
    try:
        await asyncio.wait_for(ctx.room.disconnect(), _ORCH_DISCONNECT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - leaving anyway
        logger.warning("room disconnect failed or timed out: %r", exc)
    bound = _ORCH_CLOSE_TIMEOUT_S if close_timeout_s is None else close_timeout_s
    try:
        closing = driver.on_session_closed() if candidate_gone is None else driver.on_session_closed(candidate_gone=candidate_gone)
        await asyncio.wait_for(closing, bound)
    except asyncio.TimeoutError:
        logger.warning("orchestrator candidate_left did not finish in %.0f s", bound)
    ctx.shutdown()


async def _cancel(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _run_orchestrator_session(
    ctx: JobContext, metadata: dict, backend: BackendClient | None, v2: V2Start | None = None
) -> bool:
    """Run one interview through the Orchestrator. False = it was unreachable at start (R12):
    nothing of LiveKit was built, the caller decides (legacy fallback or end).

    ``v2`` (``worker_v2.run_v2_session``, screening/ai only): the session already exists, so there is no backend
    (``backend`` is None) and no ``start``; the job's one v2 client / ``EventIds`` / first view come with it, and the v2
    pieces (HR mirror, proctoring, interviewer presence, waiting for the candidate) replace their v1 twins."""
    config = SessionConfig.from_metadata(metadata)
    interview_id = config.interview_id
    if v2 is None:
        detail = await backend.fetch_interview_context(interview_id)
        # KEO TẠM — xoá khi: B8 (BE tạo buổi theo hợp đồng; worker chỉ gửi {"interview_id"} và nhận buổi đã có)
        body = {
            "interview_id": interview_id,
            "voxhire_detail": detail,
            "default_level": settings.orchestrator_default_level,
        }

    user_busy = _UserBusy()
    agent_busy = _AgentBusy()
    fixer = _build_asr_fixer(config.language)  # before the driver: it reads the fixer's in_flight and vocabulary
    dual = _build_dual_stt(config.language, fixer, config.silence_threshold_ms / 1000.0)  # layer 1; None unless the fixer exists and the style is not "off"
    t0_box: list[Callable[[], float | None]] = [lambda: None]  # v2: the proctor t0 exists after its wiring below
    driver = OrchestratorDriver(
        v2.client if v2 is not None else OrchestratorClient(settings.orchestrator_url),
        backend,
        interview_id,
        max_failures=settings.orchestrator_max_failures,
        unreachable_s=settings.orchestrator_unreachable_s,
        user_busy=user_busy,
        agent_busy=agent_busy,
        # the fixer's time counts as an STT request in flight: a turn being corrected is a turn on its way
        stt_in_flight=lambda: _stt_in_flight(driver.session) + (fixer.in_flight if fixer is not None else 0),
        # live run g2: a FINAL yielded to LiveKit and not delivered yet is a turn on its way (fixer or not)
        undelivered_finals=lambda: voice.undelivered_finals(),
        report_playout=True,  # R6: the server counts the silence window from the end of playout
        **({"on_vocabulary": _vocabulary_handler(fixer, dual), "asr_in_flight": lambda: fixer.in_flight}
           if fixer is not None else {}),
        **({"contract": "v2", "event_ids": v2.event_ids, "t0": lambda: t0_box[0](),
            "candidate_in_room": lambda: candidate_present(ctx.room, interview_id)} if v2 is not None else {}),
    )
    if v2 is not None:
        driver.set_mode(v2.view)
    mirror = _RoomMirror(ctx.room, _hr_identity(interview_id)) if v2 is None else HrMirrorV2(ctx.room, interview_id)
    driver.on_view = mirror.on_view  # every Orchestrator reply: ui:progress + HR's queue
    try:
        view = (await driver.start(body)) if v2 is None else v2.view
    except OrchestratorUnavailable as exc:
        logger.warning("orchestrator unavailable for interview %s: %s", interview_id, exc)
        if dual is not None:
            await dual.aclose()
        return False
    except BaseException:  # the session never got the dual: close its two clients before the error goes on
        if dual is not None:
            await dual.aclose()
        raise

    session = _build_orchestrator_session(config, **({"stt_inner": dual} if dual is not None else {}))
    driver.session = session
    user_busy.attach(session)
    agent_busy.attach(session)

    # R4: the two timestamps the driver measures the merge window with (livekit state changes)
    @session.on("agent_state_changed")
    def _agent_state(ev) -> None:  # noqa: ANN001 (livekit event type)
        if ev.new_state == "speaking":
            driver.note_agent_speaking()

    @session.on("user_state_changed")
    def _user_state(ev) -> None:  # noqa: ANN001 (livekit event type)
        if ev.new_state == "speaking":
            driver.note_user_speaking()

    # The pacing clock is legacy-only: the Orchestrator owns timing. The session does not add
    # the candidate's turn to its chat context (no LLM), so on_turn records it itself.
    record = _wire_transcript(
        session, backend, interview_id, TranscriptLog(), None, record_candidate=False
    )  # v2: backend None, nothing is flushed (the Orchestrator keeps the transcript)

    async def on_turn(text: str, asr: list[dict] | None = None) -> None:
        if text.strip():
            record("candidate", text)  # the corrected words, as the Orchestrator gets them
        if asr is None:
            await driver.on_candidate_turn(text)
        else:
            await driver.on_candidate_turn(text, asr)

    voice = OrchestratorVoiceAgent(on_turn, on_drop=driver.note_dropped_transcript,
                                   on_empty=driver.note_segment_empty, on_text=driver.note_user_text,
                                   on_drop_turn=driver.note_dropped_turn,
                                   fixer=fixer, last_question=lambda: driver.last_said,
                                   # candidate speaking / an STT request running: the tracked FINALs do not expire
                                   busy=lambda: user_busy.speaking_now() or _stt_in_flight(session) > 0)
    closed = asyncio.Event()
    # v2: the proctoring close push (+ worker_closed) starts on its own event, set only AFTER the leave sequence has sent
    # (or skipped) candidate_left: both use the driver's send lock and candidate_left waits for it only 0.5 s
    proctor_closed = asyncio.Event()
    mic = MicWatch()  # S2: the candidate's own mic mute state
    if v2 is None:
        _wire_proctoring(ctx, closed, backend, interview_id)
    else:  # marks go only to the Orchestrator; the reader of the room's t0 feeds candidate_joined
        t0_box[0] = wire_proctoring_v2(ctx, proctor_closed, interview_id, driver.send_event, v2.job_id)
        wire_voice_reports(session, driver, closed)

        @ctx.room.on("disconnected")
        def _on_room_gone(*_) -> None:  # noqa: ANN002
            # The worker's own disconnect (kicked by a newer job, room closed): RoomIO does not close the session for
            # it, so stop the loop here. candidate_out is left alone: nothing is said about the candidate.
            closed.set()
    _wire_end_control(ctx, closed, on_end=driver.mark_ended)  # R14

    @session.on("close")
    def _on_close(_ev) -> None:  # noqa: ANN001 (livekit event type)
        voice.clear_undelivered()  # nothing yielded is coming any more (and its timer must not outlive the session)
        closed.set()  # reload / leave: R13a, handled after the loop

    # R13b (controller ruling, corrected): a network drop while the AgentSession is still open.
    # A clean leave/reload (client-initiated) also fires participant_disconnected, just BEFORE
    # RoomIO closes the session: that one belongs to the close path, so it is ignored here.
    # The frontend SDK reconnects with its old token without calling join-token, so no new agent
    # is dispatched: keep this job. driver.on_dropped sends candidate_left WITHOUT ending (ticks
    # pause), and a rejoin_window_s timer starts. participant_connected inside the window
    # cancels it and the driver sends candidate_rejoined (the server FSM repeats the open line);
    # when the window runs out the server gets one tick (its deadline fires) and we leave.
    away = False
    candidate_out = False  # v2 (F6): the candidate is out of the room right now: the only reason for candidate_left at close
    expiring = False  # the timer fired: too late for a rejoin, we are leaving
    rejoin_timer: asyncio.Task | None = None
    background: set[asyncio.Task] = set()
    presence_lock = asyncio.Lock()  # left / rejoined reach the driver in the order they happened

    def _spawn(coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)
        return task

    async def _presence(call) -> None:
        async with presence_lock:
            await call()

    def _mic_changed(is_muted: bool) -> None:
        """S2: a mic state was seen; only a change of the candidate's OWN mute goes to the driver."""
        state = mic.muted(is_muted)
        if state is not None:
            logger.info("candidate mic %s reported", "muted" if state else "unmuted")
            _spawn(driver.on_mic(state))

    def _report_mic() -> None:
        """S2: read the candidate's mic as it is now (at join, after a rejoin)."""
        for participant in ctx.room.remote_participants.values():
            if not _is_candidate(participant):
                continue
            for publication in participant.track_publications.values():
                if publication.source == rtc.TrackSource.SOURCE_MICROPHONE:
                    _mic_changed(bool(publication.muted))
                    return

    async def _reconnected() -> None:
        await driver.on_reconnected()
        _report_mic()  # the server cleared the mic state when the candidate left

    async def _rejoin_expired() -> None:
        nonlocal expiring
        await asyncio.sleep(_rejoin_window_s() + _REJOIN_GRACE_S)
        expiring = True
        logger.info("interview %s: candidate did not come back in time — leaving", interview_id)
        await driver.on_window_expired()
        closed.set()

    @ctx.room.on("participant_disconnected")
    def _on_participant_left(participant) -> None:  # noqa: ANN001 (livekit Participant)
        nonlocal away, rejoin_timer, candidate_out
        if v2 is not None and _is_candidate(participant):
            candidate_out = True
        if not _is_candidate(participant) or closed.is_set() or driver.ended or away:
            return
        if getattr(participant, "disconnect_reason", None) in DEFAULT_CLOSE_ON_DISCONNECT_REASONS:
            return  # clean leave: the session close that follows handles it
        away = True
        mic.reset()  # S2: the server clears the mic state on candidate_left; it is read again on return
        _spawn(_presence(driver.on_dropped))
        rejoin_timer = asyncio.create_task(_rejoin_expired())

    @ctx.room.on("participant_connected")
    def _on_participant_back(participant) -> None:  # noqa: ANN001 (livekit Participant)
        nonlocal away, rejoin_timer, candidate_out, expiring
        if v2 is not None and _is_candidate(participant):
            candidate_out = False
        if not closed.is_set():
            mirror.republish()  # a reloaded page or a late HR observer gets the state again
        # v1: after the local window ran out the return is ignored. v2 (M2): the server's rejoin hold may still accept
        # them, so it decides: candidate_rejoined goes out and its reply says if it is too late (an end state ends the job)
        if not _is_candidate(participant) or closed.is_set() or not away or (expiring and v2 is None):
            return
        expiring = False
        away = False
        if rejoin_timer is not None:
            rejoin_timer.cancel()
            rejoin_timer = None
        _spawn(_presence(_reconnected))

    def _mic_event(participant, publication, is_muted: bool) -> None:  # noqa: ANN001 (livekit types)
        if _is_candidate(participant) and publication.source == rtc.TrackSource.SOURCE_MICROPHONE:
            _mic_changed(is_muted)

    @ctx.room.on("track_muted")
    def _on_track_muted(participant, publication) -> None:  # noqa: ANN001 (livekit types)
        _mic_event(participant, publication, True)

    @ctx.room.on("track_unmuted")
    def _on_track_unmuted(participant, publication) -> None:  # noqa: ANN001 (livekit types)
        _mic_event(participant, publication, False)

    @ctx.room.on("track_published")
    def _on_track_published(publication, participant) -> None:  # noqa: ANN001 (livekit types)
        # NB: this event passes (publication, participant), the reverse of track_muted / track_unmuted.
        # A mic published already muted never fires track_muted.
        if publication.muted:
            _mic_event(participant, publication, True)

    closed_wait: asyncio.Task | None = None
    if v2 is not None:
        # F1: the keepalive starts here, before the connect and the wait for the candidate, so both are covered (nothing
        # awaits between the driver and here). M3: it stops on any exit of the try below (``except``) or of the leave.
        driver.start_keepalive()
    try:
        await ctx.connect(auto_subscribe=_AUTO_SUBSCRIBE)
        if v2 is not None:  # interviewers / HR joining or leaving, told to the Orchestrator (spec 5.2)
            wire_interviewer_presence(ctx.room, interview_id, driver.send_event)
            candidate_out = not candidate_present(ctx.room, interview_id)
        if fixer is not None:
            # the first G2P call loads the model (milliseconds, more on a cold disk): do it here, not on the first candidate turn
            try:
                await asyncio.to_thread(phonetic.keys, ["khởi động"])
            except Exception as exc:  # noqa: BLE001 - the fixer copes (a failed fix passes the raw words)
                logger.warning("asr fix g2p warm-up failed: %s", type(exc).__name__)
        # Link the candidate explicitly: by default RoomIO links the FIRST standard participant,
        # which would be HR if they join first (then a clean leave closes nothing).
        await session.start(
            agent=voice,
            room=ctx.room,
            room_options=room_io.RoomOptions(participant_identity=f"candidate-{interview_id}"),
        )
        if v2 is not None:
            # F4: the Q&A resumes only once the candidate is in the room; the view is read again after the wait
            view = await await_candidate_view(
                ctx.room, interview_id, view, driver.fetch_view, closed, driver.on_candidate_absent
            )
            if view is None:  # the session ended (or the job closed) while nobody was there: nothing to tell the server
                candidate_out = False
                closed.set()
        if view is not None:
            # Always: the driver holds candidate turns until bootstrap ran, even for precheck/in_quiz.
            await driver.bootstrap(view)
            _report_mic()  # S2: a mic that was already muted when the candidate joined

        closed_wait = asyncio.create_task(closed.wait())
        while not closed.is_set() and not driver.ended:
            tick = asyncio.create_task(driver.tick_once())
            # a slow tick must not delay leaving: race it against close
            await asyncio.wait({tick, closed_wait}, return_when=asyncio.FIRST_COMPLETED)
            if not tick.done():
                await _cancel(tick)
            if closed.is_set() or driver.ended:
                break
            try:  # wait one tick interval, but wake at once on close
                await asyncio.wait_for(asyncio.shield(closed_wait), timeout=_ORCH_TICK_S)
            except asyncio.TimeoutError:
                pass
    except BaseException:
        if v2 is not None:  # M3: the job failed before the leave: nothing else would stop the keepalive
            driver.mark_ended()
        raise
    finally:
        if rejoin_timer is not None:
            rejoin_timer.cancel()
        if closed_wait is not None:
            closed_wait.cancel()

    # R13a: leave the room, tell the server, then end the job.
    if v2 is None:
        await _leave_orchestrator_room(ctx, driver)
    else:  # F6: candidate_left only if the candidate is the one who left, not when this worker was kicked
        try:
            await _leave_orchestrator_room(
                ctx, driver, candidate_gone=candidate_out, close_timeout_s=V2_CLOSE_TIMEOUT_S
            )
        finally:
            driver.mark_ended()  # M3: also when the leave itself was cut short: the keepalive must not outlive the job
            proctor_closed.set()  # candidate_left is out (or skipped): now the last marks and worker_closed
    if background:  # let an in-flight drop/rejoin finish before cancelling what is left
        await asyncio.wait(set(background), timeout=_ORCH_BACKGROUND_WAIT_S)
    for task in list(background):
        task.cancel()
    return True


def _bridge_livekit_env() -> None:
    """Expose LiveKit credentials to the LiveKit CLI.

    ``config.Settings`` loads the repo-root ``.env`` into our settings object,
    but the LiveKit CLI reads ``LIVEKIT_*`` straight from ``os.environ`` and does
    not load that file. Bridge the values across so a single ``.env`` stays the
    source of truth. ``console`` mode runs fully local (mic/speakers) and never
    dials the server, so fall back to dev placeholders to keep it zero-config.
    """
    os.environ.setdefault(
        "LIVEKIT_URL", settings.livekit_url or "ws://localhost:7880"
    )
    os.environ.setdefault(
        "LIVEKIT_API_KEY", settings.livekit_api_key or "devkey"
    )
    os.environ.setdefault(
        "LIVEKIT_API_SECRET", settings.livekit_api_secret or "devsecret"
    )


def _start_health_server() -> None:
    """Minimal HTTP server on PORT (default 8080) for container liveness probes.

    Container platforms commonly probe GET /health on $PORT before routing
    traffic or marking a service healthy. The LiveKit worker doesn't expose
    HTTP, so we spin up a tiny server in a daemon thread that stays alive for
    the worker's lifetime.
    """
    import http.server
    import threading

    port = int(os.environ.get("PORT", 8080))

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                body = b'{"status":"ok","service":"interview-agent"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_) -> None:  # suppress per-request stdout noise
            pass

    server = http.server.HTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("health server listening on :%d", port)


if __name__ == "__main__":
    _bridge_livekit_env()
    _start_health_server()
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            request_fnc=accept_job,
            agent_name=settings.agent_name,
        )
    )
