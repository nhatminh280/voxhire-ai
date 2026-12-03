"""A scripted interviewer for tests and ``--dry``: the Interview port with a fixed list of replies (no model)."""

from app.contracts import AgentReply, GuardResult, InterviewContext, QuestionDraft, QuestionSource


def main_reply(index: int, text: str) -> AgentReply:
    """A pre-written main question, as the real agent says it (``main_index`` set, no move)."""
    return AgentReply(text=text, log=QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                                                   main_index=index, final_source="prewritten"))


def follow_reply(move: str, text: str) -> AgentReply:
    """A line the model chose (a follow-up or a side line) with the given move."""
    return AgentReply(text=text, log=QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed,
                                                   move=move, final_source="llm"))


class ScriptedInterview:
    """Returns the replies in order, one per ``next_turn`` call; ``repeat_last`` repeats the last one for ever.

    Past the end it ends the Q&A part. ``fail_at`` makes that call (0-based) and every later one raise, like a model that is down (the runner's retries fail too).
    """

    def __init__(self, replies: list[AgentReply], repeat_last: bool = False, fail_at: int | None = None) -> None:
        self.replies, self.repeat_last, self.fail_at, self.calls = replies, repeat_last, fail_at, 0

    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply:
        i, self.calls = self.calls, self.calls + 1
        if self.fail_at is not None and i >= self.fail_at:
            raise RuntimeError("scripted interviewer failure")
        if i < len(self.replies):
            return self.replies[i]
        return self.replies[-1] if self.repeat_last and self.replies else AgentReply(end_qa=True)
