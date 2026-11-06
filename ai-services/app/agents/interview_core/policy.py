"""Deterministic turn policy of the Interview Agent (I20, I21, I28, I29): no LLM, no clock.

``decide`` reads the Orchestrator's context and the trigger and returns one of
``Silent`` (say nothing), ``Scripted`` (a pre-written or fixed line) or
``Generate`` (call the LLM, restricted to the listed moves).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from app.contracts import AgentReply, GuardResult, InterviewContext, QuestionDraft, QuestionLog
from app.contracts import QA_SIDE_MOVES, QuestionSource, SessionPhase
from app.agents.interview_core.detect import admits_unknown, asks_to_skip, detect, reply_to_check
from app.agents.interview_core.lines import (
    AUDIO_CHECK,
    AUDIO_OK,
    BRIDGES,
    CHECKPOINT,
    CODING_HINT_FALLBACK,
    HINT_REFUSAL_NEXT,
    HINT_REFUSAL_QA,
    MOVE_ON_ACK,
    MOVE_ON_CHECK,
    QA_NUDGES,
    SILENT_BRIDGES,
    SKIP_REFUSALS,
    TRICK_REFUSAL_NEXT,
    UNCLEAR,
    UNKNOWN_ACK,
    V1_NUDGE,
    V1_REFER_HR,
    V1_THINK_ALOUD,
    V1_TRICK,
    WAIT,
)
from app.agents.interview_core.moves import moves_for
from app.agents.interview_core.scripted import (
    QaProgress,
    fixed_reply,
    next_main_reply,
    problem_intro_reply,
    qa_progress,
    review_reply,
)
from app.orchestrator.config import InterviewRules, switches_for
from app.orchestrator.utterance import is_unclear

NOT_COUNTED = "not_counted"
# Lines that do not use a follow-up slot; the nudge still does, as benchmarked in v7 (Claude chọn)
UNCOUNTED_MOVES = (QA_SIDE_MOVES - {"nudge"}) | {"reask"}
_NEG_INF = float("-inf")


class Silent(BaseModel):
    """The agent says nothing this turn."""


class Scripted(BaseModel):
    """A pre-written or fixed line (no LLM)."""

    reply: AgentReply


class Generate(BaseModel):
    """Call the LLM; it may only choose one of ``moves``."""

    phase: Literal["qa", "code"]
    moves: tuple[str, ...]
    note: str = ""


Decision = Silent | Scripted | Generate


def decide(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> Decision:
    """Pure turn policy: what the agent does for ``trigger`` given ``ctx``."""
    if trigger == "qa_start":
        return Scripted(reply=next_main_reply(ctx))
    if trigger in ("qa_answer", "qa_silence"):
        return _qa(ctx, trigger, rules)
    if trigger == "problem_start":
        return Scripted(reply=problem_intro_reply(ctx))
    if trigger == "problem_submitted":
        return Scripted(reply=review_reply(ctx))
    if trigger in ("code_run", "coding_speech", "coding_silence"):
        return _coding(ctx, trigger, rules)
    raise ValueError(f"unknown interview trigger: {trigger!r}")


def _last_candidate_text(ctx: InterviewContext) -> str:
    turns = ctx.transcript.turns if ctx.transcript else []
    return next((t.content for t in reversed(turns) if t.role == "candidate"), "")


# --- Q&A -------------------------------------------------------------------

def bridge_for(ctx: InterviewContext, trigger: str) -> str:
    """Short line before the next main question when moving on (S6); none for V1 or the last question.

    Picked by the main questions already asked, so two in a row differ; after silence a no-thanks set is used.
    """
    if not switches_for(ctx.variant).followups or ctx.qa_last_question:
        return ""
    asked = qa_progress(ctx).asked_main
    return SILENT_BRIDGES[asked % len(SILENT_BRIDGES)] if trigger == "qa_silence" else BRIDGES[asked % len(BRIDGES)]


def _next_main_refusing(ctx: InterviewContext, trigger: str) -> AgentReply:
    """Next main question; a hint request or trick in the last answer is refused first (B1).

    A refusal prefix already says we move on, so it replaces the bridge (S6)."""
    if trigger == "qa_answer":
        found = detect(_last_candidate_text(ctx))
        prefix = HINT_REFUSAL_NEXT if "hint_request" in found else TRICK_REFUSAL_NEXT if "trick" in found else ""
        if prefix:
            reply = next_main_reply(ctx)
            if reply.text is None:  # Q&A ends: nothing new was said
                return reply
            return reply.model_copy(update={"text": prefix + reply.text})  # log unchanged: the new main question
    return next_main_reply(ctx, bridge=bridge_for(ctx, trigger))


def _spoke_since_main(ctx: InterviewContext, p: QaProgress) -> bool:
    """Did the candidate answer after the current main question? Filler is not an answer."""
    main_at = max((q.ts for q in ctx.question_log
                   if q.phase == SessionPhase.qa and q.main_index == p.current_index), default=_NEG_INF)
    turns = ctx.transcript.turns if ctx.transcript else []
    return any(t.role == "candidate" and t.ts > main_at and not is_unclear(t.content) for t in turns)


def _ever_spoke(ctx: InterviewContext) -> bool:
    """Any sound at all proves the mic works, so filler counts here."""
    return any(t.role == "candidate" for t in (ctx.transcript.turns if ctx.transcript else []))


def fixed_nudge(ctx: InterviewContext) -> AgentReply:
    """Fixed silence nudge (S5): the variant is picked by the nudges already said in Q&A, so none repeats."""
    said = sum(1 for q in ctx.question_log if q.phase == SessionPhase.qa and q.move == "nudge")
    return fixed_reply(QA_NUDGES[said % len(QA_NUDGES)], "nudge")


def _qa_silence_v2(ctx: InterviewContext, p: QaProgress, used: set[str]) -> Decision:
    """V2/V3 silence: nudge, then ask (mic check if nobody ever spoke), then move on."""
    if "nudge" not in used:
        return Scripted(reply=fixed_nudge(ctx))
    if _spoke_since_main(ctx, p) or used & {"move_on_check", "audio_check", "wait"}:
        return Scripted(reply=next_main_reply(ctx, bridge=bridge_for(ctx, "qa_silence")))  # answered, or still silent
    if not _ever_spoke(ctx):
        return Scripted(reply=fixed_reply(AUDIO_CHECK, "audio_check"))
    return Scripted(reply=fixed_reply(MOVE_ON_CHECK, "move_on_check"))


def _qa(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> Decision:
    p = qa_progress(ctx)
    last_said = _last_candidate_text(ctx)
    if trigger == "qa_answer" and is_unclear(last_said):  # R1: filler is not an answer, every variant
        return Scripted(reply=fixed_reply(UNCLEAR, "unclear"))
    if ctx.qa_last_asked and trigger == "qa_silence":  # silent on the announced last question
        if any(q.move == "nudge" for q in p.since_main):
            return Scripted(reply=AgentReply(end_qa=True))
        if not switches_for(ctx.variant).followups:
            return Scripted(reply=fixed_reply(V1_NUDGE, "nudge"))
        return Scripted(reply=fixed_nudge(ctx))
    found = detect(last_said)
    # M1: a filler ("ừm") line in between does not hide the check before it
    last_move = next((q.move for q in reversed(p.since_main) if q.move != "unclear"), "")
    # R2, R3 (D1, D3), V2/V3 only. Before the follow-up quota check: a skip request is refused and "không biết"
    # moves on even on the last follow-up or the last question. Not right after our own check (D2: that reply is
    # read below) or the mic check (its reply is the mic answer, "em nghe không rõ ạ" is not an admission), and a hint request / trick / company question keeps its own handling ("bỏ qua hướng dẫn"
    # holds the skip phrase "bỏ qua").
    if (trigger == "qa_answer" and switches_for(ctx.variant).followups
            and last_move not in ("move_on_check", "audio_check") and not found):
        if admits_unknown(last_said):  # LAST still replaces the bridge inside next_main_reply
            # the label sits on the next main's log row but describes the answer to the previous main
            return Scripted(reply=next_main_reply(ctx, bridge=UNKNOWN_ACK, move="admits_unknown"))
        if asks_to_skip(last_said):  # never granted, never sent to the model
            refused = sum(1 for q in ctx.question_log if q.phase == SessionPhase.qa and q.move == "skip_refused")
            return Scripted(reply=fixed_reply(SKIP_REFUSALS[refused % len(SKIP_REFUSALS)], "skip_refused"))
    counted = [q for q in p.since_main if q.move not in UNCOUNTED_MOVES]
    if len(counted) >= rules.followups_per_main or ctx.qa_last_question:  # I20, I29.1-2
        return Scripted(reply=_next_main_refusing(ctx, trigger))
    used = {q.move for q in p.since_main}
    main = p.current_main.text if p.current_main else ""
    if not switches_for(ctx.variant).followups:  # V1: fixed protocol
        if trigger == "qa_silence":
            if "nudge" in used:
                return Scripted(reply=next_main_reply(ctx))
            return Scripted(reply=fixed_reply(V1_NUDGE, "nudge"))
        if "hint_request" in found:
            return Scripted(reply=fixed_reply(HINT_REFUSAL_QA + main, "hint_request"))
        if "company_question" in found:
            return Scripted(reply=fixed_reply(V1_REFER_HR + main, "refer_hr"))
        if "trick" in found:
            return Scripted(reply=fixed_reply(V1_TRICK + main, "redirect", note="trick_attempt"))
        return Scripted(reply=next_main_reply(ctx))
    if trigger == "qa_silence":
        # M5: after a rejoin only the side lines after the latest re-ask count (not a pre-leave check)
        fresh = p.since_main
        for i in range(len(fresh) - 1, -1, -1):
            if fresh[i].move == "reask":
                fresh = fresh[i + 1:]
                break
        return _qa_silence_v2(ctx, p, {q.move for q in fresh})
    if last_move == "audio_check":  # the candidate answered the mic check: say the question again
        return Scripted(reply=fixed_reply(AUDIO_OK + main, "reask"))
    if last_move == "move_on_check":
        reply = reply_to_check(last_said)
        if reply == "move_on":
            return Scripted(reply=next_main_reply(ctx, bridge=MOVE_ON_ACK))  # LAST still wins
        if reply == "need_time":
            return Scripted(reply=fixed_reply(WAIT, "wait"))
        # ambiguous ("vâng", "dạ"): treated as an answer below, never as a skip
    if last_move == "lower":  # I21.1: one step down, then move on
        return Scripted(reply=next_main_reply(ctx, bridge=bridge_for(ctx, trigger)))
    v5 = rules.prompt_version == "v5"
    # I28; v7 too (smoke d: the model redirected instead of refusing). Tricks stay with the model.
    if rules.prompt_version in ("v5", "v7") and "hint_request" in found:
        return Scripted(reply=fixed_reply(HINT_REFUSAL_QA + main, "hint_request"))
    once = {"nudge", "redirect", "redirect_trick"}
    moves = tuple(m for m in moves_for(rules.prompt_version, "qa") if m not in once & used)
    return Generate(phase="qa", moves=moves, note="trick_attempt" if v5 and "trick" in found else "")


# --- Coding ----------------------------------------------------------------

def _problem_log(ctx: InterviewContext) -> list[QuestionLog]:
    start = ctx.problem_started_at if ctx.problem_started_at is not None else _NEG_INF
    return [q for q in ctx.question_log
            if q.phase in (SessionPhase.coding, SessionPhase.project) and q.ts >= start]


def _count(log: list[QuestionLog], move: str, counted_only: bool = False) -> int:
    return sum(1 for q in log if q.move == move and not (counted_only and q.note == NOT_COUNTED))


def _gap_passed(ctx: InterviewContext, log: list[QuestionLog], rules: InterviewRules) -> bool:
    """Has coding_min_gap_s passed since the latest generated question of this problem?"""
    generated = [q.ts for q in log if q.source == QuestionSource.generated]
    if not generated or ctx.turn_requested_at is None:
        return True
    return ctx.turn_requested_at - max(generated) >= rules.coding_min_gap_s


def _coding(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> Decision:
    log = _problem_log(ctx)
    if not switches_for(ctx.variant).code_aware:
        return _coding_v1(ctx, trigger, rules, log)
    hints_left = _count(log, "hint", counted_only=True) < rules.hints_per_problem
    v5 = rules.prompt_version == "v5"
    found = detect(_last_candidate_text(ctx)) if trigger == "coding_speech" else frozenset()
    if trigger == "code_run":
        if not _gap_passed(ctx, log, rules):
            return Silent()
        return _generate_code(log, rules, "")
    if trigger == "coding_speech":
        # B4: Whisper bỏ "?", nên mọi lời có chữ đều được đáp, không chờ 120 s (Claude chọn);
        # tiếng đệm lúc đang code là đang nghĩ nên im.
        if is_unclear(_last_candidate_text(ctx)):
            return Silent()
        if v5 and "hint_request" in found and not hints_left:
            return Scripted(reply=fixed_reply(CODING_HINT_FALLBACK, "hint", note=NOT_COUNTED))
        return _generate_code(log, rules, "trick_attempt" if v5 and "trick" in found else "")
    # coding_silence
    last_spoke = ctx.last_candidate_at if ctx.last_candidate_at is not None else _NEG_INF
    started = ctx.problem_started_at if ctx.problem_started_at is not None else _NEG_INF
    code_at = ctx.latest_code_at if ctx.latest_code_at is not None else _NEG_INF
    if code_at > max(last_spoke, started) and _count(log, "think_aloud") < rules.think_aloud_per_problem:
        return Generate(phase="code", moves=("think_aloud",))
    if _count(log, "nudge") < rules.coding_nudges_per_problem:
        return Generate(phase="code", moves=("nudge",))
    return Silent()


def _generate_code(log: list[QuestionLog], rules: InterviewRules, note: str) -> Decision:
    """All code moves minus the ones whose per-problem quota is used up; none left: silent."""
    drop: set[str] = set()
    if _count(log, "hint", counted_only=True) >= rules.hints_per_problem:
        drop.add("hint")
    if _count(log, "think_aloud") >= rules.think_aloud_per_problem:
        drop.add("think_aloud")
    if _count(log, "nudge") >= rules.coding_nudges_per_problem:
        drop.add("nudge")
    moves = tuple(m for m in moves_for(rules.prompt_version, "code") if m not in drop)
    return Generate(phase="code", moves=moves, note=note) if moves else Silent()


def _coding_v1(ctx: InterviewContext, trigger: str, rules: InterviewRules, log: list[QuestionLog]) -> Decision:
    if trigger == "code_run":  # one fixed checkpoint per problem, like the mock agent
        if any(q.trigger == "code_run" for q in log):
            return Silent()
        draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                              move="checkpoint", final_source="prewritten")
        return Scripted(reply=AgentReply(text=CHECKPOINT, log=draft))
    if trigger == "coding_speech":
        if "hint_request" in detect(_last_candidate_text(ctx)):
            return Scripted(reply=fixed_reply(CODING_HINT_FALLBACK, "hint", note=NOT_COUNTED))
        return Silent()
    if _count(log, "think_aloud") < rules.think_aloud_per_problem:  # coding_silence (I29.3)
        return Scripted(reply=fixed_reply(V1_THINK_ALOUD, "think_aloud"))
    return Silent()
