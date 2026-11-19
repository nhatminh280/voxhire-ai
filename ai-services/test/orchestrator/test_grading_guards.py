"""Guards of the grading loop (final review I1, I2, M3).

* I1: a queued row whose evidence no longer reads as ``SessionEvidence`` (the contract changed while it waited) fails
  alone with ``bad_evidence``; the rest of its claim batch is graded.
* I2: a grader result that assesses none of the five score columns, or names one that is not a column, is refused as
  ``bad_result`` (an attempt), never turned into a silent ``strong_no_hire``.
* M3: the grader port never sees the proctoring marks (rule #12): ``integrity`` reaches it empty.

The ``backends`` fixture runs the store-level tests on memory and, with ``-m postgres``, on a real Postgres. A fake
clock and fake graders: no LLM, no real sleeps.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.contracts import EvaluationContract, ScoreCard
from app.contracts.evidence import EvidenceIntegrity
from app.orchestrator.adapters.mock.inspector import MockInspector
from app.orchestrator.background.grading import GraderLoop, MemoryGradingQueue
from test.orchestrator.test_delete_v2 import _evaluating, _memory, _store, backends  # noqa: F401  (fixture)
from test.orchestrator.test_grading_queue import SETTINGS, WAIT_S, ctx_of, state_of
from test.orchestrator.test_report import _card

BAD_EVIDENCE = {"session_id": "x", "evidence_version": 1}  # an older contract's shape: required fields missing


def _corrupt(queue, sid: str) -> None:
    """Make the queued evidence of ``sid`` unreadable, as a contract change would."""
    if isinstance(queue, MemoryGradingQueue):
        for row in queue._rows.values():
            if row["session_id"] == sid:
                row["evidence"] = dict(BAD_EVIDENCE)
        return
    with queue._pool.connection() as conn:
        conn.execute(f"UPDATE {queue._t} SET evidence = %s::jsonb WHERE session_id = %s",
                     ('{"session_id": "x", "evidence_version": 1}', sid))


def _row(queue, sid: str) -> tuple[str, str | None]:
    """(status, last_error_code) of the newest row of ``sid``."""
    if isinstance(queue, MemoryGradingQueue):
        (row,) = [r for r in queue._rows.values() if r["session_id"] == sid]
        return row["status"], row["last_error_code"]
    with queue._pool.connection() as conn:
        row = conn.execute(f"SELECT status, last_error_code FROM {queue._t} WHERE session_id = %s", (sid,)).fetchone()
    return row["status"], row["last_error_code"]


async def test_an_unreadable_row_fails_alone_and_its_batch_is_graded(backends, tmp_path):  # noqa: F811
    b = backends
    store = _store(b, tmp_path)
    sids = [b.prefix + f"s-{i}" for i in range(3)]
    await _evaluating(store, b.clock, *sids)
    bad = sids[1]
    _corrupt(b.queue, bad)
    loop = GraderLoop(store.grading, store, MockInspector, SETTINGS.model_copy(update={"concurrency": 3}),
                      clock=b.clock)
    assert await loop.run_once() == 3  # one claim batch holds all three
    await asyncio.wait_for(loop.settle(), WAIT_S)
    assert [await state_of(store, sid) for sid in sids] == ["completed", "failed", "completed"]
    assert _row(b.queue, bad) == ("failed", "bad_evidence")
    assert (await ctx_of(store, bad)).end_reason.value == "evaluation_failed"
    b.clock.advance(10_000)
    assert await loop.run_once() == 0  # nothing is claimed again


class _Grader:
    """Returns ``card`` as the scorecard, and keeps the evidence it was given."""

    def __init__(self, card) -> None:
        self.card = card
        self.seen = []

    def evaluate(self, inp):  # v1 port, never called here
        raise AssertionError("v1 evaluate called")

    def evaluate_session(self, evidence) -> EvaluationContract:
        self.seen.append(evidence)
        return EvaluationContract.model_construct(interview_id=evidence.session_id, scorecard=self.card,
                                                  source="fake", model="m", prompt_version="p",
                                                  report_markdown={})


def _unassessed() -> ScoreCard:
    card = _card()
    return card.model_copy(update={"competencies": [c.model_copy(update={"assessed": False})
                                                    for c in card.competencies]})


def _drifted() -> ScoreCard:
    card = _card()  # built without validation: a grader that bypassed the column check
    return ScoreCard.model_construct(**{**dict(card), "competencies": [
        c.model_copy(update={"name": name}) for c, name in zip(card.competencies,
                                                                ("Technical depth", "problem", "communication"))]})


@pytest.mark.parametrize("card", [_unassessed, _drifted], ids=["nothing-assessed", "unknown-names"])
async def test_a_result_with_no_usable_column_is_a_bad_result(card, tmp_path, caplog):
    b = _memory()
    store = _store(b, tmp_path)
    sid = "s-drift"
    await _evaluating(store, b.clock, sid)
    grader = _Grader(card())
    loop = GraderLoop(store.grading, store, lambda: grader, SETTINGS, clock=b.clock)
    with caplog.at_level(logging.WARNING, logger="app.orchestrator.grading"):
        for wait in (30, 120):  # an attempt each, with the usual backoff
            assert await loop.run_once() == 1
            await asyncio.wait_for(loop.settle(), WAIT_S)
            assert await state_of(store, sid) == "evaluating"
            b.clock.advance(wait)
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
    assert await state_of(store, sid) == "failed"  # never a completed strong_no_hire
    (row,) = b.queue.rows()
    assert (row.status, row.attempts, row.last_error_code) == ("failed", 3, "bad_result")
    lines = [r.getMessage() for r in caplog.records if "bad_result" in r.getMessage()]
    assert len(lines) == 3 and all("Technical" not in line and "problem," not in line for line in lines)


async def test_only_unweighted_columns_assessed_is_a_bad_result(tmp_path):
    """Review I1: the session weighs problem_solving only; the grader assessed communication alone (weight 0)."""
    b = _memory()
    store = _store(b, tmp_path)
    sid = "s-zero-weight"
    await _evaluating(store, b.clock, sid)
    (row,) = b.queue._rows.values()
    row["evidence"]["weights"] = {"problem_solving": 1.0}
    card = ScoreCard.model_construct(**{**dict(_card()), "competencies": [
        c.model_copy(update={"assessed": c.name == "communication"}) for c in _card().competencies]})
    loop = GraderLoop(store.grading, store, lambda: _Grader(card), SETTINGS, clock=b.clock)
    for wait in (30, 120, 0):  # an attempt each, with the usual backoff
        assert await loop.run_once() == 1
        await asyncio.wait_for(loop.settle(), WAIT_S)
        b.clock.advance(wait)
    assert await state_of(store, sid) == "failed"  # no report, no pass
    assert (await ctx_of(store, sid)).report_v2 is None
    (done,) = b.queue.rows()
    assert (done.status, done.attempts, done.last_error_code) == ("failed", 3, "bad_result")


async def test_the_grader_port_never_sees_the_proctoring_marks(tmp_path):
    b = _memory()
    store = _store(b, tmp_path)
    sid = "s-marks"
    await _evaluating(store, b.clock, sid)
    (row,) = b.queue._rows.values()
    row["evidence"]["integrity"] = {"checkpoints": [{"checkpoint_id": "c1", "kind": "tab_switch", "start_s": 1.0,
                                                     "end_s": 2.0}], "counts": {"tab_switch": 1}}
    grader = _Grader(_card())
    loop = GraderLoop(store.grading, store, lambda: grader, SETTINGS, clock=b.clock)
    assert await loop.run_once() == 1
    await asyncio.wait_for(loop.settle(), WAIT_S)
    (seen,) = grader.seen
    assert seen.integrity == EvidenceIntegrity()
    assert seen.model_dump(exclude={"integrity"}) == b.queue.rows()[0].evidence.model_dump(exclude={"integrity"})
    assert await state_of(store, sid) == "completed"
