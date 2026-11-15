"""Execute the FSM's effects through the ports and feed the results back as events.

``Runner.process`` applies one external event and every follow-up event it
causes (plan ready, agent turn, episodes, evaluation...) until nothing is left.
Port failures are retried, then become ``AgentFailed``, so a session never
crashes (docs/thiet-ke-bo-xuong.md §3, §4).
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.contracts import (
    AgentFailed,
    AgentTurn,
    AskFollowup,
    AssignmentReady,
    Effect,
    EpisodesDetected,
    EvaluationDone,
    Event,
    FollowupReady,
    InterviewContext,
    InterviewState,
    LinkReady,
    PlanReady,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import CODING_TRIGGERS, QA_TRIGGERS, transition
from app.orchestrator.ports import Ports, inspector_input

logger = logging.getLogger(__name__)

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
            if step.rejected and event.type in AGENT_OF_RESULT:
                queue.append(AgentFailed(ts=event.ts, agent=AGENT_OF_RESULT[event.type], error=step.rejected))
            turns = [i for i, e in enumerate(step.effects) if e.type == "request_agent_turn"]
            for i, effect in enumerate(step.effects):
                if effect.type == "request_agent_turn" and i != turns[-1]:
                    continue  # superseded: the state moved on within this same step
                queue.extend(self.execute(ctx, effect, event.ts))
        return ctx, trace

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
            case "ask_followup":
                return [self._followup(ctx, effect, now)]
            case _:  # notify_hr, warn_candidate, part_intro, timer_warning, say
                p.notifier.emit(ctx.interview_id, effect)
                return []

    def _followup(self, ctx: InterviewContext, effect: AskFollowup, now: float) -> FollowupReady:
        """SOW-13 P5: one try (the role's own timeout bounds it), no retry, never ``AgentFailed``:
        a follow-up is optional, so any failure is "no follow-up" and the session goes on."""
        text: str | None = None
        port = self.ports.followup
        if port is not None:
            try:
                text = port.followup(effect.question, effect.answer_text, effect.language,
                                     interview_id=ctx.interview_id)
            except Exception as exc:  # noqa: BLE001 - timeout, provider error, bad output
                logger.warning("follow-up skipped for %s: %s: %s", effect.question_id,
                               type(exc).__name__, str(exc)[:200])
        return FollowupReady(ts=now, question_id=effect.question_id, text=text)

    def _agent_turn(self, ctx: InterviewContext, trigger: str, now: float) -> AgentTurn:
        reply = self.ports.interview.next_turn(ctx, trigger)
        return AgentTurn(ts=now, trigger=trigger, text=reply.text, log=reply.log, end_qa=reply.end_qa)

    def _episodes(self, ctx: InterviewContext, now: float) -> EpisodesDetected | None:
        opened = self.ports.proctor.opened_episodes(ctx.signals)
        return EpisodesDetected(ts=now, episodes=opened) if opened else None

    def _evaluate(self, ctx: InterviewContext, now: float) -> EvaluationDone:
        with ThreadPoolExecutor(max_workers=2) as pool:  # Inspector ‖ Proctor (§4)
            evaluation = pool.submit(self.ports.inspector.evaluate, inspector_input(ctx))
            risk = pool.submit(self.ports.proctor.assess, ctx.signals)
            return EvaluationDone(ts=now, evaluation=evaluation.result(), risk=risk.result())

    def _call(self, agent: str, make: Callable[[], Event | None], now: float) -> list[Event]:
        """Call a port with retries; a final failure becomes ``AgentFailed``."""
        error: Exception | None = None
        for _ in range(self.rules.agent_retries + 1):
            try:
                event = make()
            except Exception as exc:  # an agent may fail in any way; the session must not crash
                error = exc
                continue
            return [] if event is None else [event]
        return [AgentFailed(ts=now, agent=agent, error=f"{type(error).__name__}: {error}")]
