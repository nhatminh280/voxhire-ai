"""Build the Orchestrator -> BE webhooks of one FSM step from the trace and the contexts (spec 5.3).

A pure function: ``build_webhooks`` reads ``before`` / ``after`` and the runner's trace and returns the messages
in send order. It stores and delivers nothing (the outbox does), and it never puts quiz answers, hidden tests,
CV/JD, recording URLs or keys into a message. The only free text is the fixed ``NotifyHr`` message, except in the two
HR-only messages of the report (the transcript and the report, which quotes it).
Per call the order is: for each trace step ``state_changed``, ``notice``, ``hr_reminder``, ``timer_warning``; then
``progress`` when it changed and no warning carried it; then, diffed from the two contexts, ``part_closed`` for each
newly closed quiz / problem; then ``answer_recorded`` for each main question whose answer is newly finished
(``screening``/``ai`` only; ids and times, never candidate or question text); then ``checkpoint`` for each proctor
mark that is new or changed (diffed by id); then, for each ``report_changed`` effect, ``session.transcript_ready`` (once,
with the first report, so the BE holds the transcript the report's citations point to) and ``report.ready`` /
``report.updated`` carrying the report as the context ``after`` holds it.
"""

from __future__ import annotations

from typing import Any

from app.contracts import ClosedPart, EndReason, InterviewContext, InterviewState as S, SessionPhase, TranscriptTurn
from app.orchestrator.fsm import ai_speaks, follow_up_turns, planned_qa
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


def _asked_main(ctx: InterviewContext) -> int:
    """How many main Q&A questions have been asked: the highest ``main_index`` seen, plus one."""
    return max((q.main_index + 1 for q in ctx.question_log
                if q.phase == SessionPhase.qa and q.main_index is not None), default=0)


def answers_finished(ctx: InterviewContext) -> int:
    """Main questions whose answer is finished (``screening``/``ai`` only, else 0). Question ``k`` is finished once a
    main question after it was asked, or once the Q&A part is over: the state is not ``in_qa`` and not ``disconnected``
    / ``awaiting_hr`` on the way back to it (``resume_to``). ``range(before, after)`` is
    the set of newly finished questions. It can also drop: an S4 merge retracts the next main line when the candidate
    keeps talking, and when that line is asked again question ``k`` is sent a second time with updated times, so BE
    upserts by ``question_id`` (highest ``seq`` wins)."""
    if not ai_speaks(ctx):
        return 0
    asked = _asked_main(ctx)
    away = ctx.state in (S.disconnected, S.awaiting_hr) and ctx.resume_to == S.in_qa
    return asked if ctx.state != S.in_qa and not away else max(asked - 1, 0)


def _secs(ctx: InterviewContext, ts: float) -> float:
    return round(ts - t0_of(ctx), 1)


def turn_start(turn: TranscriptTurn, heard: list[float]) -> float | None:
    """When ``turn`` began, epoch seconds: the earliest of the speech start the worker sent (``started_at``), its first ASR
    fragment's arrival (``heard``) and the turn's own time. None for a turn with no time. A worker that sends no start
    leaves the last two, the approximation before ``speech_s`` existed (F26)."""
    if turn.ts is None:
        return None
    return min(x for x in (turn.started_at, turn.ts, *heard) if x is not None)


