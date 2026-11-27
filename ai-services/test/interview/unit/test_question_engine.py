"""Behavior tests for the per-question pacing engine (design doc F4).

Code owns the clock, not the LLM — time is injected so these run instantly
and deterministically, no real sleeping (same idiom as test_pacing.py).
"""

from app.agents.interview.domain.plan_models import PlanPhase, PlanQuestion
from app.agents.interview.domain.question_engine import (
    EngineActionKind,
    QuestionEngine,
    QuestionStatus,
    REPROMPT_LINES,
    SKIP_LINES,
    WRAP_UP_INSTRUCTIONS,
    is_garbage,
)


class FakeClock:
    """Controllable monotonic clock in seconds."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _phases() -> list[PlanPhase]:
    """Every phase kind: only quiz/qa questions may be paced."""
    return [
        PlanPhase(
            id="phase-1",
            kind="intro",
            title="Intro",
            questions=[PlanQuestion(id="intro-1", text="Introduce yourself.")],
        ),
        PlanPhase(
            id="phase-2",
            kind="quiz",
            title="Knowledge checks",
            questions=[
                PlanQuestion(id="quiz-1", text="What is data leakage?"),
                PlanQuestion(id="quiz-2", text="Precision versus recall?"),
            ],
        ),
        PlanPhase(
            id="phase-3",
            kind="qa",
            title="Core competency Q&A",
            questions=[
                PlanQuestion(id="qa-1", text="How do you frame churn as a model?")
            ],
        ),
        PlanPhase(
            id="phase-4",
            kind="coding",
            title="Coding",
            questions=[PlanQuestion(id="coding-1", text="Implement a queue.")],
        ),
        PlanPhase(
            id="phase-5",
            kind="wrapup",
            title="Wrap-up",
            questions=[PlanQuestion(id="wrapup-1", text="Any questions?")],
        ),
    ]


def _engine(**kwargs) -> tuple[QuestionEngine, FakeClock]:
    fake = FakeClock()
    defaults = dict(
        phases=_phases(),
        per_question_silence_sec=7,
        question_reprompt_max=1,
        question_babble_min_words=2,
        language="en",
        now=fake,
    )
    defaults.update(kwargs)
    return QuestionEngine(**defaults), fake


# ----------------------------------------------------------------- is_garbage


def test_is_garbage_table():
    """Conservative classifier: only empty / sub-min-word / filler-only turns."""
    # Empty and whitespace-only.
    assert is_garbage("") is True
    assert is_garbage("   ...   ") is True
    # Fewer than 2 alphanumeric words (default min_words=2).
    assert is_garbage("okay") is True
    assert is_garbage("ừm") is True
    # Filler-only turns, en and vi.
    assert is_garbage("uh um") is True
    assert is_garbage("ừ ừm ạ") is True
    # Real answers — including short and Vietnamese ones (conservative).
    assert is_garbage("Yes, cross-validation") is False
    assert is_garbage("Được thôi, em xin trả lời") is False
    assert is_garbage("uh, I would split by time") is False
    # Higher min_words raises the bar.
    assert is_garbage("Yes I do", min_words=4) is True


# ------------------------------------------------------------ paced set scope


def test_only_quiz_and_qa_questions_are_paced():
    engine, _ = _engine()

    # quiz-1, quiz-2, qa-1 — intro/coding/wrapup questions excluded.
    assert engine.question_count() == 3


def test_v1_plan_without_phases_is_immediately_exhausted():
    engine, _ = _engine(phases=None)

    assert engine.question_count() == 0
    assert engine.is_exhausted() is True
    assert engine.current() is None
    assert engine.begin().kind is EngineActionKind.NONE


def test_begin_asks_first_paced_question_with_phase_context():
    engine, _ = _engine()

    action = engine.begin()

    assert action.kind is EngineActionKind.ASK
    assert action.speak is None
    current = action.current
    assert current is not None
    assert current.question.id == "quiz-1"
    assert current.phase_id == "phase-2"
    assert current.phase_kind == "quiz"
    assert current.phase_title == "Knowledge checks"
    assert current.index == 1
    assert current.total == 3


# ------------------------------------------------------- silence: ask -> skip


def test_check_before_playout_done_is_noop():
    engine, clock = _engine()

    engine.begin()
    # Still ASKED (TTS playout running): the silence clock must not start at
    # say-time, or the playout itself would eat the silence budget.
    clock.advance(30)
    assert engine.check().kind is EngineActionKind.NONE


def test_silence_leads_to_reprompt_then_skip_and_advance():
    engine, clock = _engine()

    engine.begin()
    engine.playout_done()
    # 6.9s < 7s threshold: keep waiting.
    clock.advance(6.9)
    assert engine.check().kind is EngineActionKind.NONE
    # 7s silence -> the one re-prompt.
    clock.advance(0.1)
    action = engine.check()
    assert action.kind is EngineActionKind.REPROMPT
    assert action.speak == REPROMPT_LINES["en"]
    engine.playout_done()
    # Another full silence after the re-prompt -> skip + advance + next ask.
    clock.advance(7)
    action = engine.check()
    assert action.kind is EngineActionKind.ADVANCE
    assert action.speak == SKIP_LINES["en"]
    current = action.current
    assert current is not None
    assert current.question.id == "quiz-2"
    assert current.index == 2


def test_reprompt_budget_resets_per_question():
    engine, clock = _engine()

    # Question 1: silence -> skip (reprompt budget spent within the question).
    engine.begin()
    engine.playout_done()
    clock.advance(7)
    assert engine.check().kind is EngineActionKind.REPROMPT
    engine.playout_done()
    clock.advance(7)
    assert engine.check().kind is EngineActionKind.ADVANCE
    # Question 2: the re-prompt is available again.
    engine.playout_done()
    clock.advance(7)
    assert engine.check().kind is EngineActionKind.REPROMPT


# ------------------------------------------------------------- candidate turns


def test_real_answer_advances_to_next_question():
    engine, clock = _engine()

    engine.begin()
    engine.playout_done()
    clock.advance(3)
    action = engine.note_answer("I would hold out a time-based test set.")

    assert action.kind is EngineActionKind.ASK
    current = action.current
    assert current is not None
    assert current.question.id == "quiz-2"


def test_babble_keeps_silence_clock_running():
    engine, clock = _engine()

    engine.begin()
    engine.playout_done()
    clock.advance(5)
    # Babble must NOT reset the silence clock or advance the question.
    assert engine.note_answer("uh um").kind is EngineActionKind.NONE
    clock.advance(2)
    action = engine.check()
    # 5s + 2s = 7s since playout done -> re-prompt still fires.
    assert action.kind is EngineActionKind.REPROMPT
    assert engine.current() is not None
    assert engine.current().question.id == "quiz-1"  # type: ignore[union-attr]


def test_answer_barges_in_while_asked():
    engine, clock = _engine()

    engine.begin()
    # Candidate answers before the question's TTS playout finishes.
    clock.advance(1)
    action = engine.note_answer("Leakage is training on future data.")

    assert action.kind is EngineActionKind.ASK
    current = action.current
    assert current is not None
    assert current.question.id == "quiz-2"


def test_answer_barges_in_while_reprompted():
    engine, clock = _engine()

    engine.begin()
    engine.playout_done()
    clock.advance(7)
    assert engine.check().kind is EngineActionKind.REPROMPT
    engine.playout_done()
    clock.advance(1)
    action = engine.note_answer("Sorry — validation data touched training.")

    assert action.kind is EngineActionKind.ASK
    current = action.current
    assert current is not None
    assert current.question.id == "quiz-2"


# ------------------------------------------------------------------- skipping


def test_force_skip_at_last_question_reports_exhaustion():
    engine, _ = _engine(phases=_phases())

    # Walk to the last paced question (qa-1) by answering the first two.
    engine.begin()
    engine.note_answer("first answer")
    engine.note_answer("second answer")
    assert engine.current() is not None
    assert engine.current().question.id == "qa-1"  # type: ignore[union-attr]

    action = engine.force_skip()

    assert action.kind is EngineActionKind.EXHAUSTED
    assert action.speak == SKIP_LINES["en"]
    assert action.instruction == WRAP_UP_INSTRUCTIONS["en"]
    assert engine.is_exhausted() is True
    assert engine.current() is None


def test_silence_skip_at_last_question_reports_exhaustion():
    engine, clock = _engine()

    engine.begin()
    engine.note_answer("first answer")
    engine.note_answer("second answer")
    engine.playout_done()
    clock.advance(7)
    assert engine.check().kind is EngineActionKind.REPROMPT
    engine.playout_done()
    clock.advance(7)

    action = engine.check()

    assert action.kind is EngineActionKind.EXHAUSTED
    assert action.speak == SKIP_LINES["en"]
    assert action.instruction == WRAP_UP_INSTRUCTIONS["en"]
    assert engine.is_exhausted() is True


def test_actions_after_exhaustion_are_none():
    engine, clock = _engine(phases=None)

    assert engine.note_answer("hello").kind is EngineActionKind.NONE
    assert engine.force_skip().kind is EngineActionKind.NONE
    clock.advance(60)
    assert engine.check().kind is EngineActionKind.NONE


# --------------------------------------------------------- pause during waits


def test_pause_freezes_the_silence_clock():
    engine, clock = _engine()

    engine.begin()
    engine.playout_done()
    clock.advance(3)
    engine.pause()
    clock.advance(120)  # paused: no silence accrues
    assert engine.check().kind is EngineActionKind.NONE
    engine.resume()
    clock.advance(4)
    # 3s + 4s active = 7s silence -> re-prompt.
    action = engine.check()
    assert action.kind is EngineActionKind.REPROMPT


# ------------------------------------------------------------------- language


def test_vietnamese_lines_when_language_vi():
    engine, clock = _engine(language="vi")

    engine.begin()
    engine.playout_done()
    clock.advance(7)

    action = engine.check()

    assert action.kind is EngineActionKind.REPROMPT
    assert action.speak == REPROMPT_LINES["vi"]


def test_unknown_language_falls_back_to_english():
    engine, clock = _engine(language="fr")

    engine.begin()
    engine.playout_done()
    clock.advance(7)

    action = engine.check()

    # fr is not a spoken-lines language: the en lines apply.
    assert action.kind is EngineActionKind.REPROMPT
    assert action.speak == REPROMPT_LINES["en"]


# --------------------------------------------------------- state observation


def _single_question_phases() -> list[PlanPhase]:
    return [
        PlanPhase(
            id="phase-2",
            kind="quiz",
            title="Knowledge checks",
            questions=[PlanQuestion(id="quiz-1", text="What is data leakage?")],
        )
    ]


def test_status_transitions_asked_awaiting_answered():
    # ANSWERED is per-question terminal: it persists only on the last
    # question (mid-queue the engine advances straight to ASKED).
    engine, _ = _engine(phases=_single_question_phases())

    engine.begin()
    assert engine._status is QuestionStatus.ASKED
    engine.playout_done()
    assert engine._status is QuestionStatus.AWAITING
    engine.note_answer("hold out a time-based test set")
    assert engine._status is QuestionStatus.ANSWERED
    assert engine.is_exhausted() is True


def test_status_transitions_reprompted_skipped():
    engine, clock = _engine(phases=_single_question_phases())

    engine.begin()
    assert engine._status is QuestionStatus.ASKED
    engine.playout_done()
    assert engine._status is QuestionStatus.AWAITING
    clock.advance(7)
    engine.check()
    assert engine._status is QuestionStatus.REPROMPTED
    engine.playout_done()
    assert engine._status is QuestionStatus.AWAITING
    clock.advance(7)
    engine.check()
    assert engine._status is QuestionStatus.SKIPPED
    assert engine.is_exhausted() is True


# ----------------------------------------------------------- HR live questions


def test_hr_question_goes_to_the_end_of_its_phase():
    engine, _ = _engine()
    engine.begin()  # quiz-1 under way
    hr = PlanQuestion(id="hr-1", text="How would you detect leakage?")
    assert engine.add_question("phase-2", hr) is None
    assert engine.question_count() == 4
    assert engine.current().question.id == "quiz-1"  # never displaces the question under way
    order = []
    while not engine.is_exhausted():
        order.append(engine.current().question.id)
        engine.note_answer("A real answer to it.")
    assert order == ["quiz-1", "quiz-2", "hr-1", "qa-1"]


def test_hr_question_for_an_upcoming_phase_is_accepted():
    engine, _ = _engine()
    engine.begin()
    assert engine.phase_state("phase-3") == "upcoming"
    assert engine.add_question("phase-3", PlanQuestion(id="hr-1", text="Why this team?")) is None
    assert engine.phase_state("phase-2") == "current"


def test_hr_question_for_a_finished_or_unpaced_phase_is_refused():
    engine, _ = _engine()
    engine.begin()
    engine.note_answer("A real answer one.")
    engine.note_answer("A real answer two.")  # quiz over, qa-1 under way
    assert engine.phase_state("phase-2") == "done"
    assert engine.add_question("phase-2", PlanQuestion(id="hr-1", text="Late?")) == "this part is already over"
    assert engine.add_question("phase-4", PlanQuestion(id="hr-2", text="Code?")).startswith("this part does not")
    assert engine.phase_state("phase-4") is None


def test_hr_question_duplicates_are_refused():
    engine, _ = _engine()
    engine.begin()
    assert engine.add_question("phase-3", PlanQuestion(id="hr-1", text="how do you FRAME churn as a model?")) \
        == "this question is already in the question set"
    assert engine.add_question("phase-3", PlanQuestion(id="quiz-1", text="Other?")) == "question 'quiz-1' is already queued"
