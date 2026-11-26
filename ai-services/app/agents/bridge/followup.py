"""One follow-up decision for the team backend's written screening, made by the live interview policy.

The backend (``evaluator.followup``) hands over one main question and the candidate's answer. This builds a one-turn
``InterviewContext`` (Q&A, one main question, one answer, follow-up quota 1) and asks
``interview_core.LiveInterview.next_turn`` what it would say next. Its move is mapped to a decision:

* a follow-up or clarifying move (``dig``, ``clarify``, ``challenge``, ``lower``, ``rephrase``, ``redirect``) or the
  re-ask of a thin answer (``answer_reask``) -> ``follow_up`` with the line;
* ``encourage_unknown`` -> ``encourage`` with the fixed line;
* anything else (moving on, a refusal, a nudge, a safe fallback, an LLM failure) -> ``none``, no text. The next main
  question's text is never returned.

English: interview_core has no English path (Vietnamese prompts, fixed lines and detectors), so ``lang != "vi"``
returns ``none`` without a model call and the backend uses its own code.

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
    GuardResult,
    HrOverrides,
    InterviewRequest,
    InterviewState,
    QaQuestion,
    QuestionLog,
    QuestionSource,
    SeniorityLevel,
    SessionPhase,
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
_SESSION_ID = "bridge-followup"


class FollowupDecision(BaseModel):
    """What the backend does next: ask ``text``, say it as encouragement, or move on."""

    text: str | None = None
    kind: Literal["follow_up", "encourage", "none"] = "none"


_NONE = FollowupDecision(text=None, kind="none")


def _client() -> LlmClient:
    """A client with its own per-call budget (the cap of one run, not of the process) and the shared call log."""
    from app.orchestrator.adapters.live.session_ports import shared_call_logger

    llm = load_settings()
    return LlmClient(llm, Budget(llm.budget_usd), shared_call_logger())


def _context(question: dict[str, Any], answer: str):
    """Q&A state with the one main question asked and the answer as the candidate's turn."""
    text = str(question["text"]).strip()
    main = QaQuestion(skill=str(question.get("tag") or "") or "chung", text=text,
                      probe=str(question.get("expected") or "").strip(),
                      question_id=str(question.get("id") or "") or None, follow_up_max=FOLLOWUP_MAX)
    request = InterviewRequest(position="vị trí ứng tuyển", jd="", level=SeniorityLevel.junior, scheduled_at=0.0,
                               overrides=HrOverrides(qa_questions=[main]))
    ctx = new_context(_SESSION_ID, request)
    asked = QuestionLog(interview_id=_SESSION_ID, variant=ctx.variant, phase=SessionPhase.qa, turn_index=0, ts=0.0,
                        trigger="qa_start", text=text, source=QuestionSource.prewritten, main_index=0,
                        guard=GuardResult.not_applicable, final_source="prewritten")
    turns = [TranscriptTurn(role="agent", content=text, ts=0.0, phase=SessionPhase.qa),
             TranscriptTurn(role="candidate", content=answer, ts=1.0, phase=SessionPhase.qa)]
    return ctx.model_copy(update={
        "state": InterviewState.in_qa,
        "assignment": AssignmentContract(quiz=[], qa_questions=[main], problems=[]),
        "question_log": [asked], "turn_requested_at": 2.0,
        "transcript": TranscriptContract(interview_id=_SESSION_ID, turns=turns),
    })


def _decision(reply: AgentReply) -> FollowupDecision:
    """Map the agent's reply to a decision; a main question, a fallback line or a failed turn is ``none``."""
    log = reply.log
    text = " ".join((reply.text or "").split())
    if reply.end_qa or not text or log is None:
        return _NONE
    if log.main_index is not None or log.llm_error or log.final_source in _FALLBACKS:
        return _NONE
    if log.move == ENCOURAGE_MOVE:
        return FollowupDecision(text=text, kind="encourage")
    if log.move in _FOLLOW_UP_MOVES:
        return FollowupDecision(text=text, kind="follow_up")
    return _NONE


def decide_followup(question: dict[str, Any], answer: str, lang: str, *,
                    client: LlmClient | None = None) -> FollowupDecision:
    """One follow-up decision for ``answer`` to ``question`` (keys ``id``, ``text``, ``expected``, ``tag``).

    ``none`` on an empty answer, a non-Vietnamese session, an LLM failure or any other error. Blocking (one LLM
    call at most plus the guard): the route runs it in a worker thread under a timeout.
    """
    answer = (answer or "").strip()
    qid = str(question.get("id") or "")
    if not answer or not str(question.get("text") or "").strip() or lang != "vi":
        return _NONE
    try:
        ctx = _context(question, answer)
        agent = LiveInterview(client or _client(), InterviewRules(prompt_version=PROMPT_VERSION,
                                                                    turn_deadline_s=TURN_DEADLINE_S))
        decision = _decision(agent.next_turn(ctx, "qa_answer"))
    except InterviewUnavailable:
        logger.warning("bridge followup: interview unavailable question=%s", qid)
        return _NONE
    except Exception as exc:  # noqa: BLE001 - the backend falls back to its own code on none
        logger.warning("bridge followup: failed question=%s error=%s", qid, type(exc).__name__)
        return _NONE
    return decision
