"""Behavior tests for TranscriptLog.

In-domain transcript buffer. Records turns in order, validates roles, and
supports incremental flushing (so the worker can stream turns to the backend
and stay idempotent across retries / crashes).
"""

import pytest

from app.agents.interview.domain.transcript_log import TranscriptLog


def test_append_and_read_turns_in_order():
    log = TranscriptLog()
    log.append("agent", "Welcome, shall we begin?", ts=1.0)
    log.append("candidate", "Yes, ready.", ts=2.0)

    turns = log.turns()

    assert [(t.role, t.content) for t in turns] == [
        ("agent", "Welcome, shall we begin?"),
        ("candidate", "Yes, ready."),
    ]


def test_rejects_unknown_role():
    log = TranscriptLog()

    with pytest.raises(ValueError):
        log.append("system", "nope", ts=1.0)


def test_append_accepts_hr_role_untagged():
    """P14 tier 2: the sidecar lands the HR observer's spoken turns as role
    'hr' — a first-class role, always untagged (no engine question tags)."""
    log = TranscriptLog()
    log.append("hr", "Let's move on to the coding part.", ts=1.0)

    (turn,) = log.turns()

    assert turn.role == "hr"
    assert turn.content == "Let's move on to the coding part."
    assert turn.kind is None
    assert turn.phase_id is None
    assert turn.question_id is None


def test_incremental_flush_tracks_pending():
    log = TranscriptLog()
    log.append("agent", "q1", ts=1.0)
    log.append("candidate", "a1", ts=2.0)
    log.append("agent", "q2", ts=3.0)

    # Three unflushed turns.
    assert [t.content for t in log.pending()] == ["q1", "a1", "q2"]

    log.mark_flushed(2)         # backend accepted the first two
    assert [t.content for t in log.pending()] == ["q2"]

    log.append("candidate", "a2", ts=4.0)
    assert [t.content for t in log.pending()] == ["q2", "a2"]


def test_append_with_engine_tags_round_trips():
    log = TranscriptLog()
    log.append(
        "agent",
        "What is data leakage?",
        ts=1.0,
        phase_id="phase-2",
        question_id="quiz-1",
        kind="ask",
    )
    log.append(
        "candidate",
        "It is target information sneaking into features.",
        ts=2.0,
        phase_id="phase-2",
        question_id="quiz-1",
        kind="answer",
    )

    ask, answer = log.turns()

    assert (ask.phase_id, ask.question_id, ask.kind) == (
        "phase-2", "quiz-1", "ask",
    )
    assert (answer.phase_id, answer.question_id, answer.kind) == (
        "phase-2", "quiz-1", "answer",
    )


def test_append_without_tags_defaults_none():
    log = TranscriptLog()
    log.append("agent", "Welcome.", ts=1.0)

    (turn,) = log.turns()

    assert turn.phase_id is None
    assert turn.question_id is None
    assert turn.kind is None


def test_append_rejects_unknown_kind():
    log = TranscriptLog()

    with pytest.raises(ValueError):
        log.append("agent", "q1", ts=1.0, kind="nonsense")
