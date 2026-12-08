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
    SessionEvidence,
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


class RateLimited(Exception):
    """The provider is out of rate for now (an HTTP 429): try again later, it is not the input's fault.
    ``retry_after_s``: how long the provider asked to wait, when it said. A spent budget is not this: the same
    grading would spend it again, so it fails like any other error (a counted attempt)."""

    def __init__(self, retry_after_s: float | None = None) -> None:
        super().__init__("rate limited")
        self.retry_after_s = retry_after_s


class ProviderUnavailable(Exception):
    """The AI provider refuses every call for now (no credit, a bad or missing key): it is not the session's fault, and
    every other session would be refused the same. The grading queue waits until it is fixed: nothing is counted as an
    attempt and the job does not age. ``retry_after_s``: how long to wait before the next try, when known."""

    def __init__(self, retry_after_s: float | None = None) -> None:
        super().__init__("provider unavailable")
        self.retry_after_s = retry_after_s


class InspectorPort(Protocol):
    def evaluate(self, inp: InspectorInput) -> EvaluationContract: ...

    def evaluate_session(self, evidence: SessionEvidence) -> EvaluationContract:
        """v2: grade one session's evidence (spec 8.1); reads ``inspector_content(evidence)`` only, never
        ``integrity`` (rule #12). Synchronous: the grading loop calls it in its own thread, never under a session lock.
        Raises ``RateLimited`` on a provider rate limit (the attempt is not counted, the job's age still is), and
        ``ProviderUnavailable`` when the provider refuses every call (neither is counted: the queue pauses)."""
        ...


class ProctorPort(Protocol):
    def opened_episodes(self, signals: list[SignalRecord]) -> list[ProctorEpisode]: ...

    def assess(self, signals: list[SignalRecord]) -> RiskScore: ...


class RoomPort(Protocol):
    def create_link(self, interview_id: str, attempt: int) -> str: ...


class NotifierPort(Protocol):
    """HR notifications, part intros, timer warnings, fixed lines."""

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
        language=ctx.spec.language if ctx.spec is not None else "vi",  # a v1 session is Vietnamese
    )
