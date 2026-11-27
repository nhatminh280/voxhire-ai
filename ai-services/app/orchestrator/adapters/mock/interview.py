"""Mock Interview Agent: scripted, deterministic and stateless.

Progress is read from the context (question log, transcript), so a resumed
session continues where it stopped. It shows the V1/V2/V3 difference without an
LLM: V1 asks only pre-written questions; V2/V3 add live follow-ups and
code-anchored questions; V3 sends those through a fake guard that replaces a
line marked as bad (a question that gives the answer away, claim B).
"""

from __future__ import annotations

from app.contracts import (
    AgentReply,
    GuardResult,
    InterviewContext,
    QuestionDraft,
    QuestionSource,
    SessionPhase,
)
from app.agents.interview_core.lines import CHECKPOINT, CLOSING_DEFER, CLOSING_INVITE, LAST, REVIEW_DSA, REVIEW_PROJECT  # noqa: F401 (re-exported for tests)
from app.agents.interview_core.scripted import next_main_reply, problem_intro_reply, review_reply
from app.orchestrator.config import Switches, switches_for

BAD_FOLLOWUP = "Có phải bạn sẽ thêm index cho cột đó đúng không?"  # gives the answer away
SAFE_FOLLOWUP = "Bạn nói cụ thể hơn được không: bạn sẽ kiểm tra điều gì đầu tiên?"
MIN_GAP_S = 120  # at most one live coding question every 2' (I14)

_PRE = {"source": QuestionSource.prewritten, "guard": GuardResult.not_applicable,
        "final_source": "prewritten"}


class MockInterview:
    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply:
        if trigger == "closing_start":
            return AgentReply(text=CLOSING_INVITE, log=QuestionDraft(move="closing_invite", **_PRE))
        if trigger == "closing_answer":  # the scripted agent defers every question to HR
            return AgentReply(text=CLOSING_DEFER, log=QuestionDraft(move="closing_defer", **_PRE))
        if trigger in ("qa_silence", "coding_speech", "coding_silence"):
            return AgentReply()  # the scripted agent has nothing to add on silence or speech
        sw = switches_for(ctx.variant)
        if trigger in ("qa_start", "qa_answer"):
            return self._qa(ctx, trigger, sw)
        return self._coding(ctx, trigger, sw)

    def _qa(self, ctx: InterviewContext, trigger: str, sw: Switches) -> AgentReply:
        asked = [q for q in ctx.question_log if q.phase == SessionPhase.qa]
        last_was_prewritten = bool(asked) and asked[-1].source == QuestionSource.prewritten
        if trigger == "qa_answer" and sw.followups and not ctx.qa_last_question and last_was_prewritten:
            answer = ctx.transcript.turns[-1].content
            if len(answer.split()) < 6:  # short answer: one clarifying follow-up
                return _live(BAD_FOLLOWUP if "index" in answer.lower() else SAFE_FOLLOWUP, "clarify", sw)
        return next_main_reply(ctx)  # also ends the Q&A when nothing is left

    def _coding(self, ctx: InterviewContext, trigger: str, sw: Switches) -> AgentReply:
        if trigger == "problem_start":
            return problem_intro_reply(ctx)
        if trigger == "problem_submitted":
            return review_reply(ctx)
        run = ctx.last_run  # trigger == "code_run"
        if not sw.code_aware:
            here = [q for q in ctx.question_log if q.trigger == "code_run" and q.ts >= ctx.problem_started_at]
            if here:
                return AgentReply()
            return AgentReply(text=CHECKPOINT, log=QuestionDraft(move="checkpoint", **_PRE))
        if any(q.trigger == "code_run" and run.ts - q.ts < MIN_GAP_S for q in ctx.question_log):
            return AgentReply()
        if run.passed < run.total:
            return _live(f"Đang qua {run.passed}/{run.total} test. Bạn nghĩ trường hợp nào đang sai?",
                         "test_fail", sw)
        return _live("Test qua hết rồi. Với input rất lớn thì cách này còn ổn không?", "scale", sw)


def _live(text: str, move: str, sw: Switches) -> AgentReply:
    """A live-generated question; with the guard on (V3) it passes the fake guard first."""
    if not sw.guard:
        return AgentReply(text=text, log=QuestionDraft(source=QuestionSource.generated, move=move,
                                                       guard=GuardResult.off))
    if text == BAD_FOLLOWUP:
        text = SAFE_FOLLOWUP  # the guard blocks the leaking question and says a safe one
    return AgentReply(text=text, log=QuestionDraft(source=QuestionSource.generated, move=move,
                                                   guard=GuardResult.passed))
