"""Scenarios: replayable sessions for the skeleton (docs/thiet-ke-bo-xuong.md §8).

A scenario file holds the HR request, a list of steps and the expected outcome.
A step is a raw external event (``{"type": ..., "ts": ...}``) or a macro
(``{"do": ...}``) that sends several events relative to the current clock. The
macros fit the mock agents (for example every mock quiz answer is "A").
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.contracts import (
    EVENT_ADAPTER,
    AgentFailed,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    Event,
    HrChoice,
    HrDecision,
    IntegrityReview,
    InterviewContext,
    InterviewRequest,
    InterviewState,
    PartSubmitted,
    ProctorSignal,
    QuestionSource,
    QuizAnswered,
    Resume,
    ReviewSubmitted,
    Severity,
    SignalReceived,
    Tick,
    Variant,
)
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.graph import Session
from app.orchestrator.logs import SessionLogger
from app.orchestrator.ports import Ports

TraceSink = Callable[[list[dict[str, Any]]], None]
DEFAULT_REVIEW_ANSWER = "O(n), em nghĩ khó tối ưu hơn nữa"


class LiveInterviewSpec(BaseModel):
    """Run the real LiveInterview against a scripted fake LLM instead of the mock agent."""

    turns: list[dict[str, Any]] = Field(default_factory=list)  # {"move", "question"} or {"error": 500}
    guards: list[dict[str, Any]] = Field(default_factory=list)  # {"ok", "types", "reason"}
    prompt_version: str = "v5"


class Scenario(BaseModel):
    name: str
    description: str = ""
    request: InterviewRequest
    variant: Variant = Variant.V3
    live_interview: LiveInterviewSpec | None = None
    steps: list[dict[str, Any]]
    expect: dict[str, Any] = Field(default_factory=dict)
    expect_by_variant: dict[Variant, dict[str, Any]] = Field(default_factory=dict)

    def variants(self) -> list[Variant]:
        return list(self.expect_by_variant) or [self.variant]

    def expectations_for(self, variant: Variant) -> dict[str, Any]:
        return {**self.expect, **self.expect_by_variant.get(variant, {})}


def load_scenario(path: Path | str) -> Scenario:
    return Scenario.model_validate_json(Path(path).read_text(encoding="utf-8"))


def save_scenario(path: Path | str, name: str, request: InterviewRequest, variant: Variant,
                  events: list[Event], expect: dict[str, Any] | None = None, description: str = "") -> None:
    """Write raw external events as a scenario that replays exactly."""
    scn = Scenario(name=name, description=description, request=request, variant=variant,
                   steps=[e.model_dump(mode="json") for e in events], expect=expect or {})
    Path(path).write_text(scn.model_dump_json(indent=2), encoding="utf-8")


class Driver:
    """Sends external events to a Session; keeps the clock, the raw events and the trace."""

    def __init__(self, session: Session, clock: float = 0.0, on_trace: TraceSink | None = None,
                 logger: SessionLogger | None = None) -> None:
        self.session, self.clock, self.on_trace, self.logger = session, clock, on_trace, logger
        self.sent: list[Event] = []
        self.trace: list[dict[str, Any]] = []
        if logger:
            logger.reset(session.interview_id)
        self._record(session.last_trace)

    @property
    def ctx(self) -> InterviewContext:
        return self.session.ctx

    def send(self, event: Event) -> list[dict[str, Any]]:
        self.clock = max(self.clock, event.ts)
        trace = self.session.send(event)
        self.sent.append(event)
        self._record(trace)
        return trace

    def _record(self, trace: list[dict[str, Any]]) -> None:
        self.trace += trace
        if self.on_trace:
            self.on_trace(trace)
        if self.logger:
            self.logger.write_trace(self.session.interview_id, trace)
            self.logger.write_questions(self.session.ctx)


def run_scenario(scn: Scenario, variant: Variant | None = None, ports: Ports | None = None,
                 rules: TimingRules | None = None, on_trace: TraceSink | None = None,
                 logger: SessionLogger | None = None) -> Driver:
    v = variant or scn.variant
    if ports is None:
        ports = mock_ports(gap_s=(rules or TimingRules()).episode_gap_s)
        if scn.live_interview is not None:
            from app.orchestrator.adapters.live import (
                scripted_live_interview,  # same layer as adapters.mock
            )

            ports.interview = scripted_live_interview(scn.live_interview)
    session = Session.create(f"{scn.name}-{v.value}", scn.request, v, ports, rules)
    driver = Driver(session, on_trace=on_trace, logger=logger)
    for step in scn.steps:
        if "type" in step:
            driver.send(EVENT_ADAPTER.validate_python(step))
        else:
            run_macro(driver, step)
    return driver


def run_macro(d: Driver, step: dict[str, Any]) -> None:
    """Expand one ``{"do": ...}`` step into external events at the current clock."""
    kind = step["do"]
    if kind == "quiz":
        right, wrong = step.get("right", 0), step.get("wrong", 0)
        for i in range(right + wrong):
            d.send(QuizAnswered(ts=d.clock + 1, index=i, choice="A" if i < right else "B"))
        if step.get("submit", True):
            d.send(PartSubmitted(ts=d.clock + 5))
    elif kind == "qa":
        every = step.get("every_s", 20)
        while d.ctx.state == InterviewState.in_qa:  # ends when the agent has no question or time is up
            d.send(CandidateSpoke(ts=d.clock + every, text=step["text"]))
    elif kind == "items":
        answer, count, done = step.get("answer", DEFAULT_REVIEW_ANSWER), step.get("count"), 0
        while d.ctx.state == InterviewState.in_coding and (count is None or done < count):
            if d.ctx.post_problem_open:  # e.g. auto-submitted while away: answer the review first
                d.send(CandidateSpoke(ts=d.clock + 5, text=answer))
                continue
            d.send(CodeSnapshot(ts=d.clock + 5, code="def solution():\n    return 1\n"))
            d.send(CodeRun(ts=d.clock + 5, passed=step.get("passed", 3), total=step.get("total", 3)))
            d.send(PartSubmitted(ts=d.clock + 5))
            d.send(CandidateSpoke(ts=d.clock + 10, text=answer))
            done += 1
    elif kind == "wait":
        d.send(Tick(ts=d.clock + step["s"]))
    elif kind == "leave":
        d.send(CandidateLeft(ts=d.clock + 5))
        if step.get("for_s") is not None:
            d.send(CandidateRejoined(ts=d.clock + step["for_s"]))
    elif kind == "signal":
        for _ in range(step.get("count", 1)):
            t = d.clock + step.get("every_s", 1)
            d.send(SignalReceived(ts=t, signal=ProctorSignal(kind=step["kind"], severity=Severity.high, ts=t)))
    elif kind == "hr":
        t = d.clock + step.get("after_s", 60)
        new = t + step["new_in_s"] if "new_in_s" in step else None
        d.send(HrDecision(ts=t, choice=HrChoice(step["choice"]), actor=step.get("actor", "hr"), new_scheduled_at=new))
    elif kind == "review":
        episodes = d.ctx.risk.episodes if d.ctx.risk else []
        confirm = step["decision"] == "confirm"
        review = IntegrityReview(reviewer=step.get("reviewer", "author"),
                                 confirmed=episodes if confirm else [], dismissed=[] if confirm else episodes)
        d.send(ReviewSubmitted(ts=d.clock + step.get("after_s", 60), review=review))
    elif kind == "resume":  # SOW-08: leave `paused` (recovery, candidate or HR)
        d.send(Resume(ts=d.clock + step.get("after_s", 30), by=step.get("by", "system")))
    elif kind == "fail":
        d.send(AgentFailed(ts=d.clock + 1, agent=step.get("agent", "interview"),
                           error=step.get("error", "giả lập lỗi")))
    else:
        raise ValueError(f"unknown step {kind!r}")


def check_expectations(ctx: InterviewContext, expect: dict[str, Any],
                       trace: list[dict[str, Any]] | None = None) -> list[str]:
    """Problems found (empty list = the session ended as expected).

    Times are seconds after ``scheduled_at``. ``state_at`` and ``hr_notices`` read
    the Driver trace, so they need ``trace``. ``state_at`` is the last state seen
    after events up to ``t`` (a deadline's effect is stamped with the event that
    found it), so put a step exactly at ``t``.
    """
    problems: list[str] = []
    t0 = ctx.request.scheduled_at

    def eq(name: str, actual: Any, wanted: Any) -> None:
        if actual != wanted:
            problems.append(f"{name}: expected {wanted!r}, got {actual!r}")

    generated = [q for q in ctx.question_log if q.source == QuestionSource.generated]
    texts = [q.text for q in ctx.question_log]
    for key, wanted in expect.items():
        if key == "state":
            eq(key, ctx.state.value, wanted)
        elif key == "end_reason":
            eq(key, ctx.end_reason.value if ctx.end_reason else None, wanted)
        elif key in ("validity", "complete", "late_join_s", "hr_auto_decided"):
            if ctx.report is None:
                problems.append(f"{key}: no report")
                continue
            value = getattr(ctx.report, key)
            eq(key, getattr(value, "value", value), wanted)
        elif key == "problems":
            eq(key, len(ctx.problem_results), wanted)
        elif key == "auto_submitted":
            eq(key, [p.auto_submitted for p in ctx.problem_results], wanted)
        elif key == "early":
            eq(key, [p.early for p in ctx.problem_results], wanted)
        elif key == "quiz_early":
            eq(key, ctx.quiz_result.early if ctx.quiz_result else None, wanted)
        elif key == "min_evidence_flags":
            if len(ctx.evidence_flags) < wanted:
                problems.append(f"{key}: expected >= {wanted}, got {len(ctx.evidence_flags)}")
        elif key == "generated_questions":
            if isinstance(wanted, dict):
                if len(generated) < wanted["min"]:
                    problems.append(f"{key}: expected >= {wanted['min']}, got {len(generated)}")
            else:
                eq(key, len(generated), wanted)
        elif key == "guards":
            eq(key, sorted({q.guard.value for q in generated}), wanted)
        elif key == "texts_include":
            problems += [f"{key}: missing {t!r}" for t in wanted if t not in texts]
        elif key == "texts_exclude":
            problems += [f"{key}: found {t!r}" for t in wanted if t in texts]
        elif key == "texts_contain":  # some question contains each fragment
            problems += [f"{key}: no question contains {t!r}" for t in wanted if not any(t in x for x in texts)]
        elif key == "texts_not_contain":  # no question and no agent transcript turn contains the fragment (case-insensitive)
            spoken = [x.casefold() for x in texts + [t.content for t in (ctx.transcript.turns if ctx.transcript else [])
                                                      if t.role == "agent"]]
            problems += [f"{key}: agent said {t!r}" for t in wanted if any(t.casefold() in x for x in spoken)]
        elif key == "guard_results":  # {GuardResult value: minimum count in question_log}
            for name, least in wanted.items():
                n = sum(q.guard.value == name for q in ctx.question_log)
                if n < least:
                    problems.append(f"{key}[{name}]: expected >= {least}, got {n}")
        elif key == "final_sources":  # {final_source: minimum count in question_log}
            for name, least in wanted.items():
                n = sum(q.final_source == name for q in ctx.question_log)
                if n < least:
                    problems.append(f"{key}[{name}]: expected >= {least}, got {n}")
        elif key == "quiz_submitted_at":
            eq(key, ctx.quiz_result.submitted_at - t0 if ctx.quiz_result else None, wanted)
        elif key == "item_times":  # [started, submitted] of each coding item
            eq(key, [[p.started_at - t0, p.submitted_at - t0] for p in ctx.problem_results], wanted)
        elif key == "phase_results":  # OA: [[phase_id, auto_submitted], ...] (task 3.4)
            eq(key, [[r.phase_id, r.auto_submitted] for r in ctx.phase_results], wanted)
        elif key == "answers_saved":  # AI-led: [[question_id, end_reason], ...] (task 3.2)
            if trace is None:
                problems.append(f"{key}: needs the trace")
            else:
                saved = [[f["question_id"], f["end_reason"]] for e in trace for f in e["effects"]
                         if f["type"] == "save_answer"]
                eq(key, saved, wanted)
        elif key in ("state_at", "hr_notices"):
            if trace is None:
                problems.append(f"{key}: needs the trace")
            elif key == "state_at":  # [[t, state], ...]: the state after every event up to t
                for t, state in wanted:
                    seen = [e["to"] for e in trace if e["event"]["ts"] <= t0 + t]
                    eq(f"{key}[{t}]", seen[-1] if seen else None, state)
            else:  # kinds of every HR notification, in order
                kinds = [f["kind"] for e in trace for f in e["effects"] if f["type"] == "notify_hr"]
                eq(key, kinds, wanted)
        else:
            problems.append(f"unknown expectation {key!r}")
    return problems
