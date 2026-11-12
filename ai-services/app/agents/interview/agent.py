import asyncio
import dataclasses
import json
import logging
import os
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple

import httpx
from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    TurnHandlingOptions,
    WorkerOptions,
    cli,
    room_io,
    stt,
)
from livekit.agents.stt import SpeechEventType, StreamAdapter
from livekit.agents.voice.room_io import RoomOptions
from livekit.agents.voice.room_io.types import DEFAULT_CLOSE_ON_DISCONNECT_REASONS
from livekit.plugins import silero
from livekit.plugins.turn_detector.multilingual import MultilingualModel

from app.agents.interview.log_redact import install_log_redaction
from app.agents.interview.mic_watch import MicWatch
from app.agents.interview.proctor_policy import RETURN_KINDS, STILL_AWAY, ProctorEpisodes
from app.agents.interview.room_counter import persist_count, read_count
from app.agents.interview.speech_meter import SpeechMeter
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.workflow import build_interviewer_agent
from app.agents.interview.lifecycle import load_mock_session, prepare_session
from app.asr_fix import phonetic
from app.asr_fix.dual_stt import DEFAULT_SILENCE_THRESHOLD_S, DualPromptSTT
from app.asr_fix.fixer import AsrFixer
from app.asr_fix.llm_fix import LlmCorrector, build_llm_client
from app.asr_fix.prompt import build_whisper_prompt
from app.config import settings
from app.contracts import ASR_MAX_RAW, AsrSegment
from app.agents.interview.domain.pacing import (
    PacingClock,
    PacingSignal,
    is_terminal,
    signal_instruction,
)
from app.agents.interview.domain.question_engine import (
    REPROMPT_LINES,
    SKIP_LINES,
    WRAP_UP_INSTRUCTIONS,
    CurrentQuestion,
    EngineAction,
    EngineActionKind,
    QuestionEngine,
)
from app.agents.interview.domain.plan_models import PlanQuestion
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog
from app.agents.interview.orchestrator_path import (
    OrchestratorClient,
    OrchestratorDriver,
    OrchestratorUnavailable,
)
from app.infra.backend_client import BackendClient
from app.infra.llm import build_llm
from app.infra.mcp_client import build_mcp_server
from app.infra.stt import build_stt
from app.infra.tts import build_tts
from app.orchestrator.config import TimingRules
from app.orchestrator.utterance import is_hallucination

logger = logging.getLogger("interview-agent")

_ORCH_TICK_S = 1.0  # Orchestrator path: pause between two ticks
_ORCH_USER_QUIET_S = 3.0  # R7: the candidate counts as busy this long after they stop speaking
_ORCH_CLOSE_TIMEOUT_S = 10.0  # R13: how long to wait for candidate_left after leaving the room
_ORCH_DISCONNECT_TIMEOUT_S = 5.0  # bound for ctx.room.disconnect() when leaving
_ORCH_BACKGROUND_WAIT_S = 5.0  # bound for in-flight drop/rejoin calls at cleanup
_REJOIN_GRACE_S = 2.0  # the window timer fires this long after rejoin_window_s (server clock)


# The candidate publishes their camera for the HR observer; the worker only
# listens (candidate mic + the HR sidecar's mic), so it never pulls video.
_AUTO_SUBSCRIBE = AutoSubscribe.AUDIO_ONLY


def _start_options(real_dispatch: bool, interview_id: str) -> dict:
    """``session.start`` room kwargs for the dispatch mode (P14 pin).

    Real dispatch pins RoomIO to the candidate identity so the voice pipeline
    links the candidate — never an early-joining observer (unpinned, RoomIO
    links the FIRST qualifying participant by arrival order). Console/dev
    mode stays unpinned: testers join with arbitrary identities.
    """
    if not real_dispatch:
        return {}
    return {
        "room_options": RoomOptions(
            participant_identity=f"candidate-{interview_id}"
        )
    }


async def entrypoint(ctx: JobContext) -> None:
    install_log_redaction()  # LiveKit's records carry candidate words: lengths only (idempotent)
    metadata = json.loads(ctx.job.metadata) if ctx.job.metadata else {}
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
    logger.info("prepared session for interview %s", config.interview_id)

    agent = build_interviewer_agent(plan, config, mcp_servers=mcp_servers)

    session = AgentSession(
        stt=ProbedSTT(build_stt(settings, config.language)),
        llm=build_llm(settings),
        tts=build_tts(settings, config.language),
        vad=silero.VAD.load(),
        turn_handling=_build_turn_handling(config),
        mcp_servers=mcp_servers,
    )

    transcript = TranscriptLog()
    clock = _build_clock(config)

    # Stop pacing the moment the session closes (e.g. participant disconnect);
    # otherwise generate_reply raises "AgentSession isn't running".
    closed = asyncio.Event()

    @session.on("close")
    def _on_close(_ev) -> None:  # noqa: ANN001 (livekit event type)
        closed.set()

    # Shared flag: set while a proctoring reminder (say + resume reply) is
    # in progress so the pacing loop skips its own generate_reply and the two
    # producers never race on the session's speech pipeline. Built before the
    # driver so proctoring and the engine see the same event.
    reminding = asyncio.Event()

    # Question-engine driver (P10b): None when the flag is off or the plan
    # carries no paced questions (v1) → the legacy LLM-led flow, unchanged.
    driver = _build_driver(session, plan, config, closed, reminding)

    # HR voice sidecar (P14 tier 2, HR_VOICE_ENABLED): a second STT stream
    # transcribes the observer's mic into the transcript as role "hr". The
    # StreamAdapter wrap is mandatory — the plugin's raw stream() would dial
    # a /realtime websocket our whisper-compatible endpoint does not serve
    # (the framework wraps the session STT the same way). Kill-switched and
    # real-dispatch-only; the agent pipeline itself never sees HR audio (the
    # pinned input below drops every non-candidate track).
    hr_voice: "HRVoiceSidecar | None" = None
    if real_dispatch and settings.hr_voice_enabled:
        hr_voice = HRVoiceSidecar(
            stt=StreamAdapter(
                stt=build_stt(settings, config.language),
                vad=silero.VAD.load(),
            ),
            identity=f"hr-{config.interview_id}",
        )
        logger.info("hr voice sidecar armed for hr-%s", config.interview_id)

    await ctx.connect(auto_subscribe=_AUTO_SUBSCRIBE)
    # Wired after connect (no event can fire before session.start): the
    # transcript wiring publishes ui:transcript to the connected room.
    _wire_transcript(
        session,
        backend,
        config.interview_id,
        transcript,
        clock,
        driver,
        ctx.room,
        hr_voice=hr_voice,
        closed=closed,
    )
    # Pin the voice pipeline to the candidate (P14): unpinned, RoomIO links
    # the FIRST qualifying participant by arrival order — an HR observer
    # joining before the candidate would capture the link (every candidate
    # track ignored forever, and with close_on_disconnect the observer's
    # browser closing would kill the whole session). Console/dev mode stays
    # unpinned (testers join with arbitrary identities).
    await session.start(
        agent=agent,
        room=ctx.room,
        **_start_options(real_dispatch, config.interview_id),
    )

    _wire_proctoring(
        session,
        ctx,
        closed,
        reminding,
        backend,
        config.interview_id,
        config.language,
        driver,
    )
    _wire_end_control(ctx, closed)
    # HR observer controls (P12): skip / mic / speak-as, relayed by the
    # backend. Wired for every session — the relays simply never arrive when
    # nobody observes.
    _wire_hr_control(session, ctx, closed, reminding, driver, config.interview_id)
    if driver is not None:
        # Room wiring for the engine: ui:phase_changed broadcasts + mode
        # tracking (the backend's ui:switch_mode goes to all participants),
        # and the HR observer's question queue (sent to HR only).
        driver.wire_room(ctx.room, _hr_identity(config.interview_id))

    # Intro spoken verbatim (no LLM, no token cap). Language matches the
    # session: "vi" → Vietnamese variants, anything else → English variants.
    _intro_lang = "vi" if str(config.language or "").lower().startswith("vi") else "en"
    await session.say(random.choice(_INTRO_DATA[_intro_lang]))
    if driver is not None:
        # Engine-driven session: the driver asks the first planned question
        # verbatim (the LLM only ever reacts — see the engine prompt variant).
        driver.start()
    else:
        # After the intro the LLM knows the candidate's name and role from
        # interview_brief in the system prompt; it addresses them directly and
        # asks the first question. tool_choice="none" avoids the MCP-loop delay.
        await session.generate_reply(
            instructions="You just introduced yourself. "
            "If the candidate has already said something (e.g. 'Hi', 'Hello', 'Ready'), "
            "acknowledge it warmly with one short phrase before continuing. "
            "Then address the candidate by name from your context, briefly acknowledge "
            "the role they are applying for, and ask your very first interview question "
            "— one concise question — then stop and wait for their answer. "
            "Do NOT repeat the introduction.",
            tool_choice="none",
        )

    clock.start()
    await _run_pacing(session, clock, closed, reminding, driver)


def uses_orchestrator(language: str | None, languages: list[str]) -> bool:
    """True when ``language`` starts with one of ``languages`` (case-insensitive); None → False."""
    lang = str(language or "").lower()
    return bool(lang) and any(lang.startswith(p.lower()) for p in languages if p)


# A FINAL the stt_node yielded and no ``deliver_turn`` consumed yet is a candidate turn still on its way inside LiveKit.
# It counts as lost (LiveKit skipped its end-of-turn, e.g. during an uninterruptible reminder) when this long has passed
# since the candidate's LAST activity (the newest FINAL, the last start / end of a speech segment) with nobody speaking
# and no STT request or fix running: it is then forgotten and ONE warning with counts is logged, so a dropped turn can
# never keep the session pending. Measured from the newest activity, not the oldest FINAL: a long answer in several
# segments commits 1.5 s after its last one, long after the first FINAL (review I1). Claude chọn: 8 s, above the 6 s
# reminder deferral bound, so for text the deferral waited for it gives up first and the G2 commit rescues it.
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
        # does not say when it clears a turn (a reminder, an interrupted answer), so deliver_turn takes the turn's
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

    def on_turn_cleared(self) -> None:
        """LiveKit's turn was cleared (a reminder's clean-up): what was still tracked is lost, so it is reported
        once (counts only) and forgotten."""
        self._report_lost(self._held)
        self.clear_undelivered()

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
        """Hand one finished turn on: the whole-turn hallucination filter, then ``on_turn``.

        G2: a turn a proctoring reminder committed comes in here too (LiveKit does not run
        ``on_user_turn_completed`` while a reminder that cannot be interrupted is playing)."""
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

    @property
    def stopped_at(self) -> float | None:
        """G2: when the candidate's last speech stopped (this object's clock), None if never."""
        return self._stopped_at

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


