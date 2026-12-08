"""One follow-up decision for the team backend's written screening, made by the live interview policy.

The backend (``evaluator.followup``) hands over one main question and the candidate's answer. This builds a one-turn
``InterviewContext`` (Q&A, one main question, one answer, follow-up quota 1) and asks
``interview_core.LiveInterview.next_turn`` what it would say next. Its move is mapped to a decision:

* a follow-up or clarifying move (``dig``, ``clarify``, ``challenge``, ``lower``, ``rephrase``, ``redirect``) or the
  re-ask of a thin answer (``answer_reask``) -> ``follow_up`` with the line;
* ``encourage_unknown`` -> ``encourage`` with the fixed line;
* anything else (moving on, a refusal, a nudge) -> ``none``, no text. The next main question's text is never
  returned.

``reason`` tells the backend whether to trust the answer: ``decided`` (a real decision, ``none`` included), or
``unavailable`` (LLM error, timeout, any exception) / ``unsupported_lang`` (neither Vietnamese nor English): the
backend then runs its own code.

English (R2): interview_core follows the session language (English prompt, fixed lines and detectors), so an
``en`` decision is made the same way on an English context. Any other language returns ``none`` without a model
call and the backend uses its own code.

Logs carry counts and ids only, never candidate words.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel

from app.agents.interview_core.agent import InterviewUnavailable, LiveInterview
from app.agents.interview_core.policy import ENCOURAGE_MOVE
from app.contracts import (
    AgentReply,
    AssignmentContract,
    CandidateInfo,
    GuardResult,
    HrOverrides,
    InterviewRequest,
    InterviewState,
    JobInfo,
    QaQuestion,
    QuestionLog,
    QuestionSource,
    ScoreColumn,
    ScreeningBlock,
    SeniorityLevel,
    SessionCreate,
    SessionMode,
    SessionPhase,
    SessionQuestion,
    SessionType,
    TranscriptContract,
    TranscriptTurn,
)
from app.llm.budget import Budget
from app.llm.client import LlmClient
from app.llm.settings import load_settings
from app.orchestrator.config import InterviewRules
from app.orchestrator.fsm import new_context

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v10"
FOLLOWUP_MAX = 1  # the backend keeps the session budget; the bridge decides one answer
# generate() starts a call only while >= 4 s of the turn are left (MIN_CALL_WINDOW_S): 5 s allows the first call and a
# retry only after a fast failure (< 1 s); the route's 4.5 s timeout is the hard limit
TURN_DEADLINE_S = 5.0
_FOLLOW_UP_MOVES = frozenset({"dig", "clarify", "challenge", "lower", "rephrase", "redirect", "answer_reask"})
_FALLBACKS = frozenset({"safe_fallback", "silent_fallback"})
_SESSION_ID = "bridge-followup"  # prefix of the call-log interview id; the question id follows
_LANGS = ("vi", "en")
_POSITION = {"vi": "vị trí ứng tuyển", "en": "the open position"}  # when the backend sends no position
_SKILL = {"vi": "chung", "en": "general"}  # when the question has no tag


class FollowupDecision(BaseModel):
    """What the backend does next: ask ``text``, say it as encouragement, or move on.

    ``reason``: ``decided`` (every real decision, a move-on ``none`` and an empty answer included), ``unavailable``
    (LLM error, timeout, any exception) or ``unsupported_lang`` (neither vi nor en). The backend falls back to its own
    code only when ``reason != "decided"``.
    """

    text: str | None = None
    kind: Literal["follow_up", "encourage", "none"] = "none"
    reason: Literal["decided", "unavailable", "unsupported_lang"] = "decided"


def _none(reason: Literal["decided", "unavailable", "unsupported_lang"] = "decided") -> FollowupDecision:
    return FollowupDecision(text=None, kind="none", reason=reason)


def _client() -> LlmClient:
    """A client with its own per-call budget (the cap of one run, not of the process) and the shared call log."""
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    llm = load_settings()
    return LlmClient(llm, Budget(llm.budget_usd), shared_call_logger())


def _english_spec() -> SessionCreate:
    """A spec that only carries the language: interview_core reads nothing else from ``ctx.spec`` (the question,
    position and level live in the request and the assignment, as for a Vietnamese decision). Its other required
    fields hold placeholders. A Vietnamese decision keeps the v1 context (no spec), exactly as before."""
    return SessionCreate(
        session_id=_SESSION_ID, application_id=_SESSION_ID, session_type=SessionType.screening,
        mode=SessionMode.ai, language="en", scheduled_at=1e9, duration_minutes=1,
        candidate=CandidateInfo(name="candidate"), job=JobInfo(position="position", level="junior", jd_text="-"),
        screening=ScreeningBlock(questions=[SessionQuestion(id="q", text="-", competency=ScoreColumn.technical_depth)]),
    )


def _context(question: dict[str, Any], answer: str, position: str | None = None, lang: str = "vi"):
    """Q&A state with the one main question asked and the answer as the candidate's turn, in ``lang``."""
    text = str(question["text"]).strip()
    main = QaQuestion(skill=str(question.get("tag") or "") or _SKILL[lang], text=text,
                      probe=str(question.get("expected") or "").strip(),
                      question_id=str(question.get("id") or "") or None, follow_up_max=FOLLOWUP_MAX)
    sid = f"{_SESSION_ID}:{question.get('id') or ''}"
    request = InterviewRequest(position=" ".join((position or "").split()) or _POSITION[lang], jd="", level=SeniorityLevel.junior, scheduled_at=0.0,
                               overrides=HrOverrides(qa_questions=[main]))
    ctx = new_context(sid, request)
    asked = QuestionLog(interview_id=sid, variant=ctx.variant, phase=SessionPhase.qa, turn_index=0, ts=0.0,
                        trigger="qa_start", text=text, source=QuestionSource.prewritten, main_index=0,
                        guard=GuardResult.not_applicable, final_source="prewritten")
    turns = [TranscriptTurn(role="agent", content=text, ts=0.0, phase=SessionPhase.qa),
             TranscriptTurn(role="candidate", content=answer, ts=1.0, phase=SessionPhase.qa)]
    update = {
        "state": InterviewState.in_qa,
        "assignment": AssignmentContract(quiz=[], qa_questions=[main], problems=[]),
        "question_log": [asked], "turn_requested_at": 2.0,
        "transcript": TranscriptContract(interview_id=sid, turns=turns),
    }
    if lang == "en":
        update["spec"] = _english_spec()
    return ctx.model_copy(update=update)