def answer_record(ctx: InterviewContext, k: int) -> dict[str, Any]:
    """``data`` of ``session.answer_recorded`` for main question ``k``: ids and times only, no candidate text.

    ``asked_at_s`` is the AI turn that asked it; ``answer_start_s`` / ``answer_end_s`` are the first and last
    candidate turn between it and the next main question (or the end of the part), ``None`` when there is none.
    The start is the worker's real speech start when it sent one (``speech_s``), else an approximation (F26): the
    first ASR fragment's arrival time when the turn has one, else the turn's own time; the end is the turn's own time,
    and a merged turn (S4) is restamped to its last fragment. Follow-ups are the genuine follow-up lines in that span (``follow_up_turns``: no re-ask, rephrase,
    refusal or side line, so the planned question text never leaks through them).
    """
    planned = planned_qa(ctx)
    live = [h for h in ctx.hr_questions if h.phase == SessionPhase.qa]
    base = len(planned) - len(live)
    if k >= base and k - base < len(live):
        question_id, source = live[k - base].id, "hr_live"
    else:
        question_id, source = (planned[k].question_id if k < len(planned) else None), "hr"
    mains = [q for q in ctx.question_log if q.phase == SessionPhase.qa and q.main_index is not None]
    asked = next((q for q in mains if q.main_index == k), None)
    turns = ctx.transcript.turns
    record: dict[str, Any] = {"question_id": question_id, "source": source, "asked_at_s": None,
                              "answer_start_s": None, "answer_end_s": None, "follow_ups": []}
    if asked is None:
        return record
    ask_turn = turns[asked.turn_index] if asked.turn_index is not None and asked.turn_index < len(turns) else None
    record["asked_at_s"] = _secs(ctx, ask_turn.ts if ask_turn is not None and ask_turn.ts is not None else asked.ts)
    if asked.turn_index is None:
        return record
    later = [q.turn_index for q in mains if q.main_index > k and q.turn_index is not None]
    stop = min(later, default=len(turns))
    answers = [i for i in range(asked.turn_index + 1, stop)
               if turns[i].role == "candidate" and turns[i].phase == SessionPhase.qa and turns[i].ts is not None]
    if answers:
        first = answers[0]
        fragments = [e.ts for e in ctx.asr_log if e.turn_index == first]
        record["answer_start_s"] = _secs(ctx, turn_start(turns[first], fragments))
        record["answer_end_s"] = _secs(ctx, turns[answers[-1]].ts)
    record["follow_ups"] = [{"text": turns[i].content, "asked_at_s": _secs(ctx, turns[i].ts)}
                            for i in follow_up_turns(ctx, asked.turn_index, stop) if turns[i].ts is not None]
    return record


def _report_items(after: InterviewContext, cause: str) -> list[tuple[str, dict[str, Any]]]:
    """The messages of one ``report_changed`` effect. ``ready`` = no report before: the transcript the report cites
    goes first (``live``: the one the session kept), then ``report.ready``; any other cause is ``report.updated``."""
    from app.orchestrator.evidence_pack import build_evidence  # lazy: evidence_pack imports this module

    report = after.report_v2.model_dump(mode="json")
    if cause != "ready":
        return [("report.updated", {"report": report, "cause": cause})]
    transcript = build_evidence(after, after.report_v2.evidence_version).transcript
    return [("session.transcript_ready", {"transcript": [t.model_dump(mode="json") for t in transcript],
                                          "transcript_source": after.report_v2.transcript_source}),
            ("report.ready", {"report": report, "evidence_version": after.report_v2.evidence_version})]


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
    for k in range(answers_finished(before), answers_finished(after)):
        items.append(("session.answer_recorded", answer_record(after, k)))
    seen = {cp.checkpoint_id: cp for cp in before.proctor_checkpoints}
    for cp in after.proctor_checkpoints:  # silent marks, HR only; the mark holds counts, kind and times, never speech
        if seen.get(cp.checkpoint_id) != cp:
            items.append(("session.checkpoint", {"checkpoint": cp.model_dump()}))
    for step in trace:
        for e in step["effects"]:
            if e["type"] == "report_changed" and after.report_v2 is not None:
                items.extend(_report_items(after, e["cause"]))
    return [
        {"event_id": f"{session_id}:{seq}", "seq": seq, "type": kind, "session_id": session_id,
         "application_id": application_id, "ts": ts, "data": data}
        for seq, (kind, data) in enumerate(items, start=start_seq + 1)
    ]
