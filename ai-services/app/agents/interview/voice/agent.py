"""Voice shell of the Orchestrator path (no LLM, it forwards each final turn) and its STT / TTS / VAD session."""
import asyncio
import dataclasses
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, NamedTuple

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    stt,
)
from livekit.plugins import silero

from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.room.wiring import _build_turn_handling
from app.agents.interview.speech_meter import SpeechMeter
from app.agents.interview.stt_probe import ProbedSTT
from app.agents.interview.voice.quiet_check import QuietCheck
from app.agents.interview.voice.quiet_stt import QuietTranscriber
from app.agents.interview.voice.report_stt import MAX_REPORT_AUDIO_S, ReportTranscriber, TurnRefs
from app.agents.interview.voice.turn_stt import PRE_ROLL_S, TurnTranscriber, WholeTurn
from app.asr_fix.dual_stt import guard_reason
from app.asr_fix.fixer import AsrFixer, FixResult
from app.config import settings
from app.contracts import ASR_MAX_RAW, AsrSegment
from app.infra.stt import build_stt
from app.infra.tts import build_tts
from app.orchestrator.utterance import is_hallucination, is_unclear

if TYPE_CHECKING:
    from app.agents.interview.voice.voice_tap import VoiceTap

logger = logging.getLogger("interview-agent")

_ORCH_USER_QUIET_S = 3.0  # R7: the candidate counts as busy this long after they stop speaking