def _decision(reply: AgentReply) -> FollowupDecision:
    """Map the agent's reply to a decision. A failed LLM turn is ``none`` / ``unavailable``; a guard-blocked
    fallback line, a main question, a move-on or any other move is ``none`` / ``decided``."""
    log = reply.log
    if log is not None and log.llm_error:
        return _none("unavailable")
    if log is not None and log.final_source in _FALLBACKS:  # the guard blocked the drafts: no follow-up, decided
        return _none()
    text = " ".join((reply.text or "").split())
    if reply.end_qa or not text or log is None or log.main_index is not None:
        return _none()
    if log.move == ENCOURAGE_MOVE:
        return FollowupDecision(text=text, kind="encourage")
    if log.move in _FOLLOW_UP_MOVES:
        return FollowupDecision(text=text, kind="follow_up")
    return _none()


def decide_followup(question: dict[str, Any], answer: str, lang: str, *, position: str | None = None,
                    client: LlmClient | None = None) -> FollowupDecision:
    """One follow-up decision for ``answer`` to ``question`` (keys ``id``, ``text``, ``expected``, ``tag``).

    ``position`` (the role being hired, optional) goes into the model's context. ``none`` with ``reason`` ``decided``
    on an empty answer; ``unsupported_lang`` for a session neither Vietnamese nor English; ``unavailable`` on an LLM failure, an empty question or any other error. Blocking (one LLM
    call at most plus the guard): the route runs it in a worker thread under a timeout.
    """
    answer = (answer or "").strip()
    qid = str(question.get("id") or "")
    if not answer:
        return _none()
    if lang not in _LANGS:
        return _none("unsupported_lang")
    if not str(question.get("text") or "").strip():
        return _none("unavailable")
    try:
        ctx = _context(question, answer, position, lang)
        agent = LiveInterview(client or _client(), InterviewRules(prompt_version=PROMPT_VERSION,
                                                                    turn_deadline_s=TURN_DEADLINE_S))
        decision = _decision(agent.next_turn(ctx, "qa_answer"))
    except InterviewUnavailable:
        logger.warning("bridge followup: interview unavailable question=%s", qid)
        return _none("unavailable")
    except Exception as exc:  # noqa: BLE001 - the backend falls back to its own code on none
        logger.warning("bridge followup: failed question=%s error=%s", qid, type(exc).__name__)
        return _none("unavailable")
    return decision
