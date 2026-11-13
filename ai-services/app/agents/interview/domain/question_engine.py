"""Per-question pacing engine (design doc F4 / P10).

The LiveKit worker speaks each planned question verbatim (``session.say`` —
no LLM latency for question text); this engine owns the per-question silence
clock and decides re-prompt / skip / advance. *Code owns the clock, not the
LLM*: the LLM only reacts inside a question, and only candidate input or a
timeout ever advances the state machine.

Pure module — no I/O, no LiveKit, no LLM. Time is injected via ``now`` (same
idiom as ``PacingClock``) so units run instantly and deterministically.

Lifecycle per paced question (kinds ``quiz``/``qa`` only)::

    begin() ──> ASKED ──playout_done()──> AWAITING ─┬─note_answer(real)──> ANSWERED ─┐
                    │                              │                                 │ advance
                    │                              ├─check() silence ─> REPROMPTED   │
                    │                              │   (once; playout_done()        │
                    │                              │    back to AWAITING)           │
                    │                              │                                 │
                    └──────────────────────────────┴─check() again / force_skip()   │
                                                     ──> SKIPPED ────────────────────┘

Babble (empty / too few alphanumeric words / filler-only) is treated as
silence: it never resets the clock and never advances. The classifier is
deliberately conservative — Vietnamese STT is weakness-prone, so anything
with substance counts as a real answer and only clearly empty or filler-only
turns are ignored.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic

from app.agents.interview.domain.plan_models import PlanPhase, PlanQuestion

#: Phase kinds the engine paces. Intro/wrapup stay LLM-led; coding is the
#: assignment (the LLM keeps its ``switch_mode`` tool for it).
PACED_KINDS = ("quiz", "qa")

# Pre-written spoken lines (F4: no LLM for re-prompts or skips).
REPROMPT_LINES = {
    "en": (
        "Are you still there? Take your time — I can repeat the question "
        "if that helps."
    ),
    "vi": (
        "Bạn vẫn ở đó chứ? Không cần vội — nếu bạn muốn tôi có thể đọc lại "
        "câu hỏi."
    ),
}
SKIP_LINES = {
    "en": "Let's move on — we can come back to this one later if time allows.",
    "vi": "Mình chuyển sang câu hỏi tiếp theo nhé — nếu còn thời gian ta sẽ quay lại sau.",
}
# Injected as an LLM instruction when the last paced question is done (the
# wrap-up itself stays LLM-led).
WRAP_UP_INSTRUCTIONS = {
    "en": (
        "All planned questions are covered or skipped — move to the "
        "assignment or close the interview per your rules."
    ),
    "vi": (
        "Tất cả câu hỏi trong kế hoạch đã được trả lời hoặc bỏ qua — chuyển "
        "sang phần bài tập hoặc kết thúc buổi phỏng vấn theo quy tắc của bạn."
    ),
}

# Filler-only tokens (lowercase) ignored as babble when they are ALL a turn
# contains. Kept small on purpose: an unknown token counts as substance.
_FILLERS = frozenset(
    {
        "uh", "um", "uhm", "uhmm", "hmm", "hm", "er", "ah", "oh", "huh",
        "ừ", "ừm", "ừạ", "ơ", "ờ", "ơr", "giờ", "nhỉ", "nhẽ", "ạ",
    }
)


class QuestionStatus(str, Enum):
    """State of the current paced question."""

    ASKED = "asked"            # spoken; TTS playout may still be running
    AWAITING = "awaiting"      # playout done; silence clock running
    REPROMPTED = "reprompted"  # the one re-prompt spoken; playout may run
    ANSWERED = "answered"      # candidate gave a real answer (terminal)
    SKIPPED = "skipped"        # silence/force skip (terminal)


class EngineActionKind(str, Enum):
    """What the worker should do with an :class:`EngineAction`."""

    ASK = "ask"        # speak ``current.question.text`` verbatim
    REPROMPT = "reprompt"  # speak ``speak`` once, keep waiting
    ADVANCE = "advance"    # speak ``speak`` (skip line, if set), then ask ``current``
    EXHAUSTED = "exhausted"  # speak ``speak`` (if set), inject ``instruction``
    NONE = "none"      # nothing to do


@dataclass(frozen=True)
class CurrentQuestion:
    """The paced question under way, with its phase context."""

    phase_id: str
    phase_kind: str
    phase_title: str
    question: PlanQuestion
    index: int  # 1-based within the paced set
    total: int


@dataclass(frozen=True)
class EngineAction:
    """One decision from the engine.

    ``speak`` lines are pre-written (never LLM-generated). ``instruction``
    is injected into the LLM (exhaustion wrap-up). ``current`` carries the
    next question to ask for ASK/ADVANCE.
    """

    kind: EngineActionKind
    speak: str | None = None
    current: CurrentQuestion | None = None
    instruction: str | None = None


def is_garbage(text: str, min_words: int = 2) -> bool:
    """Conservative babble classifier (vi-STT-weakness aware).

    A turn is babble when it is empty, has fewer than ``min_words``
    alphanumeric words, or is filler-only. Anything else — including short
    but content-bearing replies — is a REAL answer: when in doubt, never
    skip on substance.
    """
    tokens = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    if len(tokens) < min_words:
        return True
    return all(token.lower() in _FILLERS for token in tokens)


class QuestionEngine:
    """Strict per-question pacing over a plan's ``quiz``/``qa`` questions.

    Constructed per session (only when ``question_engine_enabled`` is on and
    the plan has paced questions — the caller's gate); the worker then drives
    it: ``begin``/``playout_done`` around each ``session.say``, candidate
    turns into ``note_answer``, and the 1s loop probes ``check``.
    """

    def __init__(
        self,
        phases: list[PlanPhase] | None,
        *,
        per_question_silence_sec: int = 7,
        question_reprompt_max: int = 1,
        question_babble_min_words: int = 2,
        language: str = "en",
        now: Callable[[], float] = monotonic,
    ) -> None:
        # v1 plans carry no phases[] — treat them as immediately exhausted
        # (the caller gates on question_count() before activating anyway).
        self._items: list[tuple[PlanPhase, PlanQuestion]] = [
            (phase, question)
            for phase in (phases or [])
            if phase.kind in PACED_KINDS
            for question in phase.questions
        ]
        self._total = len(self._items)
        self._cursor = 0  # index of the current question
        self._status: QuestionStatus | None = None  # unset until begin()
        self._reprompts_used = 0
        self._silence_sec = per_question_silence_sec
        self._reprompt_max = question_reprompt_max
        self._babble_min_words = question_babble_min_words
        self._lang = language if language in REPROMPT_LINES else "en"
        self._last_event: float | None = None  # clock time silence counts from
        self._now = now
        self._paused_total = 0.0
        self._paused_at: float | None = None

    # ------------------------------------------------------------------ queries

    def question_count(self) -> int:
        """Number of paced questions (0 → the engine has nothing to run)."""
        return self._total

    def is_exhausted(self) -> bool:
        """True once every paced question is ANSWERED or SKIPPED."""
        return self._cursor >= self._total

    def current(self) -> CurrentQuestion | None:
        """The paced question under way (None before begin / after exhaust)."""
        if self.is_exhausted():
            return None
        phase, question = self._items[self._cursor]
        return CurrentQuestion(
            phase_id=phase.id,
            phase_kind=phase.kind,
            phase_title=phase.title,
            question=question,
            index=self._cursor + 1,
            total=self._total,
        )

    # ------------------------------------------------------- HR live questions

    def add_question(self, phase_id: str, question: PlanQuestion) -> str | None:
        """Queue an HR observer's question at the END of a paced phase.

        Allowed while the phase is running or still to come (its last
        question is at or after the cursor); the question under way is never
        displaced. Returns ``None`` when queued, else why it was refused.
        """
        positions = [
            i for i, (phase, _) in enumerate(self._items) if phase.id == phase_id
        ]
        if not positions:
            return "this part does not take questions (only quiz and Q&A parts do)"
        if self.is_exhausted() or positions[-1] < self._cursor:
            return "this part is already over"
        key = " ".join(question.text.casefold().split())
        if any(" ".join(q.text.casefold().split()) == key for _, q in self._items):
            return "this question is already in the question set"
        if any(q.id == question.id for _, q in self._items):
            return f"question {question.id!r} is already queued"
        phase = self._items[positions[-1]][0]
        self._items.insert(positions[-1] + 1, (phase, question))
        self._total = len(self._items)
        return None

    def phase_state(self, phase_id: str) -> str | None:
        """``done`` / ``current`` / ``upcoming`` for a paced phase, else None."""
        positions = [
            i for i, (phase, _) in enumerate(self._items) if phase.id == phase_id
        ]
        if not positions:
            return None
        if self.is_exhausted() or positions[-1] < self._cursor:
            return "done"
        return "current" if positions[0] <= self._cursor else "upcoming"

    # --------------------------------------------------------------- lifecycle

    def begin(self) -> EngineAction:
        """Ask the first paced question (call when the engine activates)."""
        if self.is_exhausted():
            return EngineAction(kind=EngineActionKind.NONE)
        return self._ask_current(preamble=None)

    def playout_done(self) -> None:
        """TTS playout of the ask / re-prompt finished.

        The silence clock starts here, not at ``session.say`` time —
        otherwise the TTS playout itself would eat the silence budget.
        """
        if self._status in (QuestionStatus.ASKED, QuestionStatus.REPROMPTED):
            self._status = QuestionStatus.AWAITING
            self._last_event = self._clock_now()

    def note_answer(self, text: str) -> EngineAction:
        """A candidate turn arrived.

        Babble keeps the silence clock running (returns NONE); a real answer
        marks the question ANSWERED and advances to the next one.
        """
        if self._status not in (
            QuestionStatus.ASKED,
            QuestionStatus.AWAITING,
            QuestionStatus.REPROMPTED,
        ):
            return EngineAction(kind=EngineActionKind.NONE)
        if is_garbage(text, min_words=self._babble_min_words):
            return EngineAction(kind=EngineActionKind.NONE)
        self._status = QuestionStatus.ANSWERED
        return self._advance(preamble=None)

    def check(self) -> EngineAction:
        """Probe from the 1s pacing loop.

        Silence past the threshold → the one re-prompt, then skip + advance.
        Returns NONE unless the candidate has been silent long enough.
        """
        if self._status != QuestionStatus.AWAITING:
            return EngineAction(kind=EngineActionKind.NONE)
        if self._silence() < self._silence_sec:
            return EngineAction(kind=EngineActionKind.NONE)
        if self._reprompts_used < self._reprompt_max:
            self._reprompts_used += 1
            self._status = QuestionStatus.REPROMPTED
            self._last_event = None  # clock restarts at playout_done()
            return EngineAction(
                kind=EngineActionKind.REPROMPT,
                speak=REPROMPT_LINES[self._lang],
                current=self.current(),
            )
        return self.force_skip()

    def force_skip(self) -> EngineAction:
        """Skip the current question now (HR control / auto-skip share this)."""
        if self._status is None or self.is_exhausted():
            return EngineAction(kind=EngineActionKind.NONE)
        self._status = QuestionStatus.SKIPPED
        return self._advance(preamble=SKIP_LINES[self._lang])

    # ------------------------------------------------- pause (HR speak-as / coding mode)

    def pause(self) -> None:
        """Stop the silence clock (HR speak-as line, coding mode)."""
        if self._paused_at is None:
            self._paused_at = self._now()

    def resume(self) -> None:
        if self._paused_at is not None:
            self._paused_total += self._now() - self._paused_at
            self._paused_at = None

    # ----------------------------------------------------------------- helpers

    def _clock_now(self) -> float:
        """Active time, excluding paused intervals (PacingClock idiom)."""
        raw = self._now()
        paused = self._paused_total
        if self._paused_at is not None:
            paused += raw - self._paused_at
        return raw - paused

    def _silence(self) -> float:
        if self._last_event is None:
            return 0.0
        return self._clock_now() - self._last_event

    def _advance(self, preamble: str | None) -> EngineAction:
        """Move past the current question; ask the next or report exhaustion."""
        self._cursor += 1
        self._reprompts_used = 0
        self._last_event = None
        if self.is_exhausted():
            return EngineAction(
                kind=EngineActionKind.EXHAUSTED,
                speak=preamble,
                instruction=WRAP_UP_INSTRUCTIONS[self._lang],
            )
        return self._ask_current(preamble=preamble)

    def _ask_current(self, preamble: str | None) -> EngineAction:
        self._status = QuestionStatus.ASKED
        self._last_event = None  # clock starts at playout_done()
        if preamble is None:
            return EngineAction(
                kind=EngineActionKind.ASK,
                current=self.current(),
            )
        return EngineAction(
            kind=EngineActionKind.ADVANCE,
            speak=preamble,
            current=self.current(),
        )