# A FINAL the stt_node yielded and no ``deliver_turn`` consumed yet is a candidate turn still on its way inside LiveKit.
# It counts as lost (LiveKit skipped its end-of-turn) when this long has passed
# since the candidate's LAST activity (the newest FINAL, the last start / end of a speech segment) with nobody speaking
# and no STT request or fix running: it is then forgotten and ONE warning with counts is logged, so a dropped turn can
# never keep the session pending. Measured from the newest activity, not the oldest FINAL: a long answer in several
# segments commits 1.5 s after its last one, long after the first FINAL (review I1). Claude chọn: 8 s.
UNDELIVERED_TTL_S = 8.0
_BUSY_RECHECK_S = 1.0  # a busy candidate / STT holds the expiry; it is looked at again this often
# An empty segment let go of more than PRE_ROLL_S minus this after its END: the lead-in kept may miss the answer's onset
# (re-review of the final fix wave). Claude chọn per the controller: 0.5 s of margin for VAD's START delay.
_LATE_DROP_MARGIN_S = 0.5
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
    tracking, so a take, a clear and an expiry treat both alike. ``gen``: the whole-turn buffer its audio went to.
    ``audio``: with the report STT, its segment's audio (the probe's, what the segment STT heard)."""

    text: str
    at: float
    seg: "_Seg | None" = None
    gen: int = 0
    audio: rtc.AudioFrame | None = None


def _ref_kw(ref: str | None) -> dict:
    """``on_turn``'s ``ref`` keyword, only when there is one: without the report STT the call is as before."""
    return {} if ref is None else {"ref": ref}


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
                 busy: Callable[[], bool] | None = None,
                 turn_stt: TurnTranscriber | None = None,
                 segment_stt: ProbedSTT | None = None,
                 report_stt: ReportTranscriber | None = None,
                 turn_refs: TurnRefs | None = None,
                 on_lost: Callable[[], None] | None = None,
                 quiet_stt: QuietTranscriber | None = None,
                 agent_speaking: Callable[[], bool] | None = None,
                 voice_tap: "VoiceTap | None" = None) -> None:
        super().__init__(instructions="")
        # ``on_turn(text)``; with a ``fixer`` it is ``on_turn(text, asr)`` (what the fixer changed, or None); with the
        # report STT each turn also gets ``ref=`` (the name its later ``transcript_revised`` uses)
        self._on_turn = on_turn
        self._on_empty = on_empty  # R4: a VAD segment ended with no transcript (a cough, a noise)
        self._on_text = on_text  # R4: a kept (non-hallucinated) transcript arrived
        self._on_drop = on_drop  # R4: one FINAL was dropped as a hallucination (the turn may go on)
        self._on_drop_turn = on_drop_turn  # R4b: a whole turn was dropped as a hallucination
        self._on_lost = on_lost  # R4c: tracked FINALs expired undelivered (LiveKit lost that turn)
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
        # Whole-turn re-transcription (``stt_whole_turn``): fed from the stt_node, taken (never awaited) at each turn.
        # ``_turn_gen`` numbers its buffers (one more at every take / reset); each FINAL carries the number of the
        # buffer its audio went to (``_end_gen``: the one at its segment's END, which StreamAdapter always sends
        # before the FINAL), so deliver_turn can tell whether the whole-turn run heard exactly LiveKit's turn.
        self._turn_stt = turn_stt
        self._turn_gen = 0
        self._end_gen = 0
        self._final_due = False  # a segment ended, and neither its FINAL nor the next START has come yet
        self._turn_stt_failed: set[str] = set()  # transcriber calls that raised once (logged once each)
        # The session's segment STT probe (``in_flight``, ``finals_out``): with the FINALs this stt_node has seen
        # (held or dropped, ``_finals_seen``; ``_results_base`` lines the two counts up when a stream starts), it says
        # whether a segment's words are still on their way to LiveKit. Without it an ended segment with no FINAL yet
        # counts as on its way.
        self._segment_stt = segment_stt
        self._finals_seen = 0
        self._results_base = 0
        self._late_gen: int | None = None  # a buffer begun while words were on their way: its start may be missing
        # Report STT (``report_stt``, AI-mode Vietnamese sessions): every turn handed on gets a ref; its audio (the
        # audio of its own FINALs' segments, kept by the probe and carried by each ``_Held``) goes to AssemblyAI after
        # the turn. The probe keeps that audio only while the report STT is on.
        self._report_stt = report_stt if turn_refs is not None else None
        self._turn_refs = turn_refs
        if self._report_stt is not None and segment_stt is not None:
            segment_stt.keep_audio = True
        # Quiet check (``quiet_stt``): speech the VAD never opened a segment for (a whisper) is found by energy in the
        # stt_node's frames, transcribed once and delivered as a turn. Both None: none (see ``_feed_quiet``).
        self._quiet_stt = quiet_stt
        self._quiet = QuietCheck() if quiet_stt is not None else None
        self._agent_speaking = agent_speaking
        self._quiet_running = False  # a quiet-check request is in flight
        self._segment_epoch = 0  # one more at every START of a VAD segment: a result older than that is stale
        self._agent_epoch = 0  # one more at every time the AI starts speaking (seen in the tap): same use
        self._agent_was_speaking = False
        self._quiet_failed: set[str] = set()  # quiet-check calls that raised once (logged once each)
        # other_voice sensor (``voice_tap``): a passive tap on the candidate's frames, the VAD's START / END and the AI's
        # TTS frames. It changes nothing the agent does; None: none (see ``_feed_voice``, ``tts_node``).
        self._voice_tap = voice_tap
        self._voice_failed: set[str] = set()  # tap calls that raised once (logged once each)
        if turn_stt is not None and fixer is not None:  # the whole turn is fixed in its own run, before the commit
            self._turn_stt_do("use_fix", self._fix_whole)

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

    def speech_open(self) -> bool:
        """R4c: a VAD segment of the STT stream is open (START seen, END not yet; a lost END stops counting after
        ``_OPEN_SPEECH_MAX_S``). The driver reads it: the session's VAD can end before this one."""
        at = self._speech_open_at
        return at is not None and time.monotonic() - at < _OPEN_SPEECH_MAX_S

    def clear_undelivered(self) -> None:
        """Forget the tracked FINALs without a word (the session closed: nothing is lost any more), and the open turn's
        whole-turn audio and run with them."""
        self._held = []
        self._arm_undelivered_timer()
        self._reset_turn_buffer()

    # ----- whole-turn re-transcription (TurnTranscriber) -----

    def _turn_stt_do(self, name: str, *args):  # noqa: ANN202
        """Call the whole-turn transcriber (event loop only). A bug there must never break the audio or a turn: it
        then counts as no whole-turn text, one warning per call name."""
        if self._turn_stt is None:
            return None
        try:
            return getattr(self._turn_stt, name)(*args)
        except Exception as exc:  # noqa: BLE001
            if name not in self._turn_stt_failed:
                self._turn_stt_failed.add(name)
                logger.warning("turn stt %s failed: %s", name, type(exc).__name__)
            return None

    def _reset_turn_buffer(self, *, keep_lead_in: bool = False) -> None:
        """Drop the whole-turn audio and run: a new buffer begins (the FINALs held so far are not in it).
        ``keep_lead_in``: the last ``PRE_ROLL_S`` stays, as if the turn had never opened (``TurnTranscriber.discard``)."""
        on_way = self._segment_words_on_way()
        self._turn_stt_do("discard" if keep_lead_in else "reset")
        self._new_buffer(on_way)

    def _drop_uncommitted(self) -> None:
        """A segment ended with no FINAL kept (its STT came back empty, or its words were dropped as invented): LiveKit
        got nothing from it. When the buffer it went to holds no kept FINAL either, that buffer is only this noise (a
        cough, an echo of the agent): it must not lead the next turn's whole-turn audio (final review C1).
        Let go of late (its request ran long), the kept lead-in may no longer reach back to where the answer began:
        StreamAdapter holds the next START until that request returns. That buffer is never used (``late_start``).
        ``_activity_at`` is still the segment's END here: every caller runs before the next START."""
        if self._end_gen != self._turn_gen or any(h.gen == self._turn_gen for h in self._held):
            return  # it went with an earlier buffer, or it is part of a turn with words
        self._reset_turn_buffer(keep_lead_in=True)
        if time.monotonic() - self._activity_at > PRE_ROLL_S - _LATE_DROP_MARGIN_S:
            self._late_gen = self._turn_gen

    async def _fix_whole(self, text: str) -> FixResult:
        """The fix chained onto each whole-turn run (in its background task, before the commit; final review I2): no
        earlier segments (the turn is all there), and not counted in flight (nothing waits for it)."""
        return await self._fixer.fix(text, question=self._last_question(), earlier=[], count_in_flight=False)

    def _new_buffer(self, on_way: bool) -> None:
        """Number the buffer that begins at a reset. Begun while a segment is open or its words are on their way, it
        may miss audio its FINALs will claim: the buffer (not open) keeps only the pre-roll, and StreamAdapter holds the
        next START until the running request returns (review I1). Such a buffer is never used (``late_start``)."""
        self._turn_gen += 1
        if on_way or self._speech_open_at is not None:
            self._late_gen = self._turn_gen

    async def _feed_turn_stt(self, audio) -> AsyncIterator:  # noqa: ANN001
        """The candidate audio, unchanged, each frame also kept by the whole-turn transcriber. With the probe, an ended
        segment whose request came back with no words is seen here (no FINAL will come), so its buffer is let go at
        once, not only at the next START."""
        async for frame in audio:
            self._turn_stt_do("push", frame)
            if self._final_due and self._segment_stt is not None and not self._segment_words_on_way():
                self._final_due = False
                self._drop_uncommitted()
            yield frame

    def _quiet_do(self, name: str, *args):  # noqa: ANN202
        """Call the QuietCheck (event loop only). A bug there must never break the audio or a turn: it then counts as
        nothing found, one warning per call name."""
        if self._quiet is None:
            return None
        try:
            return getattr(self._quiet, name)(*args)
        except Exception as exc:  # noqa: BLE001
            if name not in self._quiet_failed:
                self._quiet_failed.add(name)
                logger.warning("quiet check %s failed: %s", name, type(exc).__name__)
            return None

    async def _feed_quiet(self, audio) -> AsyncIterator:  # noqa: ANN001
        """The candidate audio, unchanged, each frame also seen by the QuietCheck; a region it returns goes to
        ``_on_quiet_region``. Composes with ``_feed_turn_stt`` (either may wrap the other)."""
        async for frame in audio:
            now = time.monotonic()
            speaking = False
            if self._agent_speaking is not None:
                try:
                    speaking = bool(self._agent_speaking())
                except Exception:  # noqa: BLE001 - a hook must never break the audio
                    speaking = False
            if speaking and not self._agent_was_speaking:
                self._agent_epoch += 1  # the AI spoke since a region was returned: that region is stale
            self._agent_was_speaking = speaking
            self._quiet_do("agent_speaking", speaking, now)
            region = self._quiet_do("push", frame, now)
            if region:
                self._on_quiet_region(region)
            yield frame

    def set_voice_tap(self, tap: "VoiceTap | None") -> None:
        """Attach the voice tap once it is ready (the model loads in the background); before the session starts."""
        self._voice_tap = tap

    def _voice_do(self, name: str, *args) -> None:  # noqa: ANN002
        """Call the voice tap (event loop only). The tap guards itself; this is the second net: a bug there must never
        break the audio or a turn, one warning per call name."""
        tap = self._voice_tap
        if tap is None:
            return
        try:
            getattr(tap, name)(*args)
        except Exception as exc:  # noqa: BLE001
            if name not in self._voice_failed:
                self._voice_failed.add(name)
                logger.warning("voice tap %s failed: %s", name, type(exc).__name__)

    async def _feed_voice(self, audio) -> AsyncIterator:  # noqa: ANN001
        """The candidate audio, unchanged, each frame also seen by the voice tap. Composes with the other taps."""
        async for frame in audio:
            self._voice_do("push", frame, time.monotonic())
            yield frame

    async def _feed_agent_voice(self, frames) -> AsyncIterator:  # noqa: ANN001
        """The AI's TTS frames, unchanged, each also seen by the voice tap (its reference voice)."""
        try:
            async for frame in frames:
                self._voice_do("agent_frame", frame)
                yield frame
        finally:
            close = getattr(frames, "aclose", None)
            if close is not None:
                await close()

    def tts_node(self, text, model_settings):  # noqa: ANN001, ANN201
        """As ``Agent.tts_node``; with a voice tap its frames also pass the tap on their way (nothing is changed)."""
        frames = Agent.default.tts_node(self, text, model_settings)
        return frames if self._voice_tap is None else self._feed_agent_voice(frames)

    @property
    def quiet_in_flight(self) -> int:
        """1 while a quiet-check request runs (the driver counts it as an STT request in flight), else 0."""
        return 1 if self._quiet_running else 0

    def _fix_or_words_on_way(self) -> bool:
        """A VAD segment's words are still on their way: a segment's request or its fix runs, or a segment ended and its
        FINAL has not come. While the consumer awaits a fix the next segment's START waits in StreamAdapter's channel, so
        its sound looks like "no VAD" to the quiet tap: nothing may be taken as quiet then (final review I1)."""
        return (self._segment_words_on_way() or self._final_due
                or (self._fixer is not None and self._fixer.in_flight > 0))

    def _on_quiet_region(self, frames: list[rtc.AudioFrame]) -> None:
        """A region of sound the VAD did not open a segment for: check it once, only when nothing else is on its way
        (no FINAL held, no segment open, no segment STT request or fix, no quiet check running)."""
        probe = self._segment_stt
        if (self._held or self._speech_open_at is not None or self._quiet_running
                or (probe is not None and probe.in_flight > 0) or self._fix_or_words_on_way()):
            return
        self._quiet_running = True
        if self._voice_tap is not None:  # the region's sound also goes to the voice sensor (never learns from it)
            self._voice_do("quiet_region", frames, None, time.monotonic())  # the tap works out the start, guarded
        self._spawn(self._quiet_check(frames, self._segment_epoch, self._agent_epoch))

    async def _quiet_check(self, frames: list[rtc.AudioFrame], epoch: int, agent_epoch: int) -> None:
        """Transcribe one region and deliver it when it is a trusted answer still current. The outcome (``ok``,
        ``empty``, ``unsure``, ``hallucination``, ``filler``, ``stale``, ``error``) is logged with counts, never words."""
        audio_s = sum(f.samples_per_channel / f.sample_rate for f in frames)
        t0 = time.monotonic()
        logger.info("quiet check: start (%.2f s audio)", audio_s)
        text, outcome = "", "error"
        try:
            result = await self._quiet_stt.transcribe(frames)
            text = result.text.strip()
            if not text:
                outcome = "empty"
            elif not result.trusted:
                outcome = "unsure"
            elif is_hallucination(text):
                outcome = "hallucination"
            elif is_unclear(text):  # only fillers ("à à"): more often noise than an answer (Claude chọn, m-ngan2 replay)
                outcome = "filler"
            elif (epoch != self._segment_epoch or agent_epoch != self._agent_epoch or self._held
                  or self._agent_speaking_now() or self._fix_or_words_on_way()):
                outcome = "stale"  # the world moved on while the request ran: the normal path owns it
            else:
                outcome = "ok"
        except Exception as exc:  # noqa: BLE001 - a failed request is no answer; the type only, no text
            logger.warning("quiet check request failed: %s", type(exc).__name__)
        finally:
            self._quiet_running = False
        logger.info("quiet check: %s after %d ms (%.2f s audio, %d chars)", outcome,
                    (time.monotonic() - t0) * 1000, audio_s, len(text))
        if outcome == "ok":
            self.deliver_turn(text)

    def _agent_speaking_now(self) -> bool:
        if self._agent_speaking is None:
            return False
        try:
            return bool(self._agent_speaking())
        except Exception:  # noqa: BLE001
            return False

    def _segment_words_on_way(self) -> bool:
        """A segment's words may still reach LiveKit: its request runs (dev dump included), or a result with words was
        returned that this stt_node has not held or dropped yet (channel, tee, fix). LiveKit's turn then lacks words
        the whole-turn run may have (live run g2: a FINAL can reach LiveKit just after its commit). Counting results,
        not only requests running, also covers the window after the request ends and before the FINAL is seen."""
        probe = self._segment_stt
        if probe is None:
            return self._final_due
        return probe.in_flight > 0 or probe.finals_out - self._results_base > self._finals_seen

    def _take_whole(self) -> tuple[WholeTurn | None, int]:
        """The turn was delivered: the whole turn if already done, STT and fix (never waits), and the number of the
        buffer it heard. Not used when that buffer may not be exactly the turn (``pending``, ``late_start``). The
        buffer is always reset: the next turn starts empty."""
        gen = self._turn_gen
        if self._turn_stt is None:
            return None, gen
        pending = self._segment_words_on_way()
        late = self._late_gen == gen
        try:
            whole = self._turn_stt.take()
        except Exception as exc:  # noqa: BLE001
            logger.warning("turn stt take failed: %s", type(exc).__name__)
            whole = None
            self._turn_stt_do("reset")
        self._new_buffer(pending)
        reason = "pending" if pending else "late_start" if late else None
        if whole is not None and reason is not None:
            logger.info("turn stt: whole not used (%s)", reason)
            whole = None
        if whole is None or not whole.text.strip():
            return None, gen
        return dataclasses.replace(whole, text=whole.text.strip()), gen

    @staticmethod
    def _buffer_mismatch(taken: list[_Held], in_buffer: int, gen: int) -> str | None:
        """Why buffer ``gen`` did not hear exactly LiveKit's turn, or None: a FINAL of the turn came from an earlier
        buffer (``other_turn``), or a FINAL of the buffer is not in the turn (``split``)."""
        if any(h.gen != gen for h in taken):
            return "other_turn"
        if len(taken) != in_buffer:
            return "split"
        return None

    @staticmethod
    def _whole_mismatch(text: str, whole: WholeTurn, taken: list[_Held], in_buffer: int, gen: int) -> str | None:
        """Why the whole-turn text cannot stand for this turn (a code for the log), or None. It must hear exactly
        LiveKit's turn: every FINAL of the turn from its buffer (``other_turn``: one came from an earlier buffer, whose
        audio it never had) and every FINAL of its buffer in the turn (``split``: one was stepped over, a turn LiveKit
        dropped, or is held for the next turn). Then the dual's guard, with no second request (Task 5, 20/11): its raw
        words against the raw words of those FINALs, the plain reference of the same audio (``guard_echo``: the prompt
        read back, ``guard_short`` / ``guard_long``: words lost or made up). The fixed words would skew the count (one
        "FastAPI" for three heard words). Plain code: nothing is awaited at the commit."""
        if not text.strip():
            return "empty_turn"  # LiveKit committed no words: no answer appears from the whole-turn run alone
        if is_hallucination(whole.raw):
            return "hallucination"
        mismatch = OrchestratorVoiceAgent._buffer_mismatch(taken, in_buffer, gen)
        if mismatch is not None:
            return mismatch
        plain = " ".join(h.seg.segment.raw if h.seg is not None else h.text for h in taken)
        broken = guard_reason(whole.raw, plain)
        return None if broken is None else f"guard_{broken}"

    def _deliver_whole(self, whole: WholeTurn, ref: str | None = None) -> Awaitable[None]:
        """The whole-turn words go on in place of LiveKit's, already fixed in the transcriber's run (nothing is awaited
        here). With the fixer the audit trail is ONE segment for the whole turn, only when something was replaced (as
        for the joined segments), and one counts line: ``asr fix turn: whole, N replaced, llm X, T ms`` (no ``asr fix:``
        line, which the live-session metrics count per segment)."""
        if self._fixer is None:
            return self._on_turn(whole.text, **_ref_kw(ref))
        fix = whole.fix
        asr = [fix.segment.model_dump(mode="json")] if fix is not None and fix.segment.replacements else None
        if fix is None:  # the fix broke (logged by the transcriber): the raw words
            logger.info("asr fix turn: whole, 0 replaced, llm error, 0 ms")
        else:
            logger.info("asr fix turn: whole, %d replaced, llm %s, %d ms", len(fix.segment.replacements), fix.llm,
                        fix.total_ms)
        return self._on_turn(whole.text, asr, **_ref_kw(ref))

    def _spawn(self, coro) -> None:  # noqa: ANN001
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ----- report STT (ReportTranscriber) -----

    def _report_ref(self, text: str, taken: list[_Held],
                    exact: bool) -> tuple[str | None, list[rtc.AudioFrame] | None]:
        """Report STT on: the ref of a turn that goes on (none for an empty one: no transcript line to revise) and the
        audio to send for it: its FINALs' segments, in order. None, with one line, when that audio may not be exactly
        the turn's words: ``no_finals`` (none of the FINALs held was taken, e.g. they expired), ``split`` (LiveKit's
        text is not an exact ordered run of the FINALs taken: it may hold words whose audio is not among them),
        ``no_audio`` (a FINAL has none kept), ``long`` (over ``MAX_REPORT_AUDIO_S``). A revision on the wrong turn is
        worse than the live text. Plain code: nothing is awaited at the commit."""
        if self._report_stt is None or not text.strip():
            return None, None
        ref = self._turn_refs.next()
        frames = [h.audio for h in taken]
        skip = ("no_finals" if not taken else "split" if not exact
                else "no_audio" if any(f is None for f in frames)
                else "long" if sum(f.samples_per_channel / f.sample_rate for f in frames) > MAX_REPORT_AUDIO_S
                else None)
        if skip is not None:
            logger.info("report stt: skipped (%s)", skip)
            return ref, None
        return ref, frames

    def _submit_soon(self, ref: str | None, frames: list[rtc.AudioFrame] | None) -> None:
        """After the turn's own task (spawned just before, so it runs first): submit the turn's audio."""
        if frames:
            asyncio.get_running_loop().call_soon(self._submit_report, ref, frames)

    def _submit_report(self, ref: str, frames: list[rtc.AudioFrame]) -> None:
        try:
            self._report_stt.submit(ref, frames)
        except Exception as exc:  # noqa: BLE001 - submit never raises; a bug must not reach the event loop
            logger.warning("report stt: skipped (%s)", type(exc).__name__)

    def _pop_audio(self, n: int, text: str) -> rtc.AudioFrame | None:
        """Report STT on: the audio the probe kept for its result ``n`` (the FINAL just seen, ``text`` as the STT
        returned it), or None. The result's text must be the FINAL's: else the numbering drifted and the audio may be
        another segment's, so none (the turn is then skipped ``no_audio``). A dict operation: nothing is awaited."""
        if self._report_stt is None or self._segment_stt is None:
            return None
        try:
            kept = self._segment_stt.pop_audio(n)
        except Exception as exc:  # noqa: BLE001 - a bug must never break the stt_node: the turn is then no_audio
            logger.warning("report stt: audio not taken (%s)", type(exc).__name__)
            return None
        if kept is None:
            return None
        frame, kept_text = kept
        if kept_text != text:
            logger.info("report stt: audio mismatch")  # no words in the log
            return None
        return frame

    @staticmethod
    def _report_lost(entries: list[_Held]) -> None:
        if entries:
            logger.warning("candidate text not delivered: %d segments, %d chars", len(entries),
                           sum(len(h.text) for h in entries))

    def _track_yielded(self, text: str, seg: _Seg | None, audio: rtc.AudioFrame | None = None) -> None:
        self._held.append(_Held(text, time.monotonic(), seg, self._end_gen, audio))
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

    def _take_held(self, text: str) -> tuple[list[_Held], bool]:
        """A turn was delivered: take its FINALs, and whether they are an exact ordered run of its words. The first
        run whose joined words equal the turn's text (ordered, whitespace-normalised: exact); a short follow-up that is
        merely contained in the text (``Dạ.``) is not part of it. Without such a run (a G2 commit text with interim
        words) the ones whose words are inside ``text`` (plain containment: not exact). FINALs before the match never
        reached a turn (stale) and are reported; the ones after it are newer than this turn and stay for the next. An
        empty turn takes nothing (LiveKit committed no words); a turn with no match drops and reports everything."""
        want = _norm(text)
        if not self._held or not want:
            return [], False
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
        return taken, run is not None

    def _busy_now(self) -> bool:
        """The candidate speaks (a segment is open, or the worker says so) or an STT request / fix is running."""
        if self._speech_open_at is not None and time.monotonic() - self._speech_open_at < _OPEN_SPEECH_MAX_S:
            return True
        if self._fixer is not None and self._fixer.in_flight > 0:
            return True
        if self._quiet_running:  # a quiet-check request is an STT request in flight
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
        self._reset_turn_buffer()  # LiveKit lost that turn: its audio must not join the next one
        self._notify_lost()

    def _notify_lost(self) -> None:
        """R4c: tell the driver the turn is lost. The driver's own read (``undelivered_finals``, inside its checks)
        can get here, so the hook runs on the next loop step, never inside that read."""
        if self._on_lost is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller): call it now
            self._call_hook(self._on_lost, "on_lost")
            return
        loop.call_soon(self._call_hook, self._on_lost, "on_lost")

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

        Whole-turn STT (only with a ``turn_stt``): every audio frame and each START / END also go to the transcriber.

        Quiet check (only with a ``quiet_stt``): every audio frame also goes to the QuietCheck, each START / END too.

        Voice tap (only with a ``voice_tap``): every audio frame, each START / END and each quiet-check region also go to
        the other_voice sensor's tap, which only copies references and never waits (the embedding runs in a thread).

        Report STT: each FINAL with words takes its segment's audio from the probe (its result number, read before
        anything is awaited); a kept FINAL carries it, a dropped one lets it go.
        """
        meter = SpeechMeter(on_empty=self._on_empty)

        def _log(line: str | None) -> None:
            if line is not None:
                logger.info(line)

        source = audio if self._turn_stt is None else self._feed_turn_stt(audio)
        if self._voice_tap is not None:  # the voice sensor's tap, next to the others
            source = self._feed_voice(source)
        if self._quiet is not None:  # the quiet check's tap, next to the whole-turn one
            source = self._feed_quiet(source)
        if self._segment_stt is not None:  # a new stream: results counted for an earlier one never come here
            self._results_base = self._segment_stt.finals_out - self._finals_seen
        try:
            async for ev in Agent.default.stt_node(self, source, model_settings):
                if not isinstance(ev, str):
                    if ev.type == stt.SpeechEventType.START_OF_SPEECH:
                        # StreamAdapter is sequential: the last segment's request is over; no FINAL came, it was empty
                        empty, self._final_due = self._final_due, False
                        if empty:
                            self._drop_uncommitted()
                        self._speech_open_at = self._activity_at = time.monotonic()
                        self._segment_epoch += 1
                        self._quiet_do("speech_started")
                        self._voice_do("speech_started", time.monotonic())
                        self._turn_stt_do("speech_started")
                        _log(meter.start())
                    elif ev.type == stt.SpeechEventType.END_OF_SPEECH:
                        self._speech_open_at, self._activity_at = None, time.monotonic()
                        self._end_gen, self._final_due = self._turn_gen, True
                        self._quiet_do("speech_ended")
                        self._voice_do("speech_ended", time.monotonic())
                        self._turn_stt_do("speech_ended")
                        _log(meter.end())
                text = ev if isinstance(ev, str) else (
                    ev.alternatives[0].text
                    if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives
                    else ""
                )
                audio = None
                if text:
                    _log(meter.final(len(text)))
                    # the probe numbers its results with words as StreamAdapter forwards them: this FINAL's is next
                    audio = self._pop_audio(self._results_base + self._finals_seen + 1, text)
                if text and is_hallucination(text):
                    logger.info("dropped a hallucinated STT transcript (%d chars)", len(text))
                    self._final_due = False  # it never reaches LiveKit
                    self._finals_seen += 1
                    self._drop_uncommitted()
                    self._call_hook(self._on_drop, "on_drop")
                    continue
                seg = None
                if text and self._fixer is not None:
                    ev, seg = await self._fix_final(ev, text)
                if text:  # what LiveKit now holds for its turn: the fixed words, or the raw ones
                    self._track_yielded(ev if isinstance(ev, str) else ev.alternatives[0].text, seg, audio)
                    self._final_due = False  # held from here: deliver_turn sees it (not before: still being fixed)
                    self._finals_seen += 1
                if text and self._on_text is not None:
                    try:
                        self._on_text()
                    except Exception:  # noqa: BLE001 - a hook must never break the stt_node
                        logger.warning("on_text hook failed", exc_info=True)
                yield ev
        finally:
            # the stream ended: no segment is open any more and no FINAL will come. The whole-turn buffer stays: a new
            # stt_node goes on with the same LiveKit turn, and the session close resets it (``clear_undelivered``)
            self._speech_open_at, self._final_due = None, False
            self._quiet_do("speech_ended")  # no segment is open: the quiet check must not stay shut for the next stream
            self._voice_do("speech_ended", time.monotonic())  # an open voice segment ends with its stream
            _log(meter.close())

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:  # noqa: ANN001
        whole, gen = self._take_whole()
        self.deliver_turn(new_message.text_content or "", whole, whole_gen=gen)

    def deliver_turn(self, text: str, whole: WholeTurn | None = None, *, whole_gen: int | None = None) -> None:
        """Hand one finished turn on: ``whole`` (the whole-turn text, from buffer ``whole_gen``, default the current
        one) in place of LiveKit's ``text`` when it heard exactly this turn; else the whole-turn hallucination filter,
        then ``on_turn``, as without it. The FINALs are taken by LiveKit's text either way. With the report STT the
        turn gets a ref, and the audio of its FINALs goes to AssemblyAI after the turn (see ``_report_ref``)."""
        gen = self._turn_gen if whole_gen is None else whole_gen
        in_buffer = sum(1 for h in self._held if h.gen == gen)  # FINALs whose audio the whole-turn run had
        # first: a dropped turn must not leave its FINALs (and their fixer records) for the next one
        taken, exact = self._take_held(text)
        segs = [h.seg for h in taken if h.seg is not None]
        if whole is not None:
            reason = self._whole_mismatch(text, whole, taken, in_buffer, gen)
            if reason is None:
                ref, frames = self._report_ref(text, taken, exact)
                self._spawn(self._deliver_whole(whole, ref))
                self._submit_soon(ref, frames)
                return
            # a broken whole-turn text is a fallback like a late one; a turn it did not hear exactly is "not used"
            logger.info("turn stt: fallback (%s)" if reason.startswith("guard_") else "turn stt: whole not used (%s)",
                        reason)
        if is_hallucination(text):  # R1 lớp C: lọt qua stt_node (turn ghép) thì chặn ở đây
            logger.info("dropped a hallucinated turn (%d chars)", len(text))
            self._call_hook(self._on_drop_turn, "on_drop_turn")
            return
        ref, frames = self._report_ref(text, taken, exact)
        if self._fixer is None:
            coro = self._on_turn(text, **_ref_kw(ref))
        else:
            # the audit trail goes along only when something was replaced (every segment then, in order)
            asr = [s.segment.model_dump(mode="json") for s in segs] if any(
                s.segment.replacements for s in segs) else None
            ms = segs[-1].total_ms if segs else 0  # the last segment's fix time (Task 13 reads this line)
            logger.info("asr fix turn: %d segments, last %d ms", len(segs), ms)
            coro = self._on_turn(text, asr, **_ref_kw(ref))
        self._spawn(coro)
        self._submit_soon(ref, frames)


def _build_orchestrator_session(config: SessionConfig) -> AgentSession:
    """STT + TTS + VAD only: the words come from the Orchestrator, so no llm, no MCP. The segment STT is the plain one,
    no prompt (measured 20/11: a prompt on short fragments makes them up); the vocabulary goes to the whole-turn STT."""
    return AgentSession(
        stt=ProbedSTT(build_stt(settings, config.language), dump_dir=settings.stt_audio_dump_dir or None),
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
