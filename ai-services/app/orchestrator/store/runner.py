"""Execute the FSM's effects through the ports and feed the results back as events.

``Runner.process`` applies one external event and every follow-up event it
causes (plan ready, agent turn, episodes, evaluation...) until nothing is left.
Port failures are retried, then become ``AgentFailed``, so a session never
crashes (docs/thiet-ke-bo-xuong.md §3, §4).

v2 sessions do not call the Interview port inside the step: the AI turn is recorded
as a ``SlowJob`` in ``ctx.pending_jobs`` and ``Runner.run_job`` runs it later (no lock,
no checkpoint); its result comes back as an event carrying the ``job_id``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.contracts import (
    AgentFailed,
    AgentTurn,
    AssignmentReady,
    Effect,
    EpisodesDetected,
    EvaluationDone,
    Event,
    InterviewContext,
    InterviewState,
    LinkReady,
    PlanReady,
    RequestAgentTurn,
    SlowJob,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import CLOSING_TRIGGERS, CODING_TRIGGERS, is_v2, QA_TRIGGERS, set_turn_job, transition
from app.orchestrator.ports import Ports, inspector_input

# Port results that, when refused by the FSM, mean the agent produced bad output.
AGENT_OF_RESULT = {
    "plan_ready": "planning",
    "assignment_ready": "assignment",
    "link_ready": "rooms",
    "evaluation_done": "inspector",
}


def _trigger_is_current(ctx: InterviewContext, trigger: str) -> bool:
    if ctx.state == InterviewState.in_qa:
        return trigger in QA_TRIGGERS
    if ctx.state == InterviewState.in_coding:
        return trigger in CODING_TRIGGERS
    if ctx.state == InterviewState.in_closing:
        return trigger in CLOSING_TRIGGERS  # M6: the candidate's questions part has its own agent turns
    return False


class Runner:
    def __init__(self, ports: Ports, rules: TimingRules) -> None:
        self.ports, self.rules = ports, rules

    def process(self, ctx: InterviewContext, events: list[Event]) -> tuple[InterviewContext, list[dict[str, Any]]]:
        """Apply ``events`` and every follow-up event; return the new context and a trace."""
        queue: deque[Event] = deque(events)
        trace: list[dict[str, Any]] = []
        while queue:
            event = queue.popleft()
            before = ctx.state
            step = transition(ctx, event, self.rules)
            ctx = step.ctx
            trace.append({
                "event": event.model_dump(mode="json"), "from": before.value, "to": ctx.state.value,
                "rejected": step.rejected, "effects": [e.model_dump(mode="json") for e in step.effects],
            })
            if event.type == "job_lost" and not step.rejected:  # the lost turn came back as a new job (or failed)
                reissued = next((j for j in ctx.pending_jobs if j.kind == "agent_turn"), None)
                if reissued is not None:
                    trace[-1]["job_started"] = reissued.job_id
            # a v2 job's result (it carries ``job_id``) that is refused is stale, not bad output: dropped
            if step.rejected and event.type in AGENT_OF_RESULT and getattr(event, "job_id", None) is None:
                queue.append(AgentFailed(ts=event.ts, agent=AGENT_OF_RESULT[event.type], error=step.rejected))
            turns = [i for i, e in enumerate(step.effects) if e.type == "request_agent_turn"]
            for i, effect in enumerate(step.effects):
                if effect.type == "request_agent_turn" and i != turns[-1]:
                    continue  # superseded: the state moved on within this same step
                if effect.type == "request_agent_turn" and is_v2(ctx):
                    job = self._issue_turn_job(ctx, effect, event.ts)
                    if job is not None:
                        trace[-1]["job_started"] = job.job_id
                    continue
                queue.extend(self.execute(ctx, effect, event.ts))
        return ctx, trace

    def _issue_turn_job(self, ctx: InterviewContext, effect: RequestAgentTurn, now: float) -> SlowJob | None:
        """v2: record the AI turn as the one pending ``agent_turn`` job (an older one is replaced); ``ctx`` is
        this step's own copy. ``None`` for a stale request, as ``execute`` drops it."""
        if not _trigger_is_current(ctx, effect.trigger):
            return None
        ctx.job_seq += 1
        job = SlowJob(job_id=f"{ctx.interview_id}:j{ctx.job_seq}", kind="agent_turn", trigger=effect.trigger,
                      evidence_version=None, issued_at=now)
        set_turn_job(ctx, job)
        return job

    def run_job(self, ctx: InterviewContext, job: SlowJob) -> list[Event]:
        """Run one job through its port with retries: ``[AgentTurn]`` or ``[AgentFailed]``, both with the ``job_id``.

        Synchronous; holds no lock and touches no checkpoint (``JobRunner`` runs it in its own thread pool). The
        events carry ``job.issued_at`` only as a placeholder: ``SessionStore.send`` stamps every event it applies
        with its clock, so a result counts from the moment it is applied, not from when the turn was asked for."""
        if job.kind != "agent_turn":
            raise ValueError(f"run_job does not run {job.kind!r} jobs")
        now = job.issued_at
        return self._call("interview", lambda: self._agent_turn(ctx, job.trigger, now, job.job_id), now, job.job_id)

    def execute(self, ctx: InterviewContext, effect: Effect, now: float) -> list[Event]:
        """Run one effect; return the events it produces (possibly none)."""
        p = self.ports
        match effect.type:
            case "call_planning":
                return self._call("planning", lambda: PlanReady(ts=now, plan=p.planning.plan(ctx.request)), now)
            case "call_assignment":
                attempt = len(ctx.history) + 1
                return self._call("assignment", lambda: AssignmentReady(
                    ts=now, assignment=p.assignment.assign(ctx.request, ctx.plan, ctx.directive, attempt)), now)
            case "create_link":
                return self._call("rooms", lambda: LinkReady(
                    ts=now, link=p.rooms.create_link(ctx.interview_id, len(ctx.history) + 1)), now)
            case "request_agent_turn":
                if not _trigger_is_current(ctx, effect.trigger):
                    return []  # stale request
                return self._call("interview", lambda: self._agent_turn(ctx, effect.trigger, now), now)
            case "forward_signal":
                return self._call("proctor", lambda: self._episodes(ctx, now), now)
            case "run_evaluation":
                return self._call("inspector", lambda: self._evaluate(ctx, now), now)
            case _:  # notify_hr, part_intro, timer_warning, say
                p.notifier.emit(ctx.interview_id, effect)
                return []

    def _agent_turn(self, ctx: InterviewContext, trigger: str, now: float, job_id: str | None = None) -> AgentTurn:
        reply = self.ports.interview.next_turn(ctx, trigger)
        return AgentTurn(ts=now, trigger=trigger, text=reply.text, log=reply.log, end_qa=reply.end_qa, job_id=job_id)

    def _episodes(self, ctx: InterviewContext, now: float) -> EpisodesDetected | None:
        opened = self.ports.proctor.opened_episodes(ctx.signals)
        return EpisodesDetected(ts=now, episodes=opened) if opened else None

    def _evaluate(self, ctx: InterviewContext, now: float) -> EvaluationDone:
        with ThreadPoolExecutor(max_workers=2) as pool:  # Inspector ‖ Proctor (§4)
            evaluation = pool.submit(self.ports.inspector.evaluate, inspector_input(ctx))
            risk = pool.submit(self.ports.proctor.assess, ctx.signals)
            return EvaluationDone(ts=now, evaluation=evaluation.result(), risk=risk.result())

    def _call(self, agent: str, make: Callable[[], Event | None], now: float,
              job_id: str | None = None) -> list[Event]:
        """Call a port with retries; a final failure becomes ``AgentFailed`` (of ``job_id`` when a job ran it)."""
        error: Exception | None = None
        for _ in range(self.rules.agent_retries + 1):
            try:
                event = make()
            except Exception as exc:  # an agent may fail in any way; the session must not crash
                error = exc
                continue
            return [] if event is None else [event]
        return [AgentFailed(ts=now, agent=agent, error=f"{type(error).__name__}: {error}", job_id=job_id)]
