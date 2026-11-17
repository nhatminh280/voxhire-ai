"""LangGraph loop around the pure FSM (docs/thiet-ke-bo-xuong.md §3.2, Claude chọn cách mỏng).

One generic graph: wait for an event (interrupt) → apply it and every follow-up
event the ports produce (runner) → checkpoint → wait again. The transition table
stays in ``orchestrator/fsm/`` (``fsm/__init__.py``); the graph only drives it, so a crashed process
resumes from the last checkpoint with a new graph object.
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command, interrupt

from app.contracts import EVENT_ADAPTER, EXTERNAL_EVENTS, STORE_EVENTS, Event, InterviewContext, InterviewRequest, Start, Variant
from app.orchestrator.config import TimingRules
from app.orchestrator.fsm import new_context
from app.orchestrator.ports import Ports
from app.orchestrator.store.runner import Runner
from app.orchestrator.background.webhooks import build_webhooks


_HISTORY_PAGE = 8  # checkpoints read per call of ``Session.webhooks_since``


class WebhookHistoryGap(RuntimeError):
    """``Session.webhooks_since`` could not find every webhook above ``seq``; ``found`` is what it did find."""

    def __init__(self, found: list[dict[str, Any]]) -> None:
        super().__init__("webhook history has a gap")
        self.found = found


class GraphState(TypedDict):
    ctx: dict[str, Any]            # InterviewContext as JSON
    pending: list[dict[str, Any]]  # events not applied yet
    trace: list[dict[str, Any]]    # what the last external event caused
    webhooks: list[dict[str, Any]]  # v2: the webhooks of the last step (same checkpoint as ctx; old checkpoints lack it)


def record_event_ids(ctx: InterviewContext, events: list[Event]) -> InterviewContext:
    """Add the ``event_id`` of each event (rejected ones too) to ``ctx.applied_event_ids``, once each, in order.

    Called inside the ``step`` node, so the ids reach the same checkpoint as the state change: a crash cannot
    leave one without the other.
    """
    seen = set(ctx.applied_event_ids)
    new: list[str] = []
    for event in events:
        if event.event_id is not None and event.event_id not in seen:
            seen.add(event.event_id)
            new.append(event.event_id)
    return ctx.model_copy(update={"applied_event_ids": [*ctx.applied_event_ids, *new]}) if new else ctx


# TEMP bridge until Task 2 (JobRunner): runs the v2 agent_turn job inline
def run_turn_jobs_inline(runner: Runner, ctx: InterviewContext,
                         trace: list[dict[str, Any]]) -> tuple[InterviewContext, list[dict[str, Any]]]:
    """v2 bridge until the job runner exists: run each pending ``agent_turn`` job now and apply its result in this
    same step, so a v2 session still gets its AI turn as before. A turn may ask for the next one (a part opens)."""
    while (job := next((j for j in ctx.pending_jobs if j.kind == "agent_turn"), None)) is not None:
        ctx, more = runner.process(ctx, runner.run_job(ctx, job))
        trace = trace + more
    return ctx, trace


def build_graph(runner: Runner, checkpointer: BaseCheckpointSaver):
    def wait(state: GraphState) -> dict[str, Any]:
        if state["pending"]:
            return {}
        event = interrupt({"state": state["ctx"]["state"]})  # resumed with Command(resume=event)
        return {"pending": [event], "trace": [], "webhooks": []}

    def step(state: GraphState) -> dict[str, Any]:
        ctx = InterviewContext.model_validate(state["ctx"])
        events = [EVENT_ADAPTER.validate_python(e) for e in state["pending"]]
        before = ctx
        ctx, trace = runner.process(ctx, events)
        # TEMP bridge until Task 2 (JobRunner): runs the v2 agent_turn job inline
        ctx, trace = run_turn_jobs_inline(runner, ctx, trace)
        ctx = record_event_ids(ctx, events)
        hooks = build_webhooks(before, ctx, trace, start_seq=before.webhook_seq, ts=events[0].ts)
        ctx = ctx.model_copy(update={"webhook_seq": before.webhook_seq + len(hooks)})
        return {"ctx": ctx.model_dump(mode="json"), "pending": [], "trace": trace, "webhooks": hooks}

    graph = StateGraph(GraphState)
    graph.add_node("wait", wait)
    graph.add_node("step", step)
    graph.add_edge(START, "wait")
    graph.add_edge("wait", "step")
    graph.add_edge("step", "wait")
    return graph.compile(checkpointer=checkpointer)


class Session:
    """Drive one interview: ``send`` an external event, read ``ctx`` and ``last_trace``."""

    def __init__(self, interview_id: str, graph) -> None:
        self.interview_id = interview_id
        self._graph = graph
        self._config = {"configurable": {"thread_id": interview_id}}

    @classmethod
    def create(cls, interview_id: str, request: InterviewRequest, variant: Variant, ports: Ports,
               rules: TimingRules | None = None, checkpointer: BaseCheckpointSaver | None = None) -> "Session":
        graph = build_graph(Runner(ports, rules or TimingRules()), checkpointer or MemorySaver())
        session = cls(interview_id, graph)
        if graph.get_state(session._config).values:
            raise ValueError(f"session {interview_id!r} already exists: use Session.attach")
        ctx = new_context(interview_id, request, variant)
        graph.invoke({"ctx": ctx.model_dump(mode="json"),
                      "pending": [Start(ts=0).model_dump(mode="json")], "trace": []}, session._config)
        return session

    @classmethod
    def create_from_context(cls, interview_id: str, ctx: InterviewContext, ports: Ports, rules: TimingRules,
                            checkpointer: BaseCheckpointSaver) -> "Session":
        """Start a session from a ready context (v2: ``scheduled``, no event applied, no port called).

        The graph stops at ``wait`` at once, so the runner does not run. ``ValueError`` if it exists.
        """
        session = cls(interview_id, build_graph(Runner(ports, rules), checkpointer))
        if session._graph.get_state(session._config).values:
            raise ValueError(f"session {interview_id!r} already exists: use Session.attach")
        session._graph.invoke({"ctx": ctx.model_dump(mode="json"), "pending": [], "trace": []}, session._config)
        return session

    @classmethod
    def attach(cls, interview_id: str, ports: Ports, checkpointer: BaseCheckpointSaver,
               rules: TimingRules | None = None) -> "Session":
        """Re-open a session from its checkpoints (e.g. after the process crashed)."""
        session = cls(interview_id, build_graph(Runner(ports, rules or TimingRules()), checkpointer))
        if not session._graph.get_state(session._config).values:
            raise ValueError(f"no session {interview_id!r} in this checkpointer")
        return session

    def send(self, event: Event) -> list[dict[str, Any]]:
        if event.type not in EXTERNAL_EVENTS | STORE_EVENTS:
            raise ValueError(f"{event.type!r} is produced by the runner, not sent from outside")
        recovered = self.finish_pending()
        self._graph.invoke(Command(resume=event.model_dump(mode="json")), self._config)
        return recovered + self.last_trace  # the recovered step stays visible in traces and logs

    def finish_pending(self) -> list[dict[str, Any]]:
        """Finish the step a crash (or a failed step) left half done (#30); its trace, ``[]`` if none. Raises if it fails again."""
        if self._graph.get_state(self._config).next != ("step",):
            return []
        self._graph.invoke(None, self._config)
        return self.last_trace

    def pending_event_ids(self) -> set[str]:
        """``event_id`` of the events waiting in a half-done step (in the checkpoint, not applied yet)."""
        state = self._graph.get_state(self._config)
        if state.next != ("step",):
            return set()
        return {e["event_id"] for e in state.values["pending"] if e.get("event_id") is not None}

    @property
    def ctx(self) -> InterviewContext:
        return InterviewContext.model_validate(self._graph.get_state(self._config).values["ctx"])

    @property
    def last_trace(self) -> list[dict[str, Any]]:
        return self._graph.get_state(self._config).values["trace"]

    @property
    def last_webhooks(self) -> list[dict[str, Any]]:
        """The webhooks of the last step (``[]`` for a checkpoint written before the channel existed)."""
        return self._graph.get_state(self._config).values.get("webhooks", [])

    def webhooks_since(self, seq: int) -> list[dict[str, Any]]:
        """Every webhook with ``seq`` above the given one, oldest first, read from the checkpoint history.

        Walks the history newest to oldest and stops once a checkpoint's ``webhook_seq`` is at or below ``seq``.
        ``WebhookHistoryGap`` (a ``RuntimeError``) if a ``seq`` in ``seq+1 .. webhook_seq`` is missing (the
        checkpointer dropped history); it carries what was found.
        """
        newest = self.ctx.webhook_seq
        found: dict[int, dict[str, Any]] = {}
        before: Any = None
        done = newest <= seq
        while not done:
            # a page at a time: the Postgres saver reads the whole list at once, every row with the full ctx blob
            page = list(self._graph.get_state_history(self._config, before=before, limit=_HISTORY_PAGE))
            for snapshot in page:
                values = snapshot.values
                for hook in values.get("webhooks", []):
                    if hook["seq"] > seq:
                        found.setdefault(hook["seq"], hook)
                if values.get("ctx", {}).get("webhook_seq", 0) <= seq:
                    done = True
                    break
            if len(page) < _HISTORY_PAGE:
                done = True
            else:
                before = page[-1].config
        if any(n not in found for n in range(seq + 1, newest + 1)):
            raise WebhookHistoryGap([found[n] for n in sorted(found) if n <= newest])
        return [found[n] for n in range(seq + 1, newest + 1)]
