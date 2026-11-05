"""Ports: what the Orchestrator needs from each agent and from the outside world.

The skeleton plugs in ``adapters/mock``; real agents later implement the same
Protocols, so the FSM and the runner do not change (docs/thiet-ke-bo-xuong.md §3.4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from app.contracts import (
    AgentReply,
    AssignmentContract,
    AssignmentDirective,
    Effect,
    EvaluationContract,
    InspectorInput,
    InterviewContext,
    InterviewRequest,
    PlanContract,
    ProctorEpisode,
    RiskScore,
    SignalRecord,
)


class PlanningPort(Protocol):
    def plan(self, request: InterviewRequest) -> PlanContract: ...


class AssignmentPort(Protocol):
    def assign(self, request: InterviewRequest, plan: PlanContract,
               directive: AssignmentDirective, attempt: int) -> AssignmentContract: ...


class InterviewPort(Protocol):
    """The per-turn loop lives behind this port (open item #1 decides how)."""

    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply: ...


class InspectorPort(Protocol):
    def evaluate(self, inp: InspectorInput) -> EvaluationContract: ...


class ProctorPort(Protocol):
    def opened_episodes(self, signals: list[SignalRecord]) -> list[ProctorEpisode]: ...

    def assess(self, signals: list[SignalRecord]) -> RiskScore: ...


class RoomPort(Protocol):
    def create_link(self, interview_id: str, attempt: int) -> str: ...


class NotifierPort(Protocol):
    """HR notifications, on-screen warnings, part intros, timer warnings, fixed lines."""

    def emit(self, interview_id: str, effect: Effect) -> None: ...


@dataclass
class Ports:
    planning: PlanningPort
    assignment: AssignmentPort
    interview: InterviewPort
    inspector: InspectorPort
    proctor: ProctorPort
    rooms: RoomPort
    notifier: NotifierPort


@dataclass
class ListNotifier:
    """Collects every outgoing effect (tests, terminal printing)."""

    items: list[tuple[str, Effect]] = field(default_factory=list)

    def emit(self, interview_id: str, effect: Effect) -> None:
        self.items.append((interview_id, effect))


def inspector_input(ctx: InterviewContext) -> InspectorInput:
    """Content only: the Inspector never sees risk, episodes or signals (#12)."""
    return InspectorInput(
        interview_id=ctx.interview_id,
        candidate_name=ctx.request.candidate_name,
        position=ctx.request.position,
        plan=ctx.plan,
        assignment=ctx.assignment,
        transcript=ctx.transcript,
        quiz_result=ctx.quiz_result,
        problem_results=ctx.problem_results,
        complete=ctx.complete,
    )
