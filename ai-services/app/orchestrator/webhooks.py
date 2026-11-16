"""Build the Orchestrator -> BE webhooks of one FSM step from the trace and the contexts (spec 5.3).

A pure function: ``build_webhooks`` reads ``before`` / ``after`` and the runner's trace and returns the messages
in send order. It stores and delivers nothing (the outbox does), and it never puts quiz answers, hidden tests,
candidate text, CV/JD, recording URLs or keys into a message: the only free text is the fixed ``NotifyHr`` message.
Per call the order is: for each trace step ``state_changed``, ``notice``, ``hr_reminder``, ``timer_warning``; then
``progress`` when it changed and no warning carried it; then, diffed from the two contexts, ``part_closed`` for each
newly closed quiz / problem; then ``checkpoint`` for each proctor mark that is new or changed (diffed by id).
"""

from __future__ import annotations

from typing import Any

from app.contracts import ClosedPart, EndReason, InterviewContext, InterviewState as S
from app.orchestrator.hr_decision import hr_decision_of
from app.orchestrator.progress import progress_v2

# ``NotifyHr`` kinds that become ``session.notice`` (spec 5.3). Any other kind (``needs_decision``, ``canceled``,
# ``rescheduled``, ``scheduled``, ``report_ready``...) is told by ``state_changed`` or has no webhook.
NOTICE_KINDS = frozenset({
    "late_join", "joined_early", "disconnected", "rejoined", "candidate_back", "interviewer_joined",
    "interviewer_left", "worker_lost", "ai_degraded", "rescore_failed",
})

def t0_of(ctx: InterviewContext) -> float:
    """The session's time origin, epoch seconds (spec 6.3): the room's ``proctor_t0`` when the worker sent it, else
    the candidate's join time, else the scheduled time. Transcript and checkpoint times (``*_s``) count from here."""
    return ctx.t0 or ctx.joined_at or ctx.request.scheduled_at


_DEFAULT_WARNING = "2m_left"  # a trace entry with no ``kind`` (hand-built in tests) is the 2' warning


def state_reason(step: dict[str, Any], after: InterviewContext) -> str:
    """The ``reason`` of the ``session.state_changed`` of one trace step (spec 5.3); first matching row wins."""
    event = step["event"]
    kind, to, was = event["type"], step["to"], step["from"]
    if to == S.awaiting_hr.value:
        return after.hr_reason
    if to == S.failed.value:
        return (after.end_reason or EndReason.agent_failed).value
    if kind == "hr_decision":
        return f"hr_{event['choice']}"
    if kind == "end_requested":
        return "end_requested"
    if to == S.evaluating.value and after.end_reason == EndReason.time_cap:
        return "time_cap"
    if kind == "candidate_joined" or (kind == "tick" and was == S.scheduled.value and to == S.precheck.value):
        return "candidate_joined"
    if kind == "precheck_result":
        return "precheck_passed"
    if kind == "candidate_left":
        return "candidate_left"
    if kind == "candidate_rejoined":
        return "rejoined"
    if kind == "evaluation_done":
        return "evaluation_done"
    if kind == "tick":
        return "time_up"
    return "part_done"


def _state_changed(step: dict[str, Any], after: InterviewContext, progress: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {"from": step["from"], "to": step["to"], "reason": state_reason(step, after),
                            "progress": progress}
    if step["to"] in (S.awaiting_hr.value, S.failed.value):
        data["hr_decision"] = hr_decision_of(after)
    if step["to"] == S.failed.value:
        data["error_code"] = (after.end_reason or EndReason.agent_failed).value
    return data


def _part_closed(after: InterviewContext, closed: ClosedPart) -> dict[str, Any]:
    """``data`` of ``session.part_closed``: the bank id and version of the problem (``None`` for the quiz); no content."""
    problem = None
    if closed.part == "coding" and closed.problem_index is not None:
        block = after.spec.oa.coding if after.spec.oa is not None else after.spec.human
        problems = block.problems if block is not None else []
        if closed.problem_index < len(problems):
            problem = problems[closed.problem_index]
    return {"part": closed.part, "problem_index": closed.problem_index,
            "problem_id": problem.id if problem else None, "version": problem.version if problem else None,
            "reason": closed.reason, "closed_at": closed.closed_at}


def build_webhooks(before: InterviewContext, after: InterviewContext, trace: list[dict[str, Any]], *,
                   start_seq: int, ts: float) -> list[dict[str, Any]]:
    """The webhooks of one call, ``seq`` = ``start_seq + 1, + 2...``; a v1 context (``before.spec is None``) makes none."""
    if before.spec is None:
        return []
    session_id, application_id = before.spec.session_id, before.spec.application_id
    progress = progress_v2(after)
    items: list[tuple[str, dict[str, Any]]] = []
    warned = False
    for step in trace:
        if step["from"] != step["to"]:
            items.append(("session.state_changed", _state_changed(step, after, progress)))
        effects = step["effects"]
        for e in effects:
            if e["type"] == "notify_hr" and e["kind"] in NOTICE_KINDS:
                items.append(("session.notice", {"kind": e["kind"], "message": e["message"]}))
        for e in effects:
            if e["type"] == "hr_reminder":
                items.append(("session.hr_reminder", {"since": e["since"], "hours": e["hours"]}))
        for e in effects:
            if e["type"] == "timer_warning":
                warned = True
                items.append(("session.progress", {"progress": progress,
                                                   "timer_warning": e.get("kind", _DEFAULT_WARNING)}))
    if not warned and progress_v2(before) != progress:
        items.append(("session.progress", {"progress": progress, "timer_warning": None}))
    for closed in after.closed_parts[len(before.closed_parts):]:
        items.append(("session.part_closed", _part_closed(after, closed)))
    seen = {cp.checkpoint_id: cp for cp in before.proctor_checkpoints}
    for cp in after.proctor_checkpoints:  # silent marks, HR only; the mark holds counts, kind and times, never speech
        if seen.get(cp.checkpoint_id) != cp:
            items.append(("session.checkpoint", {"checkpoint": cp.model_dump()}))
    return [
        {"event_id": f"{session_id}:{seq}", "seq": seq, "type": kind, "session_id": session_id,
         "application_id": application_id, "ts": ts, "data": data}
        for seq, (kind, data) in enumerate(items, start=start_seq + 1)
    ]
