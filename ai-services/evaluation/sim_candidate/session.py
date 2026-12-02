"""Drive one whole P2 AI-mode Q&A session between the real interview agent and a simulated candidate.

FSM path: the **v2 screening / ai** one the server uses, not the v1 path of ``run --manual --live``. A ``SessionCreate``
body (Backend Python mid, 8 main questions of ``real_trial.QA``, ``skip_coding``, no closing) becomes a ``scheduled``
context (``context_from_spec``) and a ``Session`` (``create_from_context``, in-memory checkpoints, mock ports with the
Interview port replaced). Events sent through ``app.orchestrator.scenario.Driver``:

    CvPlanReady(fixed plan of the persona, ``cv.py``)          (what the store sends in production, before the join)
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

from app.agents.interview_core.detect import admits_unknown, asks_back, detect, no_experience
from app.agents.interview_core.policy import counted_followups, followup_limit
from app.agents.interview_core.scripted import qa_progress
from app.contracts import (
    AgentFailed,
    AgentTurn,
    CandidateJoined,
    CandidateSpoke,
    CvPlanReady,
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
from app.orchestrator.config import InterviewRules, TimingRules
from app.orchestrator.evidence_pack import build_evidence
from app.orchestrator.fsm import asked_main_count, planned_qa
from app.orchestrator.scenario import Driver
from app.orchestrator.store.graph import Session
from app.orchestrator.store.v2_build import context_from_spec
from evaluation.inspector_v2_trial.real_trial import JD, QA, WEIGHTS

from .candidate import type_ok
from .cv import cv_plan, cv_text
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
    """One spoken line. Agent: ``move`` is what the line actually was; candidate: ``answer_type`` is the type drawn.

    Agent lines are labelled by what was said, not by what the model tried: a line with ``main_index`` set is ``main`` (a
    move-on) whatever move the model chose (that is kept in ``attempted_move``); the end of Q&A with no line is
    ``end_qa`` with an empty ``text``. ``choice`` says who decided the line: ``model`` (the model's own pick, including
    its ``next``), ``policy`` (a code rule: the follow-up quota, a fixed line, the next pre-written main question) or
    ``fallback`` (a safe line after the model or the guard failed). A fixed line that carries the model's call ids and no error
    is the model's own choice that a rule rewrote (the thin-answer re-ask replacing its ``next``; its ``hint_request``): it
    stays ``model``; for the re-ask ``move`` is ``next`` (what the model chose) and ``said_move`` the spoken ``answer_reask``. ``quota_used`` / ``quota_limit``: follow-ups already
    counted under the current main question when the agent was asked, and its limit. ``reason`` explains a policy line.

    ``is_followup``: for an agent line, it probes the previous answer (dig, clarify, challenge, lower); for a candidate
    turn, it answers a line that was not a main question. Candidate only: ``type_ok`` (the cheap type check),
    ``du_on_main`` (how many ``du`` answers, this one included, since the last main question) and ``hits`` (what the
    interviewer's own detectors read in the words).
    """

    idx: int
    speaker: Literal["agent", "candidate"]
    text: str
    move: str | None = None
    answer_type: str | None = None
    is_followup: bool = False
    main_index: int | None = None  # agent only: set when the line is a main question
    attempted_move: str | None = None
    said_move: str | None = None  # a model ``next`` that a code rule replaced by a fixed line: the line's own move
    model: str | None = None  # the model that wrote the line (``QuestionDraft.model``), None for a code line
    final_source: str | None = None
    choice: Literal["model", "policy", "fallback"] | None = None
    reason: str | None = None
    quota_used: int | None = None
    quota_limit: int | None = None
    type_ok: bool | None = None
    du_on_main: int | None = None
    hits: list[str] = []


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
        "candidate": {"name": CANDIDATE_NAME, "cv_text": cv_text(persona_id)},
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


MODEL_SOURCES = frozenset({"llm", "llm_regenerated", "next_prewritten"})  # the model chose the line
FALLBACK_SOURCES = frozenset({"safe_fallback", "fixed_fallback", "silent_fallback"})  # a safe line after a failure


def _choice(log) -> str:
    """Who decided the line. A line with a model call behind it and no error is the model's, even when a rule then wrote
    it as a fixed line (``QuestionDraft.llm_call_ids`` are copied onto the thin-answer re-ask and the hint refusal)."""
    if log is None:
        return "policy"
    if log.final_source in FALLBACK_SOURCES:
        return "fallback"
    if log.final_source in MODEL_SOURCES or (log.llm_call_ids and not log.llm_error):
        return "model"
    return "policy"


def _reason(choice: str, move: str, attempted: str | None, used: int | None, limit: int | None) -> str | None:
    """Why a policy line was said: the rule that fired. A move-on says the move it carries (``admits_unknown``,
    ``no_answer``: those rules run before the quota check), else ``quota`` when the follow-up limit is used up, else the
    next pre-written main question."""
    if choice != "policy":
        return None
    if move in ("main", "end_qa"):
        if attempted:
            return attempted
        return "quota" if used is not None and limit is not None and used >= limit else "next_main"
    return move


def _label(log, text: str) -> tuple[str, str | None]:
    """(move, attempted move): what the line was, and the move the model tried when that is not what was said."""
    if log is None:
        return ("unknown" if text else "end_qa"), None
    if log.main_index is not None:
        return "main", log.move or None
    if not text:
        return "end_qa", log.move or None
    return log.move or "unknown", None


def _quota(driver: Driver) -> tuple[int | None, int | None]:
    """Follow-ups counted under the current main question, and the limit, as the policy reads them right now."""
    try:
        p = qa_progress(driver.ctx)
        return len(counted_followups(p.since_main)), followup_limit(p.current_main, InterviewRules())
    except Exception:  # noqa: BLE001 - a number for the report only, never a reason to stop the session
        return None, None


def _agent_line(driver: Driver, job: SlowJob, now: float, turns: list[Turn]) -> Turn | None:
    """Run the pending AI-turn job, apply its result and return the line it added.

    ``None``: the agent said nothing and Q&A goes on (or this was the first turn). When the agent ends Q&A right after a
    candidate answer without a line, that is the reaction to the answer: a turn with empty text and move ``end_qa``.
    """
    before = len(driver.ctx.transcript.turns)
    used, limit = _quota(driver)
    events = driver.session.runner.run_job(driver.ctx, job)
    log, spoken = None, ""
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
    ctx = driver.ctx
    if len(new) > before and new[-1].role == "agent":
        spoken = new[-1].content
    elif not (turns and turns[-1].speaker == "candidate"
              and (ctx.state != InterviewState.in_qa or ctx.qa_end_due is not None)):
        return None
    move, attempted = _label(log, spoken)
    choice = _choice(log)
    said = None
    if choice == "model" and move == "answer_reask":  # the thin-answer rule replaced the model's ``next`` (agent.py)
        said, move, attempted = move, "next", "next"
    return Turn(idx=len(turns), speaker="agent", text=spoken, move=move, is_followup=move in FOLLOW_UP_MOVES,
                main_index=log.main_index if log is not None else None, attempted_move=attempted, said_move=said,
                model=(log.model or None) if log is not None else None,
                final_source=log.final_source if log is not None else None, choice=choice,
                reason=_reason(choice, move, attempted, used, limit), quota_used=used, quota_limit=limit)


def _du_on_main(turns: list[Turn], answer_type: str) -> int:
    """How many ``du`` answers (the new one included) since the last main question."""
    count = 1 if answer_type == "du" else 0
    for t in reversed(turns):
        if t.speaker == "agent" and t.main_index is not None:
            break
        count += t.speaker == "candidate" and t.answer_type == "du"
    return count


def _hits(text: str) -> list[str]:
    """What the interviewer's own detectors read in the candidate's words (for the report, never a decision here)."""
    found = {name for name, hit in (("admits_unknown", admits_unknown(text)), ("no_experience", no_experience(text)),
                                    ("asks_back", asks_back(text))) if hit}
    return sorted(found | set(detect(text)))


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
        driver.send(CvPlanReady(ts=now - 30, plan=cv_plan(persona.id), body_hash=ctx0.create_hash))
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
            if sum(t.speaker == "agent" and bool(t.text) for t in turns) >= max_agent_turns:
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
            text = text.strip()
            turns.append(Turn(idx=len(turns), speaker="candidate", text=text, answer_type=answer_type,
                              is_followup=followup, type_ok=type_ok(answer_type, text),
                              du_on_main=_du_on_main(turns, answer_type), hits=_hits(text)))
            driver.send(CandidateSpoke(ts=now, text=text))
            _hold_ended(driver, now)
        if driver.ctx.state == InterviewState.failed:
            raise _Failed("error", "session failed")
        if not turns:
            raise _Failed("stalled", "Q&A ended before any question")
        evidence = build_evidence(driver.ctx, 1) if status == "ok" else None
    except _Failed as exc:
        status, reason, evidence = exc.status, exc.reason, None
    except Exception as exc:  # noqa: BLE001 - an unexpected failure ends this session with its partial turns, never the run
        status, reason, evidence = "error", type(exc).__name__, None
    ctx = driver.ctx
    return SessionResult(persona=persona.id, run_idx=run_idx, status=status, turns=turns,
                         main_planned=len(planned_qa(ctx)), main_asked=asked_main_count(ctx),
                         evidence=evidence, error=reason)
