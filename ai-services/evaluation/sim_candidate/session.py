"""Drive one whole P2 AI-mode Q&A session between the real interview agent and a simulated candidate.

FSM path: the **v2 screening / ai** one the server uses, not the v1 path of ``run --manual --live``. A ``SessionCreate``
body (Backend Python mid, 8 main questions of ``real_trial.QA``, ``skip_coding``, no closing) becomes a ``scheduled``
context (``context_from_spec``) and a ``Session`` (``create_from_context``, in-memory checkpoints, mock ports with the
Interview port replaced). Events sent through ``app.orchestrator.scenario.Driver``:

    CandidateJoined -> PrecheckResult(passed, consent)          (state in_qa, the ``qa_start`` job is recorded)
    loop: run the pending ``agent_turn`` job through ``Runner.run_job`` -> send its ``AgentTurn`` (with the job id, as the
          server's ``JobRunner`` does) -> read the line and its move -> ``CandidateSpoke`` with the answer
    Tick at ``qa_end_due`` when the last answer is held (R5: the Q&A part closes on the first tick after the quiet window)

No network: the Interview port, the answer function and the clock are injected; times are simulated (a fixed number of
seconds per turn), so the part clocks of the FSM never fire. The session ends with ``SessionEvidence`` from
``app.orchestrator.evidence_pack.build_evidence``, the same packing the grader reads in production.
"""

from collections.abc import Callable
from typing import Literal

from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel

from app.contracts import (
    AgentFailed,
    AgentTurn,
    CandidateJoined,
    CandidateSpoke,
    InterviewState,
    PrecheckResult,
    SessionCreate,
    SessionEvidence,
    SlowJob,
    Tick,
    session_body_hash,
)
from app.llm.errors import LlmBudgetExceeded
from app.orchestrator.adapters.mock import mock_ports
from app.orchestrator.config import TimingRules
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.fsm import asked_main_count, planned_qa
from app.orchestrator.scenario import Driver
from app.orchestrator.store.graph import Session
from app.orchestrator.store.v2_build import context_from_spec
from evaluation.inspector_v2_trial.real_trial import JD, QA, WEIGHTS

from .personas import Persona, draw

MAX_AGENT_TURNS = 60  # safety stop per session
# Fixed indices into real_trial.QA: TD, PS, TD, DK, CM, CO, PS, CM -> all five competencies, no repeat / injection item.
MAIN_INDICES: tuple[int, ...] = (0, 2, 3, 4, 6, 7, 8, 11)
SCHEDULED_AT = 1_794_600_000.0  # epoch seconds, inside the body's 1e9..1e10 range
AGENT_S, ANSWER_S = 2.0, 15.0  # simulated seconds an agent line / a candidate answer takes
PRECHECK_CONSENT = True  # test hook: False keeps the session in the device check, so Q&A is never reached
FOLLOW_UP_MOVES = frozenset({"dig", "clarify", "challenge", "lower"})  # model lines that probe the last answer
CANDIDATE_NAME = "Ứng viên giả"  # never copied into the evidence

Status = Literal["ok", "stalled", "turn_cap", "error", "budget"]
AnswerFn = Callable[["Persona", str, str, list["Turn"]], str]


class Turn(BaseModel):
    """One spoken line. Agent: ``move`` is the agent's label of the line. Candidate: ``answer_type`` is the type drawn.

    ``is_followup``: for an agent line, it probes the previous answer (dig, clarify, challenge, lower); for a candidate
    turn, it answers a line that was not a main question.
    """

    idx: int
    speaker: Literal["agent", "candidate"]
    text: str
    move: str | None = None
    answer_type: str | None = None
    is_followup: bool = False
    main_index: int | None = None  # agent only: set when the line is a main question


class SessionResult(BaseModel):
    """What one session left: the turns, how far the plan was covered and the evidence (``ok`` only)."""

    persona: str
    run_idx: int
    status: Status
    turns: list[Turn]
    main_planned: int
    main_asked: int
    evidence: SessionEvidence | None = None
    error: str | None = None  # exception class name or a short reason, never text of a turn


def build_spec(persona_id: str, run_idx: int) -> SessionCreate:
    """The v2 body of one session: the fixed position and plan; only the id differs between sessions."""
    questions = [{"id": f"q{k}", "text": QA[i][1], "competency": QA[i][0], "probe": ""}
                 for k, i in enumerate(MAIN_INDICES, 1)]
    return SessionCreate.model_validate({
        "session_id": f"sim-{persona_id}-{run_idx}", "application_id": "app-sim", "session_type": "screening",
        "mode": "ai", "language": "vi", "scheduled_at": SCHEDULED_AT, "duration_minutes": 30,
        "candidate": {"name": CANDIDATE_NAME, "cv_text": "Backend Python, FastAPI, PostgreSQL"},
        "job": {"position": "Backend Developer", "level": "mid", "jd_text": JD},
        "screening": {"questions": questions, "weights": WEIGHTS},
    })


def pairs(turns: list[Turn]) -> list[tuple[Turn, Turn]]:
    """(candidate turn, the agent's NEXT line): the reaction to each answer. An answer with no next line has none."""
    return [(a, b) for a, b in zip(turns, turns[1:]) if a.speaker == "candidate" and b.speaker == "agent"]


