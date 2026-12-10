"""Scripted (no LLM) Interview Agent replies shared by the mock and the live agent."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.contracts import (
    AgentReply,
    CodingMode,
    GuardResult,
    InterviewContext,
    QaQuestion,
    QuestionDraft,
    QuestionLog,
    QuestionSource,
    SessionPhase,
)
from app.agents.interview_core.language import Lang, lines_for, session_language
from app.agents.interview_core.speech_text import spoken_brief
from app.orchestrator.fsm import planned_qa

# The problem read aloud at its start (R6): title, one plain sentence, then a pointer to the screen.
_PROBLEM_INTRO: dict[Lang, str] = {
    "vi": ("Bài {n}: {title}. {brief}"
           "Đề chi tiết đã hiện trên màn hình. Bạn có câu hỏi gì về đề không?"),
    "en": ("Problem {n}: {title}. {brief}"
           "The full problem is on your screen. Do you have any questions about it?"),
}


class QaProgress(BaseModel):
    """Where the Q&A stands, read from the question log (stateless, resume-safe)."""

    asked_main: int
    current_main: QaQuestion | None = None
    current_index: int | None = None
    next_main: QaQuestion | None = None
    since_main: list[QuestionLog] = Field(default_factory=list)  # Q&A entries after the last main question


def qa_progress(ctx: InterviewContext) -> QaProgress:
    """A main question is a Q&A log entry with ``main_index`` set."""
    planned = planned_qa(ctx)
    entries = [q for q in ctx.question_log if q.phase == SessionPhase.qa]
    last_at = max((i for i, q in enumerate(entries) if q.main_index is not None), default=None)
    asked = sum(1 for q in entries if q.main_index is not None)
    index = entries[last_at].main_index if last_at is not None else None
    return QaProgress(
        asked_main=asked,
        current_main=planned[index] if index is not None and index < len(planned) else None,
        current_index=index,
        next_main=planned[asked] if asked < len(planned) else None,
        since_main=entries[last_at + 1:] if last_at is not None else entries,
    )


def _draft(**fields: Any) -> QuestionDraft:
    return QuestionDraft(**fields)


def next_main_reply(ctx: InterviewContext, *, bridge: str = "", **draft: Any) -> AgentReply:
    """Say the next pre-written main question, or end the Q&A when none is left.

    ``bridge`` is the short line said before it when moving on (S6); the "last question" prefix replaces it.
    ``draft`` overrides log fields (e.g. ``source=generated, final_source="safe_fallback"``).
    """
    p = qa_progress(ctx)
    if p.next_main is None:
        if draft:
            fields = {"source": QuestionSource.prewritten, "guard": GuardResult.not_applicable, **draft}
            return AgentReply(end_qa=True, log=_draft(**fields))
        return AgentReply(end_qa=True)
    text = (lines_for(session_language(ctx)).LAST if ctx.qa_last_question else bridge) + p.next_main.text
    fields = {"source": QuestionSource.prewritten, "guard": GuardResult.not_applicable,
              "final_source": "prewritten", "main_index": p.asked_main, **draft}
    return AgentReply(text=text, log=_draft(**fields))


def problem_intro_reply(ctx: InterviewContext) -> AgentReply:
    """Read the current coding problem aloud: title, one plain sentence, then point to the screen."""
    problem = ctx.assignment.problems[ctx.problem_index]
    brief = spoken_brief(problem.statement)
    text = _PROBLEM_INTRO[session_language(ctx)].format(n=ctx.problem_index + 1, title=problem.title,
                                                         brief=brief + " " if brief else "")
    return AgentReply(text=text, log=_draft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                                            move="explain", final_source="prewritten"))


def review_reply(ctx: InterviewContext) -> AgentReply:
    """The review question after a submitted problem (complexity, or improvements for a project)."""
    project = ctx.directive.coding_mode == CodingMode.project
    L = lines_for(session_language(ctx))
    return AgentReply(text=L.REVIEW_PROJECT if project else L.REVIEW_DSA,
                      log=_draft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                                 move="review", final_source="prewritten"))


def fixed_reply(text: str, move: str, **draft: Any) -> AgentReply:
    """A fixed sentence (refusal, nudge): no LLM, labelled ``fixed``."""
    fields = {"source": QuestionSource.fixed, "guard": GuardResult.not_applicable,
              "final_source": "fixed", "move": move, **draft}
    return AgentReply(text=text, log=_draft(**fields))
