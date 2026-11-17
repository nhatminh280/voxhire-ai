"""Legacy voice path: the question-engine driver that speaks the planned questions through the live session."""

import asyncio
import json
import logging
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from livekit.agents import AgentSession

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
from app.agents.interview.room.publish import (
    _ui_room_publish,
    _ui_publish_to,
    _sender_is_server,
)
from app.agents.interview.room.wiring import _TurnTags

logger = logging.getLogger("interview-agent")


MAX_HR_LIVE_QUESTIONS = 5  # per session, same cap as the Orchestrator's


# Spoken engine lines (P10b): re-prompt and skip lines per language, edited
# like the intro data without touching code. The question text itself
# comes from the plan; these only cover the engine's own interjections. The
# engine's built-in constants act as fallback when a language is missing.
_REPROMPT_DATA_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "sample-reprompt.json"
)
with _REPROMPT_DATA_PATH.open(encoding="utf-8") as _fh:
    _REPROMPT_DATA = json.load(_fh)


def _engine_line(bucket: dict, lang: str, fallback: dict) -> str:
    """Pick a spoken engine line: file bucket first, engine constants behind."""
    lines = bucket.get(lang) or [fallback[lang]]
    return random.choice(lines)


class QuestionEngineDriver:
    """Drives the question engine against the live session (design doc F4).

    Speaks each planned question verbatim via ``session.say`` (single-flight,
    playout-serialized so speech calls never stack), tags engine turns in the
    transcript, broadcasts ``ui:phase_changed`` to the room, and freezes the
    engine during the coding phase and HR speak-as lines. The LLM only reacts inside a question: the next question is
    asked only after that reaction has finished playing (assistant items fire
    post-playout, so the speech pipeline is idle when the next ask starts).
    """

    def __init__(
        self,
        session: AgentSession,
        engine: QuestionEngine,
        closed: asyncio.Event,
        language: str = "en",
        *,
        reaction_timeout: float = 10.0,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session = session
        self._engine = engine
        self._closed = closed
        self._lang = (
            "vi" if str(language or "").lower().startswith("vi") else "en"
        )
        self._reaction_timeout = reaction_timeout
        self._now = now
        self._room: Any = None  # set by wire_room()
        self._mode = "interview"  # tracks ui:switch_mode broadcasts
        # hr:say pauses (P12 review): a spoken HR line freezes the pacing
        # loop (silence clock + stale-recovery) so no engine action fires
        # underneath it — but it must NOT block turn
        # intake, or the spoken line itself could never land as a turn.
        self._say_pauses = 0
        self._pending: EngineAction | None = None
        self._pending_since = 0.0
        # Who parked the pending action (P12): None (an answer advanced the
        # engine) or "hr" (the observer's skip waits for the safe boundary).
        self._pending_by: str | None = None
        # Single-flight guard: never run two engine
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
        if self._pending is not None:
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
        if self._say_pauses:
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

    def _apply_pause(self) -> None:
        """One arbitration point — the engine has a single pause flag, so the
        driver owns the bookkeeping for the pause sources (hr:say and code
        mode) and only touches the engine when the aggregate state flips."""
        if self._say_pauses or self._mode != "interview":
            self._engine.pause()
        else:
            self._engine.resume()

    def say_pause(self) -> None:
        """Freeze the pacing loop while an HR speak-as line plays (P12).

        Turn intake stays open (the spoken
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
        if self._mode != "interview":
            logger.info("hr skip ignored: engine paused (code mode)")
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
        session, engine, closed, config.language, now=now
    )