class _Failed(Exception):
    """A session step failed in a way that has a status of its own."""

    def __init__(self, status: Status, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


def _pending_job(driver: Driver) -> SlowJob | None:
    return next((j for j in driver.ctx.pending_jobs if j.kind == "agent_turn"), None)


def _hold_ended(driver: Driver, now: float) -> None:
    """R5: the last answer is held; the Q&A part closes on the first tick at or after ``qa_end_due``."""
    ctx = driver.ctx
    if ctx.state == InterviewState.in_qa and ctx.qa_end_due is not None:
        driver.send(Tick(ts=max(now, ctx.qa_end_due)))


def _agent_line(driver: Driver, job: SlowJob, now: float, turns: list[Turn]) -> Turn | None:
    """Run the pending AI-turn job, apply its result and return the line it added (``None``: the agent said nothing)."""
    ctx_turns = driver.ctx.transcript.turns
    before = len(ctx_turns)
    events = driver.session.runner.run_job(driver.ctx, job)
    log = None
    for event in events:
        if isinstance(event, AgentFailed):
            status = "budget" if event.error.startswith("LlmBudgetExceeded") else "error"
            driver.send(event.model_copy(update={"ts": now}))
            raise _Failed(status, event.error.split(":")[0])
        if isinstance(event, AgentTurn):
            log = event.log
        driver.send(event.model_copy(update={"ts": now}))
    if any(j.job_id == job.job_id for j in driver.ctx.pending_jobs):
        raise _Failed("error", "job not applied")
    new = driver.ctx.transcript.turns
    if len(new) <= before or new[-1].role != "agent":
        return None
    move = (log.move if log is not None else "") or ("main" if log is not None and log.main_index is not None else "")
    return Turn(idx=len(turns), speaker="agent", text=new[-1].content, move=move or "unknown",
                is_followup=move in FOLLOW_UP_MOVES, main_index=log.main_index if log is not None else None)


def run_session(persona: Persona, run_idx: int, interview_port, answer_fn: AnswerFn,
                max_agent_turns: int = MAX_AGENT_TURNS) -> SessionResult:
    """Play one session; never raises for a failed model call (the status says what happened).

    ``interview_port``: anything with ``next_turn(ctx, trigger) -> AgentReply`` (the real ``LiveInterview`` or a
    scripted fake). ``answer_fn(persona, answer_type, agent_text, history)`` returns the candidate's words; the type is
    drawn here by code, from the persona's table for a main question or for any other line.
    """
    spec = build_spec(persona.id, run_idx)
    ports = mock_ports()
    ports.interview = interview_port
    rules = TimingRules()
    ctx0 = context_from_spec(spec, session_body_hash(spec), rules)
    session = Session.create_from_context(spec.session_id, ctx0, ports, rules, MemorySaver())
    driver = Driver(session, clock=SCHEDULED_AT - 1)
    turns: list[Turn] = []
    status: Status = "ok"
    reason: str | None = None
    now = SCHEDULED_AT
    try:
        driver.send(CandidateJoined(ts=now))
        now += 60
        driver.send(PrecheckResult(ts=now, passed=True, consent=PRECHECK_CONSENT))
        if driver.ctx.state != InterviewState.in_qa:
            raise _Failed("stalled", f"never reached Q&A (state {driver.ctx.state.value})")
        while driver.ctx.state == InterviewState.in_qa:
            job = _pending_job(driver)
            if job is None:
                raise _Failed("stalled", "no agent turn pending")
            now += AGENT_S
            line = _agent_line(driver, job, now, turns)
            _hold_ended(driver, now)  # the agent closed the part mid-answer (end_qa): the tick finishes it
            if driver.ctx.state != InterviewState.in_qa:
                if line is not None:
                    turns.append(line)
                break
            if line is None:
                raise _Failed("stalled", "the agent said nothing")
            turns.append(line)
            if sum(t.speaker == "agent" for t in turns) >= max_agent_turns:
                raise _Failed("turn_cap", f"{max_agent_turns} agent turns")
            n_answers = sum(t.speaker == "candidate" for t in turns)
            followup = line.main_index is None
            answer_type = draw(persona, run_idx, n_answers, "followup" if followup else "main")
            try:
                text = answer_fn(persona, answer_type, line.text, list(turns))
            except LlmBudgetExceeded as exc:
                raise _Failed("budget", type(exc).__name__) from exc
            except Exception as exc:  # one failed candidate call ends this session, never the run
                raise _Failed("error", type(exc).__name__) from exc
            if not text.strip():
                raise _Failed("error", "empty candidate answer")
            now += ANSWER_S
            turns.append(Turn(idx=len(turns), speaker="candidate", text=text.strip(), answer_type=answer_type,
                              is_followup=followup))
            driver.send(CandidateSpoke(ts=now, text=text.strip()))
            _hold_ended(driver, now)
        if driver.ctx.state == InterviewState.failed:
            raise _Failed("error", "session failed")
        if not turns:
            raise _Failed("stalled", "Q&A ended before any question")
    except _Failed as exc:
        status, reason = exc.status, exc.reason
    ctx = driver.ctx
    evidence = build_evidence(ctx, 1) if status == "ok" else None
    return SessionResult(persona=persona.id, run_idx=run_idx, status=status, turns=turns,
                         main_planned=len(planned_qa(ctx)), main_asked=asked_main_count(ctx),
                         evidence=evidence, error=reason)