async def _leave_orchestrator_room(ctx: JobContext, driver: OrchestratorDriver) -> None:
    """Leave sequence (R13): disconnect the room (ctx.shutdown() alone does not, in livekit-agents
    1.6.9, so join-token could still see this agent on a reload), then tell the server the
    candidate left, then let the job end."""
    try:
        await asyncio.wait_for(ctx.room.disconnect(), _ORCH_DISCONNECT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - leaving anyway
        logger.warning("room disconnect failed or timed out: %r", exc)
    try:
        await asyncio.wait_for(driver.on_session_closed(), _ORCH_CLOSE_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("orchestrator candidate_left did not finish in %.0f s", _ORCH_CLOSE_TIMEOUT_S)
    ctx.shutdown()


async def _cancel(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _run_orchestrator_session(ctx: JobContext, metadata: dict, backend: BackendClient) -> bool:
    """Run one interview through the Orchestrator. False = it was unreachable at start (R12):
    nothing of LiveKit was built, the caller decides (legacy fallback or end)."""
    config = SessionConfig.from_metadata(metadata)
    interview_id = config.interview_id
    detail = await backend.fetch_interview_context(interview_id)
    # KEO TẠM — xoá khi: B8 (BE tạo buổi theo hợp đồng; worker chỉ gửi {"interview_id"} và nhận buổi đã có)
    body = {
        "interview_id": interview_id,
        "voxhire_detail": detail,
        "default_level": settings.orchestrator_default_level,
    }

    reminding = asyncio.Event()  # set while a proctoring reminder holds the line (R19)
    # G2-C: set while a reminder is deferred (waiting for the candidate's turn): replies wait for it too
    reminder_due = asyncio.Event()
    user_busy = _UserBusy()
    agent_busy = _AgentBusy()
    fixer = _build_asr_fixer(config.language)  # before the driver: it reads the fixer's in_flight and vocabulary
    dual = _build_dual_stt(config.language, fixer, config.silence_threshold_ms / 1000.0)  # layer 1; None unless the fixer exists and the style is not "off"
    driver = OrchestratorDriver(
        OrchestratorClient(settings.orchestrator_url),
        backend,
        interview_id,
        max_failures=settings.orchestrator_max_failures,
        unreachable_s=settings.orchestrator_unreachable_s,
        reminding=reminding,
        reminder_due=reminder_due,
        user_busy=user_busy,
        agent_busy=agent_busy,
        user_speaking=user_busy.speaking_now,  # G2: same clock as the driver (time.monotonic)
        user_stopped_at=lambda: user_busy.stopped_at,
        # the fixer's time counts as an STT request in flight: a turn being corrected is a turn on its way
        stt_in_flight=lambda: _stt_in_flight(driver.session) + (fixer.in_flight if fixer is not None else 0),
        # live run g2: a FINAL yielded to LiveKit and not delivered yet is a turn on its way (fixer or not)
        undelivered_finals=lambda: voice.undelivered_finals(),
        report_playout=True,  # R6: the server counts the silence window from the end of playout
        **({"on_vocabulary": _vocabulary_handler(fixer, dual), "asr_in_flight": lambda: fixer.in_flight}
           if fixer is not None else {}),
    )
    mirror = _RoomMirror(ctx.room, _hr_identity(interview_id))
    driver.on_view = mirror.on_view  # every Orchestrator reply: ui:progress + HR's queue
    try:
        view = await driver.start(body)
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
    )

    async def on_turn(text: str, asr: list[dict] | None = None) -> None:
        if text.strip():
            record("candidate", text)  # the corrected words, as the Orchestrator gets them
        if asr is None:
            await driver.on_candidate_turn(text)
        else:
            await driver.on_candidate_turn(text, asr)

    # G2: built before the proctoring wiring, which hands it the turn a reminder commits
    voice = OrchestratorVoiceAgent(on_turn, on_drop=driver.note_dropped_transcript,
                                   on_empty=driver.note_segment_empty, on_text=driver.note_user_text,
                                   on_drop_turn=driver.note_dropped_turn,
                                   fixer=fixer, last_question=lambda: driver.last_said,
                                   # candidate speaking / an STT request running: the tracked FINALs do not expire
                                   busy=lambda: user_busy.speaking_now() or _stt_in_flight(session) > 0)
    closed = asyncio.Event()
    mic = MicWatch()  # S2: the candidate's own mic, apart from the proctoring mute and its restore
    _wire_proctoring(
        session, ctx, closed, reminding, backend, interview_id, config.language,
        on_end=driver.mark_ended,  # R14
        pending_turn=driver.has_pending_turn,  # G2: commit the candidate's turn, do not drop it
        turn_has_text=lambda: driver.turn_has_text,
        on_committed_turn=voice.deliver_turn,
        on_turn_cleared=voice.on_turn_cleared,
        episodes=ProctorEpisodes(  # S1: count away episodes, not reminders
            end_after=_PROCTOR_END_AFTER,
            cooldown_s=_PROCTOR_REMINDER_COOLDOWN,
            return_events=settings.proctoring_tab_return_events,  # timers only with tab_return
            start_count=read_count(_room_metadata(ctx)),  # R7: a reload keeps the count
        ),
        on_mic_lock=mic.lock_changed,
        reminder_due=reminder_due,
    )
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
        proctor_own = mic.is_proctor_event(is_muted)  # read before muted() consumes the flag
        state = mic.muted(is_muted)
        if state is not None:
            logger.info("candidate mic %s reported", "muted" if state else "unmuted")
            _spawn(driver.on_mic(state))
        elif proctor_own:
            logger.info("candidate mic event ignored (proctoring lock)")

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
        nonlocal away, rejoin_timer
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
        nonlocal away, rejoin_timer
        if not closed.is_set():
            mirror.republish()  # a reloaded page or a late HR observer gets the state again
        if not _is_candidate(participant) or closed.is_set() or not away or expiring:
            return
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
    try:
        await ctx.connect(auto_subscribe=_AUTO_SUBSCRIBE)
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
    finally:
        if rejoin_timer is not None:
            rejoin_timer.cancel()
        if closed_wait is not None:
            closed_wait.cancel()

    # R13a: leave the room, tell the server, then end the job.
    await _leave_orchestrator_room(ctx, driver)
    if background:  # let an in-flight drop/rejoin finish before cancelling what is left
        await asyncio.wait(set(background), timeout=_ORCH_BACKGROUND_WAIT_S)
    for task in list(background):
        task.cancel()
    return True


def _build_turn_handling(config: SessionConfig) -> TurnHandlingOptions:
    """Build turn-taking knobs from per-session config.

    The LiveKit multilingual turn detector currently reports Vietnamese as
    unsupported at runtime. For Vietnamese sessions, use VAD endpointing and a
    slightly longer silence window so the agent does not answer a partial STT
    transcript. Also disable preemptive generation; with Vietnamese STT errors,
    preemptive LLM turns caused the agent to start repeating the previous
    question and then get interrupted as the real answer arrived.
    """
    lang = str(config.language or "en").lower()
    silence_sec = max(0.3, config.silence_threshold_ms / 1000.0)
    opts: TurnHandlingOptions = TurnHandlingOptions(
        endpointing={"min_delay": silence_sec, "max_delay": max(3.0, silence_sec + 1.5)},
        interruption={
            "enabled": bool(config.barge_in),
            "mode": "vad",
            "min_duration": 0.8,
            "resume_false_interruption": False,
        },
        preemptive_generation={"enabled": False},
    )

    if config.endpointing_mode == "vad" or lang.startswith("vi"):
        opts["turn_detection"] = "vad"
        return opts

    try:
        opts["turn_detection"] = MultilingualModel()
    except Exception as exc:
        logger.warning(
            "turn-detector model unavailable (%s); using VAD endpointing", exc
        )
        opts["turn_detection"] = "vad"
    return opts


def _build_clock(config: SessionConfig) -> PacingClock:
    return PacingClock(
        duration_minutes=config.duration_minutes,
        grace_minutes=config.grace_minutes,
        dead_air_prompt_sec=config.dead_air_prompt_sec,
        max_silence_end_min=config.max_silence_end_min,
        wrap_soon_minutes=config.wrap_soon_minutes,
        now=time.monotonic,
    )


# Minimum seconds between two interim ui:transcript publishes (P11): the STT
# stream re-reports the growing hypothesis many times per second; the UI only
# needs a live-caption feel, not every token.
_UI_INTERIM_MIN_INTERVAL = 0.5


async def _ui_room_publish(room: Any, payload: str) -> None:
    """Best-effort room data publish for UI hints (never fails the loop)."""
    try:
        await room.local_participant.publish_data(payload, reliable=True)
    except Exception as exc:  # noqa: BLE001 - UI hint only
        logger.info("ui publish skipped: %s", str(exc)[:120])


async def _ui_publish_to(room: Any, payload: str, identities: list[str]) -> None:
    """Best-effort publish to the named participants only (never the candidate:
    HR-only data such as the text of the HR observer's queued questions)."""
    try:
        await room.local_participant.publish_data(
            payload, reliable=True, destination_identities=identities
        )
    except Exception as exc:  # noqa: BLE001 - UI hint only
        logger.info("targeted ui publish skipped: %s", str(exc)[:120])


MAX_HR_LIVE_QUESTIONS = 5  # per session, same cap as the Orchestrator's


def _hr_identity(interview_id: str) -> str:
    """The HR observer's room identity (the backend's observer token)."""
    return f"hr-{interview_id}"


class _RoomMirror:
    """Mirrors the Orchestrator's view into the room (vi sessions).

    ``progress`` (parts, question number — never question text) goes to the
    whole room as ``ui:progress``; ``hr_questions`` (with text) goes to the HR
    observer only as ``ui:hr_questions``. Only changes are published, and
    ``republish`` repeats both for a participant who just (re)joined.
    """

    def __init__(self, room: Any, hr_identity: str) -> None:
        self._room = room
        self._hr_identity = hr_identity
        self._progress: dict | None = None
        self._hr: list | None = None
        self._bg: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:  # noqa: ANN001 (coroutine)
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _send_progress(self) -> None:
        payload = json.dumps({"type": "ui:progress", **(self._progress or {})})
        self._spawn(_ui_room_publish(self._room, payload))

    def _send_hr(self) -> None:
        payload = json.dumps({"type": "ui:hr_questions", "items": self._hr or []})
        self._spawn(_ui_publish_to(self._room, payload, [self._hr_identity]))

    def on_view(self, view: dict) -> None:
        progress = view.get("progress")
        if isinstance(progress, dict) and progress != self._progress:
            self._progress = progress
            self._send_progress()
        hr = view.get("hr_questions")
        if isinstance(hr, list) and hr != self._hr:
            self._hr = hr
            self._send_hr()

    def republish(self) -> None:
        if self._progress is not None:
            self._send_progress()
        if self._hr:
            self._send_hr()


# ---------------------------------------------------------------------------
# Sender trust (P12): every data-message handler must verify WHO published a
# packet before acting on it. LiveKit data packets carry ``participant=None``
# when sent by a server SDK (the backend's send_room_data relays) and a
# RemoteParticipant when published by a room participant — that distinction
# is the whole basis of the checks below. The stock clients honor messages
# from any sender, so the worker is the only place a spoof can be stopped.
# ---------------------------------------------------------------------------


def _packet_sender_identity(packet: Any) -> str | None:
    """The publishing participant's identity; None for a server SDK send."""
    participant = getattr(packet, "participant", None)
    return getattr(participant, "identity", None)


def _sender_is_server(packet: Any) -> bool:
    """True only when the backend relayed the packet (server SDK send)."""
    return _packet_sender_identity(packet) is None


def _sender_trusted(packet: Any, prefixes: tuple[str, ...]) -> bool:
    """True when the sender is the backend relay or matches a trusted prefix."""
    identity = _packet_sender_identity(packet)
    return identity is None or identity.startswith(prefixes)


async def _publish_mic_control(
    room: Any,
    interview_id: str,
    action: str,
    lock_id: str,
    reason: str,
) -> None:
    """Target the candidate's browser with one mic control (best-effort).

    ``action`` is ``mute`` or ``restore``; ``reason`` names who asked
    (``proctoring_warning`` / ``hr_control``). Shared by the proctoring
    reminders and the HR observer controls (P12).
    """
    payload = json.dumps(
        {
            "type": "control:mic",
            "action": action,
            "reason": reason,
            "lock_id": lock_id,
        }
    )
    await room.local_participant.publish_data(
        payload,
        reliable=True,
        destination_identities=[f"candidate-{interview_id}"],
    )


class HRVoiceSidecar(NamedTuple):
    """HR observer voice (P14 tier 2): the sidecar STT + the observer identity.

    ``stt`` is a StreamAdapter over the same STT endpoint the session uses
    (client-side VAD segments speech; each END_OF_SPEECH becomes one HTTP
    recognize call — finals only). ``identity`` is the server-chosen observer
    identity whose MICROPHONE publications it transcribes.
    """

    stt: Any
    identity: str


def _wire_transcript(
    session: AgentSession,
    backend: BackendClient,
    interview_id: str,
    transcript: TranscriptLog,
    clock: PacingClock | None,
    driver: "QuestionEngineDriver | None" = None,
    room: Any = None,
    hr_voice: "HRVoiceSidecar | None" = None,
    closed: asyncio.Event | None = None,
    *,
    record_candidate: bool = True,
) -> Callable[..., None]:
    """Record each finalized turn, flush it to the backend, and hint the UI.

    Returns ``record(role, text, tags=None)`` for turns the session does not
    report itself: the Orchestrator path (no LLM in the session) records
    candidate turns by hand with ``record_candidate=False`` and ``clock=None``
    (the Orchestrator owns timing). It shares the flush lock with the
    session events [Rv9].

    Every finalized turn is persisted via the backend flush (unchanged) and
    published to the room as ``ui:transcript`` (``final: true``, tagged with
    phase/question ids when the engine is active). Interim STT hypotheses are
    published throttled (≥``_UI_INTERIM_MIN_INTERVAL``) as ``ui:transcript``
    with ``final: false`` from ``user_input_transcribed``.

    With a question-engine driver attached, turns are also tagged additively
    (phase_id / question_id / kind) and candidate turns feed the engine.

    With an HR voice sidecar attached (P14, real dispatch + the flag), the
    observer's mic is transcribed in parallel and lands as role ``"hr"``
    turns — display + record only: they never feed the engine or the pacing
    clock (the candidate-pinned session input keeps them out of the pipeline;
    this side writes the transcript directly). ``closed`` (set on session
    teardown) stops the sidecar from landing turns after the session ended.
    """
    flush_lock = asyncio.Lock()
    # Strong refs for fire-and-forget tasks (same reason as the driver's
    # _bg set: create_task results must not be GC'd mid-flight).
    bg: set[asyncio.Task] = set()
    last_interim_at = 0.0

    def _publish_ui(payload: dict) -> None:
        if room is None:
            return
        task = asyncio.create_task(_ui_room_publish(room, json.dumps(payload)))
        bg.add(task)
        task.add_done_callback(bg.discard)

    def record(role: str, content: str, tags: "_TurnTags | None" = None) -> None:
        """Append one final turn, publish it as ``ui:transcript``, flush it."""
        ts = time.time()
        transcript.append(
            role,
            content,
            ts=ts,
            phase_id=tags.phase_id if tags else None,
            question_id=tags.question_id if tags else None,
            kind=tags.kind if tags else None,
            by=tags.by if tags else None,
        )
        payload = {
            "type": "ui:transcript",
            "role": role,
            "text": content,
            "ts": ts,
            "final": True,
        }
        if tags is not None and tags.phase_id is not None:
            payload["phase_id"] = tags.phase_id
        if tags is not None and tags.question_id is not None:
            payload["question_id"] = tags.question_id
        if tags is not None and tags.by is not None:
            payload["by"] = tags.by
        _publish_ui(payload)
        task = asyncio.create_task(
            _flush(backend, interview_id, transcript, flush_lock)
        )
        bg.add(task)
        task.add_done_callback(bg.discard)

    @session.on("conversation_item_added")
    def _on_item(ev) -> None:  # noqa: ANN001 (livekit event type)
        # The event also fires for non-message items (e.g. AgentHandoff), which
        # have no role/text — skip anything that isn't a chat message turn.
        item_role = getattr(ev.item, "role", None)
        if item_role not in ("user", "assistant"):
            return
        role = "candidate" if item_role == "user" else "agent"
        content = getattr(ev.item, "text_content", None) or ""
        if role == "candidate" and not record_candidate:
            # The Orchestrator path records candidate turns itself (record()).
            return
        tags: _TurnTags | None = None
        if driver is not None:
            if role == "candidate":
                tags = driver.note_candidate_turn(content)
            else:
                tags = driver.note_agent_turn(content)
        if role == "candidate" and clock is not None:
            clock.note_activity()
        record(role, content, tags)

    @session.on("user_input_transcribed")
    def _on_interim(ev) -> None:  # noqa: ANN001 (livekit event type)
        # Finals arrive via conversation_item_added (tagged, persisted); this
        # path only streams the growing candidate hypothesis to the UI.
        if getattr(ev, "is_final", False):
            return
        text = (getattr(ev, "transcript", "") or "").strip()
        if not text:
            return
        nonlocal last_interim_at
        now = time.monotonic()
        if now - last_interim_at < _UI_INTERIM_MIN_INTERVAL:
            return
        last_interim_at = now
        _publish_ui(
            {
                "type": "ui:transcript",
                "role": "candidate",
                "text": text,
                "ts": time.time(),
                "final": False,
            }
        )

    if hr_voice is None or room is None:
        return record

    # ── HR voice sidecar (P14 tier 2) ────────────────────────────────────
    # One STT stream per HR mic publication. Finals land as role "hr" turns
    # through the same append → ui:transcript → flush path as pipeline turns,
    # but with NO clock.note_activity / driver note: pacing, silence timers
    # and engine inputs stay candidate-only by construction.
    hr_wired: set[str] = set()

    def _session_over() -> bool:
        return closed is not None and closed.is_set()

    async def _hr_land(text: str) -> None:
        if _session_over():
            return
        ts = time.time()
        transcript.append("hr", text, ts=ts)
        _publish_ui(
            {
                "type": "ui:transcript",
                "role": "hr",
                "text": text,
                "ts": ts,
                "final": True,
            }
        )
        task = asyncio.create_task(
            _flush(backend, interview_id, transcript, flush_lock)
        )
        bg.add(task)
        task.add_done_callback(bg.discard)

    async def _hr_consume(stream: Any) -> None:
        # Fire-and-forget: an STT outage must not die silently inside this
        # task — log it and stop consuming THIS publication's stream (a new
        # mic publication re-arms a fresh stream).
        try:
            async for ev in stream:
                if ev.type != SpeechEventType.FINAL_TRANSCRIPT:
                    continue
                alts = getattr(ev, "alternatives", None) or []
                text = (
                    str(getattr(alts[0], "text", "") or "").strip()
                    if alts
                    else ""
                )
                if text:
                    await _hr_land(text)
        except Exception:  # noqa: BLE001 - sidecar must never kill the job
            logger.warning(
                "hr sidecar stream failed; dropping it until the observer "
                "re-publishes their mic",
                exc_info=True,
            )

    async def _hr_pump(stream: Any, track: Any) -> None:
        # Mirrors the session input's own stream settings (24k mono, 50ms
        # frames) — the rate the STT path is proven against in production.
        try:
            # Inside the try: a track disposed between the subscribe event
            # and this task's first run must not strand the paired consumer
            # on a stream whose end_input never fires.
            audio = rtc.AudioStream.from_track(
                track=track,
                sample_rate=24000,
                num_channels=1,
                frame_size_ms=50,
            )
            async for ev in audio:
                stream.push_frame(ev.frame)
        except Exception:  # noqa: BLE001 - sidecar must never kill the job
            logger.warning(
                "hr sidecar audio pump failed; dropping it until the "
                "observer re-publishes their mic",
                exc_info=True,
            )
        finally:
            # Track gone (unpublish / unsubscribe / disconnect): commit the
            # buffered tail so the final utterance is not lost. The adapter
            # may already be closed (upstream failure) — that must not mask
            # the original error or kill this task.
            with suppress(Exception):
                stream.end_input()

    @room.on("track_subscribed")
    def _on_hr_track(track: Any, publication: Any, participant: Any) -> None:
        if _session_over():
            return
        if participant.identity != hr_voice.identity:
            return
        if getattr(publication, "source", None) != rtc.TrackSource.SOURCE_MICROPHONE:
            return
        if track.sid in hr_wired:
            return
        hr_wired.add(track.sid)
        stream = hr_voice.stt.stream()
        for task in (
            asyncio.create_task(_hr_pump(stream, track)),
            asyncio.create_task(_hr_consume(stream)),
        ):
            bg.add(task)
            task.add_done_callback(bg.discard)

    @room.on("track_unsubscribed")
    def _on_hr_track_gone(
        track: Any, publication: Any, participant: Any
    ) -> None:
        # A dropped subscription re-fires track_subscribed with the SAME sid
        # once it re-establishes — forget the sid so the re-subscribe wires
        # a fresh stream instead of being silently dropped forever (the
        # permanent-dedupe trap; RoomIO re-creates its stream the same way).
        if participant.identity != hr_voice.identity:
            return
        if getattr(publication, "source", None) != rtc.TrackSource.SOURCE_MICROPHONE:
            return
        hr_wired.discard(track.sid)

    # The observer may have joined (and published) before the worker
    # connected — scan existing publications, like RoomIO's own init scan.
    for participant in room.remote_participants.values():
        if participant.identity != hr_voice.identity:
            continue
        for publication in participant.track_publications.values():
            if (
                publication.subscribed
                and publication.track is not None
                and getattr(publication, "source", None)
                == rtc.TrackSource.SOURCE_MICROPHONE
            ):
                _on_hr_track(publication.track, publication, participant)

    return record


# Pre-written reminder lines live in data/sample-reminder.json so they can be
# edited/localized without touching code. Each is spoken VERBATIM via
# session.say() (TTS only, no LLM round-trip) so the warning lands the instant
# the agent barges in — generating the line through the LLM left a long,
# unnatural silence after the interrupt.
_REMINDER_DATA_PATH = (
    Path(__file__).resolve().parent / "data" / "sample-reminder.json"
)
with _REMINDER_DATA_PATH.open(encoding="utf-8") as _fh:
    _REMINDER_DATA = json.load(_fh)

_INTRO_DATA_PATH = (
    Path(__file__).resolve().parent / "data" / "sample-intro.json"
)
with _INTRO_DATA_PATH.open(encoding="utf-8") as _fh:
    _INTRO_DATA = json.load(_fh)

# Spoken engine lines (P10b): re-prompt and skip lines per language, edited
# like the intro/reminder data without touching code. The question text itself
# comes from the plan; these only cover the engine's own interjections. The
# engine's built-in constants act as fallback when a language is missing.
_REPROMPT_DATA_PATH = (
    Path(__file__).resolve().parent / "data" / "sample-reprompt.json"
)
with _REPROMPT_DATA_PATH.open(encoding="utf-8") as _fh:
    _REPROMPT_DATA = json.load(_fh)

# Minimum seconds between two spoken proctoring reminders, so the agent does
# not talk over itself. Short enough that while a violation PERSISTS (the browser
# re-reports it every ~15-20s) the agent keeps nudging until it stops.
_PROCTOR_REMINDER_COOLDOWN = float(settings.proctoring_cooldown_seconds)
# After this many high-severity warnings for the same behaviour, the agent gives
# a final notice and leaves the meeting (ends the interview).
_PROCTOR_END_AFTER = int(settings.proctoring_max_violations)
# Whether to allow candidate to interrupt the proctoring reminder.
_PROCTOR_ALLOW_INTERRUPTIONS = settings.proctoring_allow_interruptions
_PROCTOR_MIC_ACK_TIMEOUT = 0.4
# G2: how long a reminder's commit may wait for the STT FINAL when the candidate is still speaking
# with no FINAL yet. The budget starts at the commit, but the FINAL needs the VAD end (~0.6 s after
# the mic mute) plus the STT latency (0.7-1.4 s seen), so LiveKit's default 2.0 s left ~0.6 s of
# margin and lost the turn (session 6fddb98a: the FINAL came more than 1.4 s after the VAD end). LiveKit
# returns as soon as the FINAL arrives, so the normal case is not slower. With a FINAL in hand: 0 s.
_PROCTOR_COMMIT_SPEAKING_S = 4.0
# G2: after the reminder, how long the clean-up waits for that commit before clearing (a bound only:
# the commit itself ends within _PROCTOR_COMMIT_SPEAKING_S). Never below it, so the clear that
# follows the reminder cannot race the commit and cancel an STT recognition still in flight.
_PROCTOR_COMMIT_WAIT_S = _PROCTOR_COMMIT_SPEAKING_S + 0.5
# G2-C: a reminder that comes due while the candidate has a turn in progress waits for that turn to be
# delivered the normal way (LiveKit's end of turn -> on_user_turn_completed) instead of cutting it. It
# polls every _PROCTOR_DEFER_POLL_S and gives up after _PROCTOR_DEFER_MAX_S (user agreed "about 6 s");
# past it the G2 commit + rescue above runs as the rare fallback.
_PROCTOR_DEFER_MAX_S = 6.0
_PROCTOR_DEFER_POLL_S = 0.1


class _TurnTags(NamedTuple):
    """Additive transcript tags for one engine-driven turn."""

    phase_id: str | None
    question_id: str | None
    kind: str  # ask | reprompt | skip | answer | followup
    # Who issued a skip (P12): "engine" (silence auto-skip) or "hr" (the
    # observer pressed Skip). None for every other kind of turn.
    by: str | None = None


def _engine_line(bucket: dict, lang: str, fallback: dict) -> str:
    """Pick a spoken engine line: file bucket first, engine constants behind."""
    lines = bucket.get(lang) or [fallback[lang]]
    return random.choice(lines)


class QuestionEngineDriver:
    """Drives the question engine against the live session (design doc F4).

    Speaks each planned question verbatim via ``session.say`` (single-flight,
    playout-serialized like the proctoring reminders so speech calls never
    stack), tags engine turns in the transcript, broadcasts ``ui:phase_changed``
    to the room, and freezes the engine during proctoring reminders and the
    coding phase. The LLM only reacts inside a question: the next question is
    asked only after that reaction has finished playing (assistant items fire
    post-playout, so the speech pipeline is idle when the next ask starts).
    """

    def __init__(
        self,
        session: AgentSession,
        engine: QuestionEngine,
        closed: asyncio.Event,
        reminding: asyncio.Event,
        language: str = "en",
        *,
        reaction_timeout: float = 10.0,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session = session
        self._engine = engine
        self._closed = closed
        self._reminding = reminding
        self._lang = (
            "vi" if str(language or "").lower().startswith("vi") else "en"
        )
        self._reaction_timeout = reaction_timeout
        self._now = now
        self._room: Any = None  # set by wire_room()
        self._mode = "interview"  # tracks ui:switch_mode broadcasts
        self._proctor_pauses = 0
        # hr:say pauses (P12 review): a spoken HR line freezes the pacing
        # loop (silence clock + stale-recovery) so no engine action fires
        # underneath it — but unlike proctoring it must NOT block turn
        # intake, or the spoken line itself could never land as a turn.
        self._say_pauses = 0
        self._pending: EngineAction | None = None
        self._pending_since = 0.0
        # Who parked the pending action (P12): None (an answer advanced the
        # engine) or "hr" (the observer's skip waits for the safe boundary).
        self._pending_by: str | None = None
        # Single-flight guard (proctoring idiom): never run two engine
        # speeches at once, and keep a strong ref so the task isn't GC'd.
        self._task: asyncio.Task | None = None
        # Strong refs for short fire-and-forget broadcast tasks (same reason).
        self._bg: set[asyncio.Task] = set()
        # Spoken engine line → its transcript tags. Keyed by exact content so
        # tagging survives any emission/ordering timing in the speech pipeline.
        self._line_tags: dict[str, _TurnTags] = {}
        self._last_context: CurrentQuestion | None = None
        # HR observer's live questions: {id, text, phase, status[, reason]},
        # status queued -> asked / skipped, or rejected. Sent to HR only.
        self._hr_identity: str | None = None
        self._hr_items: list[dict] = []

    # ------------------------------------------------------------------ wiring

    def wire_room(self, room: Any, hr_identity: str | None = None) -> None:
        """Attach the room: broadcast channel + ui:switch_mode tracking.

        The backend's switch-mode route broadcasts to ALL participants, so the
        worker sees mode changes on the room's data channel and can freeze the
        engine while the candidate is in the coding assignment. Only the
        backend's own relay is honored (P12): a participant publishing
        ui:switch_mode would freeze/resume the engine without any real mode
        change — dropped as a spoof.
        """
        self._room = room
        self._hr_identity = hr_identity

        @room.on("participant_connected")
        def _on_joined(participant) -> None:  # noqa: ANN001 (livekit Participant)
            # A late / reloaded HR observer gets its question queue again.
            if str(getattr(participant, "identity", "")).startswith("hr-"):
                self._publish_hr()

        @room.on("data_received")
        def _on_mode(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
            if not _sender_is_server(packet):
                return
            try:
                msg = json.loads(bytes(packet.data).decode())
            except Exception:  # noqa: BLE001 - ignore non-JSON packets
                return
            if msg.get("type") != "ui:switch_mode":
                return
            mode = "code" if msg.get("mode") == "code" else "interview"
            if mode == self._mode:
                return
            self._mode = mode
            self._apply_pause()
            logger.info("question engine mode: %s", mode)

    def start(self) -> None:
        """Ask the first planned question (called after the intro line)."""
        self._perform(self._engine.begin())

    # ------------------------------------------------------------ turn intake

    def note_candidate_turn(self, content: str) -> _TurnTags | None:
        """A finalized candidate turn: feed the engine, return its tags.

        Returns answer-tags when a real answer advanced the engine, None for
        babble / paused / continuation turns (they stay untagged). The next
        question is NOT spoken here — it waits for the LLM's reaction to land
        (see :meth:`note_agent_turn`).
        """
        if self._proctor_pauses or self._pending is not None:
            return None
        if not self.owns_wait():
            return None
        ctx = self._engine.current()
        action = self._engine.note_answer(content)
        if ctx is None or action.kind is EngineActionKind.NONE:
            return None
        self._last_context = ctx
        self._broadcast("answered", ctx)
        self._pending = action
        self._pending_by = None  # an answer parked it, not an HR skip
        self._pending_since = self._now()
        return _TurnTags(ctx.phase_id, ctx.question.id, "answer")

    def note_agent_turn(self, content: str) -> _TurnTags | None:
        """A finalized agent turn: tag engine lines; land pending asks.

        Engine-spoken lines match by exact content (timing-immune). Any other
        agent line while the engine runs is an LLM reaction/follow-up inside
        the current question — and the signal that a pending next-question ask
        (or wrap-up) may now be spoken.
        """
        if self._proctor_pauses or self._reminding.is_set():
            return None  # a proctoring reminder is playing, not a reaction
        tags = self._line_tags.get(content)
        if tags is not None:
            return tags
        if self._pending is not None:
            self._fire_pending()
        if not self.owns_wait():
            return None
        ctx = self._last_context
        if ctx is None:
            return None
        return _TurnTags(ctx.phase_id, ctx.question.id, "followup")

    # ------------------------------------------------------------- pacing loop

    def tick(self) -> None:
        """1s-loop probe: stale-recover a pending ask, then check silence."""
        if self._proctor_pauses or self._say_pauses:
            return
        if (
            self._pending is not None
            and self._now() - self._pending_since >= self._reaction_timeout
        ):
            # The LLM reaction never landed (generation failed / no reply) —
            # ask anyway so the engine never stalls on a lost reaction.
            self._fire_pending()
        if self._mode != "interview":
            return
        action = self._engine.check()
        if action.kind is not EngineActionKind.NONE:
            # Silence-driven skip/reprompt: attributed to the engine (P12).
            self._perform(action, by="engine")

    def owns_wait(self) -> bool:
        """True while the engine owns the current candidate wait.

        Used by the pacing loop to suppress the session-level DEAD_AIR nudge —
        the engine's own per-question cadence (re-prompt → skip) handles that
        silence. ABANDON / WRAP_SOON / FORCE_END stay untouched.
        """
        return self._mode == "interview" and not self._engine.is_exhausted()

    # ------------------------------------------------------ pause arbitration

    def pause(self) -> None:
        """Freeze the engine while a proctoring reminder / mic lock plays."""
        self._proctor_pauses += 1
        self._apply_pause()

    def resume(self) -> None:
        if self._proctor_pauses > 0:
            self._proctor_pauses -= 1
        self._apply_pause()

    def _apply_pause(self) -> None:
        """One arbitration point — the engine has a single pause flag, so the
        driver owns the bookkeeping for the pause sources (proctoring,
        hr:say, and code mode) and only touches the engine when the
        aggregate state flips."""
        if (
            self._proctor_pauses
            or self._say_pauses
            or self._mode != "interview"
        ):
            self._engine.pause()
        else:
            self._engine.resume()

    def say_pause(self) -> None:
        """Freeze the pacing loop while an HR speak-as line plays (P12).

        A lighter pause than proctoring: turn intake stays open (the spoken
        line itself must land as a follow-up turn, and a candidate answer
        may still advance the engine — the next ask parks as usual), but the
        silence clock and stale-recovery stop so no reprompt/skip fires
        underneath the HR line.
        """
        self._say_pauses += 1
        self._apply_pause()

    def say_resume(self) -> None:
        if self._say_pauses > 0:
            self._say_pauses -= 1
        self._apply_pause()

    def hr_say_busy(self) -> bool:
        """True while an engine line is playing or an action is parked.

        An hr:say issued now would stack a second live speech handle on the
        in-flight exchange (an ask mid-playout, or the answer→reaction window
        whose reaction is imminent) — the caller drops it instead.
        """
        return self._pending is not None or (
            self._task is not None and not self._task.done()
        )

    # ----------------------------------------------------------------- speech

    def hr_skip(self) -> None:
        """HR observer pressed Skip: advance at the next safe boundary (P12).

        Same engine path as the silence auto-skip (``force_skip``), but
        attributed to ``hr``. The skip waits for the current exchange to
        finish — while engine speech is still playing OR the next question's
        ask is parked (the answer→reaction window) it parks as the pending
        action and fires when the reaction lands (or the stale-recovery
        timeout) — it never cuts a playing reply mid-sentence and never
        stacks on a pending ask. A second press while one is parked is
        dropped: one skip must not silently swallow two questions.
        """
        if self._proctor_pauses or self._mode != "interview":
            logger.info("hr skip ignored: engine paused (code mode / proctoring)")
            return
        if self._pending is not None and self._pending_by == "hr":
            logger.info("hr skip ignored: a skip is already pending")
            return
        # Attribute the skip to the question force_skip actually skips. In
        # the answer→reaction window _last_context still names the
        # just-answered question, while the engine's cursor (the parked
        # ask's question) is the one being skipped — tag the skip line and
        # its broadcast with that one.
        skip_ctx = self._engine.current()
        action = self._engine.force_skip()
        if action.kind is EngineActionKind.NONE:
            return
        if skip_ctx is not None:
            self._last_context = skip_ctx
        if self._pending is not None or (
            self._task is not None and not self._task.done()
        ):
            # Engine speech is still playing, or the next question's ask is
            # parked in the answer→reaction window — its question is exactly
            # the one force_skip just skipped, so the parked ask is replaced
            # (never re-asked) and the skip lands at the next safe boundary.
            self._pending = action
            self._pending_by = "hr"
            self._pending_since = self._now()
            return
        self._perform(action, by="hr")

    def queue_hr_question(self, qid: str, phase_id: str, text: str) -> None:
        """The HR observer queues a question at the END of a paced phase.

        The engine refuses a phase that is over (or not paced); the outcome
        goes back to the observer only, as ``ui:hr_questions``. The question
        is asked verbatim when the engine reaches it, like a planned one.
        """
        qid = str(qid or "").strip()[:64]
        text = " ".join(str(text or "").split())[:500]
        if not qid or any(item["id"] == qid for item in self._hr_items):
            return  # empty or a repeated relay of the same question
        reason: str | None
        if not text:
            reason = "the question is empty"
        elif sum(1 for i in self._hr_items if i["status"] != "rejected") >= MAX_HR_LIVE_QUESTIONS:
            reason = f"at most {MAX_HR_LIVE_QUESTIONS} HR questions per session"
        else:
            reason = self._engine.add_question(
                phase_id, PlanQuestion(id=qid, text=text, competency="HR")
            )
        item = {"id": qid, "text": text, "phase": phase_id,
                "status": "rejected" if reason else "queued"}
        if reason:
            item["reason"] = reason
        self._hr_items.append(item)
        logger.info("hr question %s: %s", qid, reason or "queued")
        self._publish_hr()

    def _note_hr(self, event: str, ctx: CurrentQuestion | None) -> None:
        """Track an HR question through the engine's ask / skip events."""
        if ctx is None or event not in ("ask", "skipped"):
            return
        for item in self._hr_items:
            if item["id"] == ctx.question.id and item["status"] == "queued":
                item["status"] = "asked" if event == "ask" else "skipped"
                self._publish_hr()
                return

    def _publish_hr(self) -> None:
        if self._room is None or self._hr_identity is None or not self._hr_items:
            return
        payload = json.dumps({"type": "ui:hr_questions", "items": self._hr_items})
        task = asyncio.create_task(
            _ui_publish_to(self._room, payload, [self._hr_identity])
        )
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _perform(self, action: EngineAction, *, by: str | None = None) -> None:
        """Speak one engine action. Single-flight; strong ref (GC safety)."""
        if action.kind is EngineActionKind.NONE:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._speak(action, by=by))

    async def _speak(self, action: EngineAction, *, by: str | None = None) -> None:
        try:
            if self._closed.is_set():
                return
            if action.kind is EngineActionKind.ASK:
                await self._ask_question(action.current)
            elif action.kind is EngineActionKind.REPROMPT:
                await self._say_line(
                    _engine_line(
                        _REPROMPT_DATA["reprompt"], self._lang, REPROMPT_LINES
                    ),
                    "reprompt",
                    action.current,
                    event="reprompted",
                )
                self._engine.playout_done()
            elif action.kind is EngineActionKind.ADVANCE:
                # A skipped question: acknowledge the skip, then ask the next.
                await self._say_line(
                    _engine_line(_REPROMPT_DATA["skip"], self._lang, SKIP_LINES),
                    "skip",
                    self._last_context,
                    event="skipped",
                    by=by,
                )
                await self._ask_question(action.current)
            elif action.kind is EngineActionKind.EXHAUSTED:
                if action.speak:
                    await self._say_line(
                        _engine_line(
                            _REPROMPT_DATA["skip"], self._lang, SKIP_LINES
                        ),
                        "skip",
                        self._last_context,
                        event="skipped",
                        by=by,
                    )
                self._broadcast("exhausted", self._last_context)
                await self._wrap_up(action.instruction)
        except Exception as exc:  # noqa: BLE001 - the interview must survive
            logger.warning(
                "engine action failed (%s): %s", action.kind, str(exc)[:120]
            )

    async def _ask_question(self, ctx: CurrentQuestion | None) -> None:
        if ctx is None:
            return
        line = ctx.question.text
        handle = self._session.say(line, allow_interruptions=True)
        self._line_tags[line] = _TurnTags(ctx.phase_id, ctx.question.id, "ask")
        self._last_context = ctx
        self._broadcast("ask", ctx)
        await handle.wait_for_playout()
        # The silence clock starts at playout end, not at say() time.
        self._engine.playout_done()

    async def _say_line(
        self,
        line: str,
        kind: str,
        ctx: CurrentQuestion | None,
        *,
        event: str,
        by: str | None = None,
    ) -> None:
        handle = self._session.say(line, allow_interruptions=True)
        self._line_tags[line] = _TurnTags(
            ctx.phase_id if ctx else None,
            ctx.question.id if ctx else None,
            kind,
            by=by,
        )
        self._broadcast(event, ctx, by=by)
        await handle.wait_for_playout()

    async def _wrap_up(self, instruction: str | None) -> None:
        """Hand the close-out to the LLM with the engine's wrap-up instruction."""
        try:
            await self._session.generate_reply(
                instructions=instruction or WRAP_UP_INSTRUCTIONS["en"],
                tool_choice="none",
            )
        except RuntimeError:
            logger.info("session no longer running; engine wrap-up skipped")

    def _fire_pending(self) -> None:
        """Speak the parked action once the speech pipeline is free.

        If a late reaction is still playing (stale-recovery raced it), the
        action stays parked instead of being consumed by the single-flight
        guard's silent drop — the next boundary retries.
        """
        action = self._pending
        by = self._pending_by
        if action is None:
            return
        if self._task is not None and not self._task.done():
            return
        self._pending = None
        self._pending_by = None
        self._perform(action, by=by)

    # -------------------------------------------------------------- broadcast

    def _broadcast(
        self,
        event: str,
        ctx: CurrentQuestion | None,
        *,
        by: str | None = None,
    ) -> None:
        """Hint the UI about a question transition (consumed from P11 on).

        ``by`` (P12) is set only on skipped events — "engine" for the silence
        auto-skip, "hr" when the observer pressed Skip.
        """
        if self._room is None:
            return
        payload = {
            "type": "ui:phase_changed",
            "event": event,
            "phase_id": ctx.phase_id if ctx else None,
            "phase_kind": ctx.phase_kind if ctx else None,
            "phase_title": ctx.phase_title if ctx else None,
            "question_id": ctx.question.id if ctx else None,
            "question_index": ctx.index if ctx else None,
            "question_total": ctx.total if ctx else None,
        }
        if by is not None:
            payload["by"] = by
        task = asyncio.create_task(self._publish(json.dumps(payload)))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        self._note_hr(event, ctx)

    async def _publish(self, payload: str) -> None:
        await _ui_room_publish(self._room, payload)


def _build_driver(
    session: AgentSession,
    plan: Any,
    config: SessionConfig,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    now: Callable[[], float] = time.monotonic,
) -> "QuestionEngineDriver | None":
    """Build the question-engine driver, or None when disabled / v1 plan.

    Flag off, or a plan without paced questions (v1 carries no ``phases``) →
    None → the session runs the legacy LLM-led flow byte-identically.
    """
    if not config.question_engine_enabled:
        return None
    engine = QuestionEngine(
        getattr(plan, "phases", None),
        per_question_silence_sec=config.per_question_silence_sec,
        question_reprompt_max=config.question_reprompt_max,
        question_babble_min_words=config.question_babble_min_words,
        language=config.language,
        now=now,
    )
    if engine.question_count() == 0:
        return None
    return QuestionEngineDriver(
        session, engine, closed, reminding, config.language, now=now
    )


def _proctor_line(kind: str, count: int, language: str) -> tuple[str | None, bool]:
    """Pick the verbatim reminder line for ``kind`` at occurrence ``count``.

    Returns ``(line, ending)`` where ``ending`` is True once the count reaches
    ``_PROCTOR_END_AFTER`` (final notice before leaving). ``line`` is None for an
    unknown kind, which the caller ignores.
    """
    lang = "vi" if str(language or "").lower().startswith("vi") else "en"
    interjections = _REMINDER_DATA.get("interjections", {}).get(lang)

    if count >= _PROCTOR_END_AFTER:
        line = _REMINDER_DATA["final_notice"][lang].get(kind)
        if line and interjections:
            line = f"{random.choice(interjections)} {line}"
        return line, True

    levels = _REMINDER_DATA["reminders"][lang].get(kind)
    if not levels:
        return None, False
    line = levels[min(count, len(levels)) - 1]
    # Lead with a varied attention-grabbing interjection so the barge-in sounds
    # natural and human, not like a canned alarm firing the same words each time.
    if interjections:
        line = f"{random.choice(interjections)} {line}"
    return line, False


def _wire_end_control(
    ctx: JobContext,
    closed: asyncio.Event,
    on_end: Callable[[], None] | None = None,
) -> None:
    """Leave the meeting when the backend broadcasts ``control:end``.

    The agent ends the interview by calling the ``end_interview`` MCP tool, which
    hits the backend ``/end`` endpoint; the backend then broadcasts ``control:end``
    to the room. Setting ``closed`` stops the pacing loop, the entrypoint returns,
    and the worker disconnects — i.e. the agent leaves the meeting.

    Only the backend's server-SDK relay is honored (P12): a room participant
    publishing a ``control:end`` (a candidate token can publish data) would
    otherwise unilaterally kill the session — dropped as a spoof.
    """

    @ctx.room.on("data_received")
    def _on_control(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if msg.get("type") == "control:end":
            if not _sender_is_server(packet):
                logger.info(
                    "control:end from %s dropped (untrusted sender)",
                    _packet_sender_identity(packet) or "?",
                )
                return
            logger.info("control:end received — leaving the meeting")
            if on_end is not None:  # R14: VoxHire ended it; the Orchestrator path stops sending
                on_end()
            closed.set()


def _wire_hr_control(
    session: AgentSession,
    ctx: JobContext,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    driver: "QuestionEngineDriver | None",
    interview_id: str,
) -> None:
    """Apply HR observer controls relayed by the backend (P12 tier 1 + 1.5).

    The backend's ``POST /{id}/hr/control`` (and send-agent-message for
    tier-1.5 speak) relays each action into the room via server SDK sends,
    which arrive here with ``participant=None``. Every handler first verifies
    the sender — a server relay or an ``hr-`` identity, never a candidate.
    The observer's own token is subscribe-only (it cannot publish data at
    all), so the ``hr-`` prefix allowance is pure defense in depth.

    - ``hr:skip_question``: the driver advances at the next safe boundary
      (skips never cut a playing reply mid-sentence and never stack on a
      parked ask; a second press while one is parked is dropped).
    - ``hr:mic``: the worker re-publishes a targeted ``control:mic`` at the
      candidate's browser — the stock client only honors the worker's
      targeted publishes, so the relay must be re-issued here.
    - ``hr:say`` (tier 1.5): speak the text as the interviewer. The spoken
      turn flows through the normal pipeline: tagged as a follow-up, flushed
      to the backend, and published to every room as ``ui:transcript``.
      Dropped (logged) while a reminder plays, while another speak-as line
      plays, or while the engine has speech in flight / an action parked —
      and while it plays, the engine's pacing loop is frozen so no
      reprompt/skip fires underneath it (stacking speech can hang the
      session).
    """
    # Strong refs for fire-and-forget tasks (same GC reason as elsewhere).
    bg: set[asyncio.Task] = set()
    # Single-flight for hr:say (proctoring idiom): stacking speech calls can
    # hang the session — a second request while one plays is dropped+logged.
    say_task: asyncio.Task | None = None

    def _relay_mic(action: str) -> None:
        lock_id = f"hr-{time.time_ns()}"

        async def _run() -> None:
            try:
                await _publish_mic_control(
                    ctx.room, interview_id, action, lock_id, "hr_control"
                )
            except Exception as exc:  # noqa: BLE001 - best-effort
                logger.info("hr mic control skipped: %s", str(exc)[:120])

        task = asyncio.create_task(_run())
        bg.add(task)
        task.add_done_callback(bg.discard)

    @ctx.room.on("data_received")
    def _on_hr(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        nonlocal say_task
        mtype = None
        try:
            msg = json.loads(bytes(packet.data).decode())
            mtype = msg.get("type") if isinstance(msg, dict) else None
        except Exception:  # noqa: BLE001 - ignore non-JSON packets
            return
        if not (isinstance(mtype, str) and mtype.startswith("hr:")):
            return
        if not _sender_trusted(packet, ("hr-",)):
            logger.info(
                "%s from %s dropped (untrusted sender)",
                mtype,
                _packet_sender_identity(packet) or "?",
            )
            return

        if closed.is_set():
            return

        if mtype == "hr:skip_question":
            if driver is None:
                logger.info("hr:skip_question ignored: no question engine")
                return
            driver.hr_skip()
            return

        if mtype == "hr:queue_question":
            # Relayed by the backend to this worker only (never the whole
            # room: the candidate must not receive the question text).
            if driver is not None:
                driver.queue_hr_question(
                    msg.get("id"), str(msg.get("phase_id") or ""), msg.get("text")
                )
                return
            qid = str(msg.get("id") or "").strip()[:64]
            if not qid:
                return
            refusal = json.dumps({"type": "ui:hr_questions", "items": [{
                "id": qid,
                "text": " ".join(str(msg.get("text") or "").split())[:500],
                "phase": str(msg.get("phase_id") or ""),
                "status": "rejected",
                "reason": "this session runs without the question engine, so it has no question queue",
            }]})
            task = asyncio.create_task(
                _ui_publish_to(ctx.room, refusal, [_hr_identity(interview_id)])
            )
            bg.add(task)
            task.add_done_callback(bg.discard)
            return

        if mtype == "hr:mic":
            _relay_mic("mute" if msg.get("action") == "mute" else "restore")
            return

        if mtype == "hr:say":
            text = str(msg.get("message") or "").strip()
            if not text:
                return
            if reminding.is_set():
                logger.info("hr:say dropped: a proctoring reminder is playing")
                return
            if say_task is not None and not say_task.done():
                logger.info("hr:say dropped: a speak-as line is still playing")
                return
            if driver is not None and driver.hr_say_busy():
                # Engine speech in flight or an action parked (the reaction
                # window) — speaking now would stack a second live handle on
                # the in-flight exchange (P12 review).
                logger.info("hr:say dropped: engine speech in flight / pending")
                return

            async def _speak_as() -> None:
                try:
                    if driver is not None:
                        # Freeze the pacing loop (silence clock + stale
                        # recovery) for the duration — no reprompt/skip may
                        # fire underneath the HR line. Turn intake stays
                        # open so this very line can land as a turn.
                        driver.say_pause()
                    handle = session.say(text, allow_interruptions=True)
                    await handle.wait_for_playout()
                except Exception as exc:  # noqa: BLE001 - best-effort
                    logger.info("hr:say skipped: %s", str(exc)[:120])
                finally:
                    if driver is not None:
                        driver.say_resume()

            say_task = asyncio.create_task(_speak_as())
            bg.add(say_task)
            say_task.add_done_callback(bg.discard)


def _room_metadata(ctx: JobContext) -> str | None:
    """The room metadata: the live room's once connected, else the job's snapshot (R7).

    The Orchestrator path wires proctoring BEFORE ``ctx.connect()``, when the live room is still
    empty; the job carries the room as it was when the job was assigned (after a reload: with the
    count the previous job saved). Tolerant of partial contexts (tests build them by hand).
    """
    live = getattr(ctx.room, "metadata", None)
    if live:
        return live
    job_room = getattr(getattr(ctx, "job", None), "room", None)
    return getattr(job_room, "metadata", None) or None


def _wire_proctoring(
    session: AgentSession,
    ctx: JobContext,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    backend: BackendClient,
    interview_id: str,
    language: str,
    driver: "QuestionEngineDriver | None" = None,
    on_end: Callable[[], None] | None = None,
    episodes: ProctorEpisodes | None = None,
    on_mic_lock: Callable[[bool], None] | None = None,
    pending_turn: Callable[[], bool] | None = None,
    turn_has_text: Callable[[], bool] | None = None,
    on_committed_turn: Callable[[str], None] | None = None,
    reminder_due: asyncio.Event | None = None,
    on_turn_cleared: Callable[[], None] | None = None,
) -> None:
    """React to anti-cheat signals the candidate's browser broadcasts.

    The backend forwards each proctoring violation into the room as a
    ``{"type": "proctor:violation", ...}`` message. The browser RE-REPORTS a
    violation that persists, so on each high-severity signal the agent speaks a
    short, pre-written reminder, escalating as it recurs. After
    ``_PROCTOR_END_AFTER`` warnings for the same behaviour it gives a final
    notice and ENDS the interview (leaves the meeting). It naturally stops once
    the candidate corrects the behaviour (the events stop arriving).

    Proctoring warnings must not be interrupted by the candidate, but playing
    them over an active microphone can create loud full-duplex artifacts. The
    agent asks the browser to mute the candidate mic, clears the in-flight user
    turn, waits for any current agent audio to finish interrupting, and only
    then plays the warning. It does not schedule a follow-up ``generate_reply``;
    the candidate's next answer drives the normal reply flow.

    When a question-engine driver is attached, its per-question silence clock
    is frozen for the duration of the reminder (the engine must not re-prompt
    or skip over a proctoring interjection).

    With ``episodes`` (Orchestrator path, S1) the count is per EPISODE of absence, not per
    reminder: the policy decides when to speak and when the session ends, and is told when
    each reminder finished playing. Without it the legacy per-reminder counting runs as before.

    ``on_mic_lock`` (S2) is told when the worker's own mic mute starts (True, just before the mute
    request) and ends (False, just after the restore), so the mute is not mistaken for the candidate's.

    G2 (Orchestrator path: ``pending_turn`` and ``on_committed_turn``): when the candidate has a turn
    in progress as a reminder starts (``pending_turn()``), the first clean-up COMMITS it instead of
    clearing it. The commit is ``skip_reply=True`` and its text is handed to ``on_committed_turn``:
    LiveKit would not run ``on_user_turn_completed`` while a reminder that cannot be interrupted is
    playing. ``turn_has_text()`` True (a FINAL in hand) commits without waiting for another FINAL.
    The reminder never waits for the commit; the clean-up after it does (bounded). One commit at a
    time. Without ``pending_turn`` (legacy path) the turn is cleared as before.

    ``on_turn_cleared`` (live run g2) is told each time LiveKit's turn was cleared, so the voice agent forgets
    the FINALs it yielded for it.

    G2-C (same wiring): the commit above is now the fallback. A reminder that is due while
    ``pending_turn()`` is True first WAITS (polling every ``_PROCTOR_DEFER_POLL_S``, at most
    ``_PROCTOR_DEFER_MAX_S``) for the turn to be delivered the normal way, then plays; nothing is
    muted, spoken or paused during the wait, and the violation still counts at signal time. If the
    session closes during the wait the reminder is dropped (the line is released, no
    ``end_interview`` from here). Only past the bound does the G2 commit + rescue run.
    """
    last_reminder = 0.0
    # Count ALL violations together, regardless of type. Seeded from the room metadata so a reload
    # (a new worker job for the same room) does not reset it (R7).
    total_violations: int = read_count(_room_metadata(ctx))
    mic_ack_waiters: dict[str, asyncio.Future[bool]] = {}
    # Single-flight guard: never run two reminders at once, and keep a strong ref
    # so the task isn't GC'd. Stacking speech calls can hang the session.
    reminder_task: asyncio.Task | None = None
    # Strong refs for fire-and-forget re-assert publishes (GC safety).
    bg: set[asyncio.Task] = set()
    # R6: the one timer (single-flight) that fires a reminder no signal will trigger.
    still_timer: asyncio.Task | None = None

    # M5: the latest save; the next one waits for it, so writes land in count order
    last_save: asyncio.Task | None = None

    def _save_count(count: int) -> None:
        """R7: save the new count in the room metadata, in the background (failures only logged).
        Saves are chained: each waits for the previous one, so a slow write never lands last."""
        nonlocal last_save
        try:
            api_client = ctx.api
            room_name = getattr(ctx.room, "name", "") or ctx.job.room.name
        except Exception as exc:  # noqa: BLE001 - no API / room name (console mode): memory only
            logger.info("proctoring count not saved (%s)", type(exc).__name__)
            return
        previous = last_save

        async def _save() -> None:
            if previous is not None and not previous.done():
                await asyncio.wait({previous})  # never raises; persist_count logs its own failure
            # metadata read at write time (the freshest view of the other keys)
            await persist_count(api_client, room_name, _room_metadata(ctx), count)

        task = last_save = asyncio.create_task(_save())
        bg.add(task)
        task.add_done_callback(bg.discard)

    last_kind: str | None = None

    def _current_count() -> int:
        """The counter that ends the session: episodes (S1) or legacy reminders."""
        return episodes.count if episodes is not None else total_violations

    last_sent: tuple | None = None  # the last count message (an identical one is not sent twice)

    def _publish_count(ending: bool = False, *, force: bool = False) -> None:
        """``ui:proctor_count`` to the whole room: the candidate's screen shows
        it as a deterrent and the HR observer sees the same number. It is
        exactly the counter that ends the session at ``_PROCTOR_END_AFTER``
        (with ``episodes`` the episode count, else the reminder count).
        ``force``: send even when nothing changed (someone joined)."""
        nonlocal last_sent
        key = (_current_count(), last_kind, ending)
        if key == last_sent and not force:
            return
        last_sent = key
        payload = json.dumps({
            "type": "ui:proctor_count",
            "count": key[0],
            "max": _PROCTOR_END_AFTER,
            "kind": last_kind,
            "ending": ending,
        })
        task = asyncio.create_task(_ui_room_publish(ctx.room, payload))
        bg.add(task)
        task.add_done_callback(bg.discard)

    @ctx.room.on("participant_connected")
    def _on_joined(_participant) -> None:  # noqa: ANN001 (livekit Participant)
        # A reloaded candidate page or a late HR observer gets the count
        # again (the counter lives in this worker, not in the browser).
        if _current_count() and not closed.is_set():
            _publish_count(force=True)

    async def _mute_candidate(lock_id: str) -> None:
        fut = asyncio.get_running_loop().create_future()
        mic_ack_waiters[lock_id] = fut
        try:
            await _publish_mic_control(
                ctx.room, interview_id, "mute", lock_id, "proctoring_warning"
            )
            try:
                await asyncio.wait_for(fut, timeout=_PROCTOR_MIC_ACK_TIMEOUT)
                logger.info("proctoring mic muted: %s", lock_id)
            except asyncio.TimeoutError:
                logger.info("proctoring mic mute ack timed out: %s", lock_id)
        except Exception as exc:  # noqa: BLE001 - warning must still land
            logger.info("proctoring mic mute skipped: %s", str(exc)[:120])
        finally:
            mic_ack_waiters.pop(lock_id, None)

    async def _restore_candidate_mic(lock_id: str) -> None:
        try:
            await _publish_mic_control(
                ctx.room, interview_id, "restore", lock_id, "proctoring_warning"
            )
        except Exception as exc:  # noqa: BLE001 - best-effort
            logger.info("proctoring mic restore skipped: %s", str(exc)[:120])

    def _clear_user_audio_turn() -> None:
        try:
            session.clear_user_turn()
        except Exception as exc:  # noqa: BLE001 - no in-flight turn is fine
            logger.info("proctoring clear user turn skipped: %s", str(exc)[:120])
            return
        if on_turn_cleared is not None:  # the FINALs LiveKit held for that turn are gone with it
            try:
                on_turn_cleared()
            except Exception as exc:  # noqa: BLE001 - a hook must never break the reminder
                logger.warning("proctoring turn-cleared hook failed (%s)", type(exc).__name__)

    # G2: the reminder's commit of the candidate's turn, while it is in flight (one at a time)
    commit_fut: asyncio.Future | None = None

    def _on_committed(fut: asyncio.Future, started: float, timeout: float, final: bool) -> None:
        """G2: the commit ended. Its text goes on as a normal turn; logs carry lengths and times only."""
        nonlocal commit_fut
        if fut is commit_fut:
            commit_fut = None
        if fut.cancelled():
            logger.info("proctoring turn commit cancelled")
            return
        exc = fut.exception()
        if exc is not None:
            logger.info("proctoring turn commit failed (%s)", type(exc).__name__)
            return
        text = fut.result() or ""
        waited_ms = round((asyncio.get_running_loop().time() - started) * 1000)
        if not text.strip():
            if reminding.is_set():
                _clear_user_audio_turn()  # the turn is taken (see below)
            logger.info(
                "proctoring turn commit: nothing to send (waited %d ms, timeout %.1f s, final=%s)",
                waited_ms, timeout, final,
            )
            return
        logger.info(
            "proctoring reminder committed the candidate's turn (%d chars, waited %d ms)",
            len(text), waited_ms,
        )
        try:
            on_committed_turn(text)  # first: its words are delivered, so the clear below does not count them lost
        except Exception as exc:  # noqa: BLE001 - a hook must never break the reminder
            logger.warning("proctoring committed-turn hook failed (%s)", type(exc).__name__)
        if reminding.is_set():
            # the turn is taken: a late FINAL of the same speech must not make a second turn. Only
            # inside a reminder (mic locked); a late result outside one leaves the next turn alone.
            _clear_user_audio_turn()

    def _settle_user_turn() -> None:
        """First clean-up before a reminder: commit the candidate's turn in progress (G2), else clear."""
        nonlocal commit_fut
        if pending_turn is None or on_committed_turn is None:
            _clear_user_audio_turn()  # legacy path: as before
            return
        if commit_fut is not None:  # RF2: never commit twice, never clear what it still reads
            logger.info("proctoring turn commit still pending: not committed again")
            return
        try:
            pending = bool(pending_turn())
            has_text = bool(turn_has_text()) if turn_has_text is not None else False
        except Exception as exc:  # noqa: BLE001 - a hook must never break the reminder
            logger.warning("proctoring pending-turn hook failed (%s)", type(exc).__name__)
            pending = has_text = False
        if not pending:
            _clear_user_audio_turn()  # R3: nothing said and nobody speaking
            return
        timeout = 0.0 if has_text else _PROCTOR_COMMIT_SPEAKING_S
        started = asyncio.get_running_loop().time()
        try:
            fut = session.commit_user_turn(transcript_timeout=timeout, skip_reply=True)
        except Exception as exc:  # noqa: BLE001 - session gone: fall back to the old clear
            logger.info("proctoring turn commit skipped (%s)", type(exc).__name__)
            _clear_user_audio_turn()
            return
        commit_fut = fut
        fut.add_done_callback(lambda f: _on_committed(f, started, timeout, has_text))
        logger.info("proctoring reminder commits the candidate's turn (final=%s)", has_text)

    async def _await_commit() -> None:
        """G2: before the clean-up after a reminder, let its commit finish (bounded)."""
        nonlocal commit_fut
        fut = commit_fut
        if fut is None:
            return
        if fut.done():
            await asyncio.sleep(0)  # its done-callback (_on_committed) is scheduled, not run yet: let it deliver first
            return
        done, _ = await asyncio.wait({fut}, timeout=_PROCTOR_COMMIT_WAIT_S)
        if not done:
            logger.warning("proctoring turn commit still pending after the reminder")
            # a commit that never resolves must not skip every later reminder's first clean-up;
            # a late result is still handed on by _on_committed
            if fut is commit_fut:
                commit_fut = None
                logger.info("proctoring turn commit guard released (commit_timeout)")

    async def _reassert_mute() -> None:
        """Re-lock the mic after a spoofed unmute (worker-side, P12)."""
        try:
            await _publish_mic_control(
                ctx.room,
                interview_id,
                "mute",
                f"reassert-{time.time_ns()}",
                "proctoring_warning",
            )
        except Exception as exc:  # noqa: BLE001 - best-effort
            logger.info("mic re-assert skipped: %s", str(exc)[:120])

    async def _wait_for_turn() -> str | None:
        """G2-C: the candidate has a turn in progress: let it be delivered the normal way before the
        reminder mutes or speaks. Polls ``pending_turn`` every ``_PROCTOR_DEFER_POLL_S`` and stops when
        it is False (``turn_done``), the session closes (``closed``) or ``_PROCTOR_DEFER_MAX_S`` passed
        (``timeout``: the G2 commit + rescue runs as the fallback). Returns None when nothing was
        pending (no wait, no log). A hook that raises ends the wait (``hook_error``): play now (G2's
        settle follows)."""
        if pending_turn is None or on_committed_turn is None:
            return None  # legacy path: never defers
        try:
            if not pending_turn():
                return None
        except Exception as exc:  # noqa: BLE001 - a hook must never break the reminder
            logger.warning("proctoring pending-turn hook failed (%s)", type(exc).__name__)
            return None
        loop = asyncio.get_running_loop()
        started = loop.time()
        logger.info("proctoring reminder deferred: candidate turn in progress")
        if reminder_due is not None:
            reminder_due.set()  # G2-C: replies made from now on wait for the reminder (cleared by _act)
        outcome = "timeout"
        while True:
            if closed.is_set():
                outcome = "closed"
                break
            remaining = _PROCTOR_DEFER_MAX_S - (loop.time() - started)
            if remaining <= 0:
                break
            try:  # wakes early (and stays silent) when the session closes
                await asyncio.wait_for(closed.wait(), min(_PROCTOR_DEFER_POLL_S, remaining))
                outcome = "closed"
                break
            except asyncio.TimeoutError:
                pass
            try:
                if not pending_turn():
                    outcome = "turn_done"
                    break
            except Exception as exc:  # noqa: BLE001 - play now; the existing settle handles the rest
                logger.warning("proctoring pending-turn hook failed (%s)", type(exc).__name__)
                outcome = "hook_error"
                break
        logger.info(
            "proctoring reminder after deferral (waited %d ms, %s)",
            round((loop.time() - started) * 1000), outcome,
        )
        return outcome

    async def _act(line: str, ending: bool, count: int, kind: str) -> None:
        # G2-C: with a candidate turn in progress, wait for it to be delivered BEFORE anything below
        # (no reminding flag, no pause, no mute): nothing is cut, so G2's rescue is the rare fallback.
        # ``reminder_due`` is set by the wait (only when it really defers) and cleared right after
        # ``reminding.set()`` (the reminder then holds the line itself) or on any exit: try/finally, so
        # a closed session, a hook error or an exception can never leave a reply held.
        try:
            if await _wait_for_turn() == "closed":
                # The session closed meanwhile: speak nothing, mute nothing, and return before ``if ending:``
                # (no second end_interview when HR's control:end or an earlier end already closed it). A
                # candidate leave or reload does NOT end the interview here: the session close only sends
                # candidate_left. The rejoin-window expiry then hands the session to HR (awaiting_hr), it is
                # not an end_interview. The Nth-episode count is saved in room metadata, so after a rejoin
                # the very next high signal ends it (ProctorEpisodes start_count).
                if episodes is not None:
                    _release_line()  # never speaks into a closed session; just frees the line
                    _arm_still_timer()
                return
            # Block pacing while the warning itself is queued so it does not
            # race the speech pipeline. Do not generate a resume turn here;
            # the candidate's next answer should drive the next normal reply.
            lock_id = f"proctor-{time.time_ns()}"
            reminding.set()  # before the clear below: the line is never free in between
        finally:
            if reminder_due is not None:
                reminder_due.clear()
        if driver is not None:
            driver.pause()  # freeze the engine's per-question clock (P10b)
        try:
            if on_mic_lock is not None:
                on_mic_lock(True)  # S2: the mute that follows is ours
            await _mute_candidate(lock_id)
            _settle_user_turn()  # G2: commit the candidate's turn in progress, else clear
            try:
                await session.interrupt(force=True)
            except Exception:  # noqa: BLE001 - nothing to interrupt is fine
                pass
            logger.info(
                "proctoring reminder speaking: %s allow_interruptions=%s",
                lock_id,
                _PROCTOR_ALLOW_INTERRUPTIONS,
            )
            handle = session.say(
                line, allow_interruptions=_PROCTOR_ALLOW_INTERRUPTIONS
            )
            await handle.wait_for_playout()
            await _await_commit()  # G2: the clear below must not wipe a turn still being committed
            _clear_user_audio_turn()

        except Exception as exc:  # noqa: BLE001 - best-effort
            logger.info("proctoring reminder skipped: %s", str(exc)[:120])
        finally:
            await _restore_candidate_mic(lock_id)
            if on_mic_lock is not None:
                on_mic_lock(False)  # S2: the restore is done (its unmute event may still arrive)
            if driver is not None:
                driver.resume()
            reminding.clear()
            if episodes is not None:  # S1: the cooldown runs from the end of playout
                _release_line()  # may hand out an ending that waited for this reminder
                _arm_still_timer()  # R6: a due reminder may have waited for this one

        if ending:
            # Mark the interview ended, then close the session so the agent
            # actually leaves the meeting (closed → pacing loop exits →
            # entrypoint returns → worker disconnects).
            logger.warning(
                "ending interview %s after %d proctoring violations (%s)",
                interview_id, count, kind,
            )
            if on_end is not None:  # R14
                on_end()
            try:
                await backend.end_interview(interview_id)
            except Exception:  # noqa: BLE001 - leave regardless
                logger.exception("backend end_interview failed")
            closed.set()
            _cancel_still_timer()

    def _cancel_still_timer() -> None:
        nonlocal still_timer
        if (
            still_timer is not None
            and not still_timer.done()
            and still_timer is not asyncio.current_task()  # the timer re-arming from inside
        ):
            still_timer.cancel()
        still_timer = None

    def _arm_still_timer() -> None:
        """R6: (re)start the one timer for the reminder that is next due, if any."""
        nonlocal still_timer
        assert episodes is not None
        _cancel_still_timer()
        if closed.is_set():
            return
        due = episodes.next_due()
        if due is None:
            return

        async def _fire() -> None:
            try:  # wake early (and stay silent) when the session closes
                await asyncio.wait_for(closed.wait(), max(0.0, due - time.monotonic()))
                return
            except asyncio.TimeoutError:
                pass
            if closed.is_set():  # closed in the same loop turn as the wake-up
                return
            cue = episodes.on_timer(time.monotonic())
            if cue is not None:  # (no cue = line busy: the re-arm after reminder_done covers it)
                _speak_cue(cue, _lang(), timer=True)
                _arm_still_timer()  # a cue without a line must not lose the timer

        still_timer = asyncio.create_task(_fire())

    def _lang() -> str:
        return "vi" if str(language or "").lower().startswith("vi") else "en"

    def _release_line() -> None:
        """The reminder line is free again; speak the ending that was waiting for it, if any."""
        assert episodes is not None
        cue = episodes.reminder_done(time.monotonic())
        if cue is not None and not closed.is_set():  # never speak into a closing session
            _speak_cue(cue, _lang())

    def _speak_cue(cue, lang: str, *, timer: bool = False) -> None:  # noqa: ANN001 (ProctorCue)
        """Turn a policy cue into the spoken reminder (shared by signals and the timer)."""
        nonlocal reminder_task
        assert episodes is not None
        if cue.step == "still":
            line, ending = STILL_AWAY[lang], False
            logger.info(
                "proctoring episode %d still open: one more reminder", cue.count
            )
        else:
            line, final = _proctor_line(cue.kind, cue.count, language)
            ending = cue.ending or final  # a final notice is never spoken without ending
            if ending and line:
                _publish_count(True)  # the room sees the final notice (deferred ones too)
            if timer:
                logger.info(
                    "proctoring episode %d: deferred reminder after cooldown", cue.count
                )
            else:
                logger.info("proctoring episode %d opened (%s)", cue.count, cue.kind)
            if not line:  # no line for this kind: release the line, nothing to speak
                _release_line()
                return
        reminder_task = asyncio.create_task(_act(line, ending, cue.count, cue.kind))

    def _on_episode_signal(kind: str) -> None:
        """Episodes path (S1): the policy groups signals and decides when to speak."""
        nonlocal last_kind
        assert episodes is not None
        if closed.is_set():
            return
        lang = _lang()
        if kind not in _REMINDER_DATA["reminders"][lang]:
            return  # unknown kind — nothing to say
        before = episodes.count
        cue = episodes.on_signal(kind, time.monotonic())
        if episodes.count > before:
            _save_count(episodes.count)  # R7: a new episode: a reload must keep it
            last_kind = kind
            _publish_count(bool(cue is not None and cue.ending))  # the room sees the new count
        if cue is None:
            if episodes.count > before:
                logger.info("proctoring episode %d opened during cooldown", episodes.count)
        else:
            _speak_cue(cue, lang)
        _arm_still_timer()  # R6: the signal may have opened an episode that needs a timer

    @ctx.room.on("data_received")
    def _on_data(packet) -> None:  # noqa: ANN001 (livekit DataPacket)
        nonlocal last_reminder, reminder_task, total_violations, last_kind
        try:
            msg = json.loads(bytes(packet.data).decode())
        except Exception:  # noqa: BLE001 - ignore non-JSON / unrelated packets
            return
        if msg.get("type") == "control:mic_ack":
            lock_id = str(msg.get("lock_id") or "")
            fut = mic_ack_waiters.get(lock_id)
            if fut is not None and not fut.done():
                fut.set_result(bool(msg.get("ok", False)))
            return
        if msg.get("type") == "control:mic":
            # Worker-side sender check (P12): mic controls are only ever
            # published by this worker (targeted at the candidate's browser)
            # or relayed by the backend. The stock client honors ANY sender,
            # so a second candidate session could otherwise publish a forged
            # "restore" and unmute itself during a proctoring lock. Drop it,
            # and while a lock is active re-assert the mute within RTT.
            if _sender_trusted(packet, ("agent-", "hr-")):
                return  # our own / an HR-relayed control — nothing to apply
            logger.info(
                "untrusted control:mic from %s dropped",
                _packet_sender_identity(packet) or "?",
            )
            if reminding.is_set():
                task = asyncio.create_task(_reassert_mute())
                bg.add(task)
                task.add_done_callback(bg.discard)
            return
        if msg.get("type") != "proctor:violation":
            return
        # Server-relayed only (P12): proctor events arrive via the backend.
        # A participant publishing one is spoofing agent warnings (which
        # could force the interview to end) — dropped.
        if not _sender_is_server(packet):
            logger.info(
                "proctor:violation from %s dropped (non-server sender)",
                _packet_sender_identity(packet) or "?",
            )
            return

        kind = msg.get("kind")
        logger.info("proctoring violation: %s (%s)", kind, msg.get("severity"))
        if episodes is not None and kind in RETURN_KINDS:  # R6: the candidate is back
            episodes.on_return(kind, time.monotonic())
            logger.info("proctoring return reported (%s)", kind)
            _arm_still_timer()
            return
        if msg.get("severity") != "high":
            return

        if episodes is not None:
            _on_episode_signal(kind)
            return

        now = time.monotonic()
        if closed.is_set() or now - last_reminder < _PROCTOR_REMINDER_COOLDOWN:
            return
        # A reminder is still being spoken — don't stack another speech call.
        if reminder_task is not None and not reminder_task.done():
            return

        # Count ANY violation toward the total - don't distinguish between types
        total_violations += 1
        count = total_violations
        line, ending = _proctor_line(kind, count, language)
        if not line:
            total_violations -= 1  # unknown kind: not a warning, not counted
            return
        _save_count(count)  # R7 (a counted warning only)
        last_reminder = now
        last_kind = kind
        _publish_count(ending)

        reminder_task = asyncio.create_task(_act(line, ending, count, kind))


async def _flush(
    backend: BackendClient,
    interview_id: str,
    transcript: TranscriptLog,
    flush_lock: asyncio.Lock,
) -> None:
    async with flush_lock:
        pending = transcript.pending()
        flushed = 0
        for turn in pending:
            try:
                ok = await backend.append_transcript_turn(
                    interview_id,
                    turn.role,
                    turn.content,
                    turn.ts,
                    phase_id=turn.phase_id,
                    question_id=turn.question_id,
                    kind=turn.kind,
                    by=turn.by,
                )
            except httpx.HTTPStatusError as exc:
                # 401/422 = the backend deterministically rejects this turn
                # (validation, or the P14 hr-role service handshake). Retrying
                # can never succeed, and leaving it at the head of pending()
                # would starve every later candidate/agent turn — drop it.
                if exc.response.status_code in (401, 422):
                    logger.warning(
                        "transcript turn rejected (%s, role=%r); dropping it",
                        exc.response.status_code,
                        turn.role,
                    )
                    flushed += 1
                    continue
                raise
            if not ok:
                break
            flushed += 1
        transcript.mark_flushed(flushed)


async def _run_pacing(
    session: AgentSession,
    clock: PacingClock,
    closed: asyncio.Event,
    reminding: asyncio.Event,
    driver: "QuestionEngineDriver | None" = None,
) -> None:
    """Tick the clock; pump pacing instructions; end on a terminal signal.

    Stops promptly when the session closes (participant disconnect) so we never
    call generate_reply on a dead session.  Skips pacing nudges while a
    proctoring reminder is in progress to avoid racing on the speech pipeline.

    With the question engine attached, each tick first probes the engine
    (silence → re-prompt → skip), and the session-level DEAD_AIR nudge stays
    suppressed while the engine owns the wait — the engine's own cadence
    handles that silence. ABANDON / WRAP_SOON / FORCE_END are never suppressed.
    """
    last = None
    while not closed.is_set():
        try:
            # Wake every second, but exit immediately if the session closes.
            await asyncio.wait_for(closed.wait(), timeout=1.0)
            break
        except asyncio.TimeoutError:
            pass
        if driver is not None:
            driver.tick()
        signal = clock.signal()
        if signal == last:
            continue
        last = signal
        if signal is PacingSignal.DEAD_AIR and driver is not None and (
            driver.owns_wait()
        ):
            # `last` is not updated here, so the moment the engine stops
            # owning the wait (exhausted / code mode) the dead-air nudge can
            # still fire exactly once.
            continue
        instruction = signal_instruction(signal)
        if instruction:
            # Skip this nudge if a proctoring reminder + resume is in flight;
            # the reminder's own generate_reply already re-establishes the turn.
            if reminding.is_set():
                continue
            # tool_choice="none": pacing nudges are system-driven, never need
            # MCP tools; offering them makes the LLM loop to max steps.
            try:
                await session.generate_reply(
                    instructions=instruction, tool_choice="none"
                )
            except RuntimeError:
                logger.info("session no longer running; stopping pacing")
                break
        if is_terminal(signal):
            logger.info("terminal pacing signal %s — ending session", signal)
            break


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
        WorkerOptions(entrypoint_fnc=entrypoint, agent_name=settings.agent_name)
    )
