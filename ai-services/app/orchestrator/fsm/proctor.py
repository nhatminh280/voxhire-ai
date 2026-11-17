"""Proctoring: signals, episodes and the silent checkpoints pushed by the worker."""

from __future__ import annotations

from app.contracts import (
    Effect,
    EpisodesDetected,
    ForwardSignal,
    InterviewContext,
    NotifyHr,
    ProctorCheckpoints,
    ProctorContext,
    SignalReceived,
    SignalRecord,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm.common import _expect, IN_SESSION, is_v2, phase_of, Rejected, S


MAX_CHECKPOINTS = 1000  # per session (Claude chọn); a worker pushes at most 100 per event


def _signal(c: InterviewContext, e: SignalReceived, r: TimingRules) -> list[Effect]:
    _expect(c, *IN_SESSION)
    c.signals.append(SignalRecord(signal=e.signal, phase=phase_of(c)))  # kept for a stateless Proctor
    coding = c.state == S.in_coding
    context = ProctorContext(  # P5: the Proctor knows the part and the policy
        phase=phase_of(c),
        ai_assistant_enabled=coding and c.directive.ai_assistant_enabled,
        coding_mode=c.directive.coding_mode if coding else None,
    )
    return [ForwardSignal(signal=e.signal, context=context)]


def _episodes(c: InterviewContext, e: EpisodesDetected, r: TimingRules) -> list[Effect]:
    _expect(c, *IN_SESSION)
    effects: list[Effect] = []
    for ep in e.episodes:
        c.episodes.append(ep)
        # One HR notification per episode; the candidate sees nothing and the state never changes
        # (silent proctoring, P3, P4).
        effects.append(NotifyHr(kind="episode", message=f"Đợt nghi gian lận: {ep.kind}"))
    return effects


def _proctor_checkpoints(c: InterviewContext, e: ProctorCheckpoints, r: TimingRules) -> list[Effect]:
    """v2 (spec 5.2, 6.3): silent marks from the worker, upserted by ``checkpoint_id`` (first-seen order kept).

    Accepted in every state (a mark for the first minutes must not be lost, and one may come after the end). Never
    changes the state and never makes the AI speak: the AI never stops a session for cheating, only HR sees marks.
    One foreign id (not ``f"{session_id}:..."``, or another ``session_id``) rejects the whole event.
    """
    if not is_v2(c):
        raise Rejected("proctor_checkpoints is for v2 sessions")
    sid = c.spec.session_id
    for cp in e.checkpoints:
        if not cp.checkpoint_id.startswith(f"{sid}:") or (cp.session_id is not None and cp.session_id != sid):
            raise Rejected("checkpoint of another session")
    latest = {cp.checkpoint_id: cp for cp in e.checkpoints}  # the last copy of an id in one event wins
    index = {cp.checkpoint_id: i for i, cp in enumerate(c.proctor_checkpoints)}
    if len(c.proctor_checkpoints) + sum(1 for i in latest if i not in index) > MAX_CHECKPOINTS:
        raise Rejected("too many checkpoints")
    for cid, cp in latest.items():
        if cid in index:
            c.proctor_checkpoints[index[cid]] = cp
        else:
            c.proctor_checkpoints.append(cp)
    # wave 3: in ``completed`` a new mark sets ``integrity.review = pending`` + ``report.updated cause=checkpoint_late``
    return []
