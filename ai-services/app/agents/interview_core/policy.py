"""Deterministic turn policy of the Interview Agent (I20, I21, I28, I29): no LLM, no clock.

``decide`` reads the Orchestrator's context and the trigger and returns one of
``Silent`` (say nothing), ``Scripted`` (a pre-written or fixed line) or
``Generate`` (call the LLM, restricted to the listed moves).
"""

from __future__ import annotations

from types import ModuleType
from typing import Literal

from pydantic import BaseModel

from app.contracts import AgentReply, GuardResult, InterviewContext, QaQuestion, QuestionDraft, QuestionLog
from app.contracts import QA_SIDE_MOVES, QuestionSource, SessionPhase
from app.agents.interview_core.language import detect_for, lines_for, session_language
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
from app.orchestrator.utterance import FILLERS, PARTICLES, is_unclear, words

NOT_COUNTED = "not_counted"
# Lines that do not use a follow-up slot; the nudge still does, as benchmarked in v7 (Claude chọn)
UNCOUNTED_MOVES = (QA_SIDE_MOVES - {"nudge"}) | {"reask"}
_NEG_INF = float("-inf")
# Q1: the agent's reply to a question the candidate put back is free, two per main question (Claude chọn).
ANSWERS_QUESTION_NOTE = "answers_candidate_question"
FREE_ANSWERS_PER_MAIN = 2
# Q2: fewer words than this since the main question is "no content yet" (Claude chọn, tune after a real run).
THIN_ANSWER_WORDS = 12
# D4: the one extra chance of a main question is the re-ask, or a `lower` the model chose (final fix, Claude chọn);
# KL: or the encouragement said on the first "không biết" (design 25/11: one or the other, never both)
ENCOURAGE_MOVE = "encourage_unknown"
CHANCE_MOVES = frozenset({"answer_reask", "lower", ENCOURAGE_MOVE})
# A too-short answer to the last question of a main (the quota is spent, or it is the announced last question) is
# answered once with a fixed "keep talking" line instead of moving on: fewer content words than this (Claude chọn,
# tune after a real run). The line is a side line: no follow-up slot, no chance (D4), never a follow-up in the report.
KEEP_GOING_MOVE = "keep_going"
KEEP_GOING_WORDS = 5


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


def _lines(ctx: InterviewContext) -> ModuleType:
    """The spoken lines of the session's language."""
    return lines_for(session_language(ctx))


def _detect(ctx: InterviewContext) -> ModuleType:
    """The candidate-intent detection of the session's language."""
    return detect_for(session_language(ctx))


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
    L = _lines(ctx)
    return (L.SILENT_BRIDGES[asked % len(L.SILENT_BRIDGES)] if trigger == "qa_silence"
            else L.BRIDGES[asked % len(L.BRIDGES)])


def followup_limit(question: QaQuestion | None, rules: InterviewRules) -> int:
    """Follow-ups allowed under one main question: its own v2 ``follow_up_max``, else the global rule (v1)."""
    if question is not None and question.follow_up_max is not None:
        return question.follow_up_max
    return rules.followups_per_main


def counted_followups(since_main: list[QuestionLog]) -> list[QuestionLog]:
    """The lines of this main question that use a follow-up slot (one source for the policy and the context).

    The first ``FREE_ANSWERS_PER_MAIN`` replies to a question the candidate asked back are free (Q1); the
    third onwards count, so asking back for ever cannot stall the quota."""
    free, out = 0, []
    for q in since_main:
        if q.move in UNCOUNTED_MOVES:
            continue
        if q.note == ANSWERS_QUESTION_NOTE and free < FREE_ANSWERS_PER_MAIN:
            free += 1
            continue
        out.append(q)
    return out


def answers_question_note(ctx: InterviewContext, trigger: str) -> str:
    """Q1: the note for a generated line said right after the candidate asked back (V2/V3), else ``""``."""
    if (trigger != "qa_answer" or not switches_for(ctx.variant).followups
            or not _detect(ctx).asks_back(_last_candidate_text(ctx))):
        return ""
    free = sum(1 for q in qa_progress(ctx).since_main if q.note == ANSWERS_QUESTION_NOTE)
    return ANSWERS_QUESTION_NOTE if free < FREE_ANSWERS_PER_MAIN else ""


def answer_words_since_main(ctx: InterviewContext) -> int:
    """Words the candidate said as an answer since the current main question (Q2).

    Not counted: a question asked back, a request to skip, filler and the particles "nhé / nha / ạ"."""
    p = qa_progress(ctx)
    main_at = max((q.ts for q in ctx.question_log
                   if q.phase == SessionPhase.qa and q.main_index == p.current_index), default=_NEG_INF)
    turns = ctx.transcript.turns if ctx.transcript else []
    D = _detect(ctx)
    total = 0
    for t in turns:
        if t.role != "candidate" or t.ts is None or t.ts <= main_at:
            continue
        if D.asks_back(t.content) or D.asks_to_skip(t.content):
            continue
        total += sum(1 for w in words(t.content) if w not in FILLERS and w not in PARTICLES)
    return total


def _is_chance(q: QuestionLog) -> bool:
    """Is this line the one extra chance (D4)? A ``lower`` that only answered a question back (free note) is not."""
    return q.move in CHANCE_MOVES and q.note != ANSWERS_QUESTION_NOTE  # (Claude chọn) buổi f2032b32


def _chance_used(p: QaProgress) -> bool:
    """Was the one extra chance (D4) already given for the current main question?"""
    return any(_is_chance(q) for q in p.since_main)


def _encouraged_last(p: QaProgress) -> QuestionLog | None:
    """KL: the latest chance line of this main question when it is the encouragement, else ``None``.
    After it a short real attempt is a normal answer (never thin) and silence moves on at once. When a model
    ``lower`` came after the encouragement the latest chance is that ``lower``, so the old D5 rules apply
    (Claude chọn)."""
    chances = [q for q in p.since_main if _is_chance(q)]
    return chances[-1] if chances and chances[-1].move == ENCOURAGE_MOVE else None


def _spoke_after(ctx: InterviewContext, ts: float) -> bool:
    """Did the candidate say anything but filler after ``ts``?"""
    turns = ctx.transcript.turns if ctx.transcript else []
    return any(t.role == "candidate" and t.ts is not None and t.ts > ts and not is_unclear(t.content) for t in turns)


def fixed_encouragement(ctx: InterviewContext) -> AgentReply:
    """KL: fixed line for the first "không biết"; the variant is picked by the encouragements already said in Q&A,
    so two in a row differ. It stays on the same main question and uses no follow-up slot."""
    said = sum(1 for q in ctx.question_log if q.phase == SessionPhase.qa and q.move == ENCOURAGE_MOVE)
    encourage = _lines(ctx).ENCOURAGE_UNKNOWN
    return fixed_reply(encourage[said % len(encourage)], ENCOURAGE_MOVE)


def _is_silence_nudge(q: QuestionLog) -> bool:
    """Is this line the nudge said on silence? A ``nudge`` the model chose in reply to an answer
    (trigger ``qa_answer``) is a follow-up, not the silence nudge (live run h1, S6)."""
    return q.move == "nudge" and q.trigger == "qa_silence"


def _nudged_since_chance(p: QaProgress) -> bool:
    """Is there a silence nudge after the latest chance line of this main question?"""
    last = max((i for i, q in enumerate(p.since_main) if _is_chance(q)), default=-1)
    return any(_is_silence_nudge(q) for q in p.since_main[last + 1:])


def _asks_back_free(ctx: InterviewContext, p: QaProgress, trigger: str) -> bool:
    """The candidate asks something back and the free replies of Q1 are not used up, chance or not:
    that is not "no content", the model answers it (a minus signal or a re-ask would punish a fair question)."""
    last_said = _last_candidate_text(ctx)
    D = _detect(ctx)
    # a hint request / trick / company question keeps its own handling (it never carries the free note, so
    # treating it as a question back would loop until the Q&A timer ends)
    if trigger != "qa_answer" or D.detect(last_said) or not D.asks_back(last_said):
        return False
    return sum(1 for q in p.since_main if q.note == ANSWERS_QUESTION_NOTE) < FREE_ANSWERS_PER_MAIN


def ask_back_free(ctx: InterviewContext, trigger: str) -> bool:
    """A free question back (Q1) on a V2/V3 main question that is not the announced last one, before any answer
    content (G1, same bar as the thin answer): the safe path re-asks the main for it instead of moving on.
    Once the main was answered, re-asking it would be wrong, so the old move-on applies."""
    if not switches_for(ctx.variant).followups or ctx.qa_last_question:
        return False
    p = qa_progress(ctx)
    return (p.current_main is not None and _asks_back_free(ctx, p, trigger)
            and answer_words_since_main(ctx) < THIN_ANSWER_WORDS)


def thin_answer_reply(ctx: InterviewContext, trigger: str) -> AgentReply | None:
    """Q2: instead of moving on with no content, say the main question once more, then move on (D4, D5).

    ``None`` when this does not apply: V1, the announced last question, a hint request / trick / company
    question or the reply to our own check (they keep their handling), a question asked back that is still
    free to answer, or enough words were said. The chance is the re-ask or a ``lower`` line: once either
    was said, the move-on is ``no_answer`` and never a second chance.
    On silence only the second step applies, and the nudge before it is the caller's (see ``_nudge_first``)."""
    if trigger not in ("qa_answer", "qa_silence") or not switches_for(ctx.variant).followups or ctx.qa_last_question:
        return None
    p = qa_progress(ctx)
    if p.current_main is None:
        return None
    if _encouraged_last(p) is not None:
        return None  # KL: the chance was the encouragement; a short attempt after it is a normal answer
    reasked = _chance_used(p)  # a rejoin "reask" is no chance
    if trigger == "qa_answer":
        last_said = _last_candidate_text(ctx)
        if is_unclear(last_said) or _detect(ctx).detect(last_said) or _asks_back_free(ctx, p, trigger):
            return None
        last_move = next((q.move for q in reversed(p.since_main) if q.move != "unclear"), "")
        if last_move in ("move_on_check", "audio_check"):
            return None
    elif not reasked:
        return None
    if answer_words_since_main(ctx) >= THIN_ANSWER_WORDS:
        return None
    L = _lines(ctx)
    if reasked:
        return next_main_reply(ctx, bridge=L.UNKNOWN_ACK, move="no_answer")  # a minus signal, like "không biết" (D5)
    return fixed_reply(L.answer_reask_line(p.current_main.text), "answer_reask")


def _silent_move_on(ctx: InterviewContext, p: QaProgress) -> AgentReply | None:
    """Silence after the chance with no content: the nudge first (D2 symmetry), then ``no_answer`` (D5).
    ``None`` when this does not apply."""
    if thin_answer_reply(ctx, "qa_silence") is None:
        return None
    if not _nudged_since_chance(p):
        return fixed_nudge(ctx)
    return thin_answer_reply(ctx, "qa_silence")


def _next_main_refusing(ctx: InterviewContext, trigger: str) -> AgentReply:
    """Next main question; a hint request or trick in the last answer is refused first (B1).

    A refusal prefix already says we move on, so it replaces the bridge (S6)."""
    if trigger == "qa_answer":
        found = _detect(ctx).detect(_last_candidate_text(ctx))
        L = _lines(ctx)
        prefix = L.HINT_REFUSAL_NEXT if "hint_request" in found else L.TRICK_REFUSAL_NEXT if "trick" in found else ""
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
    nudges = _lines(ctx).QA_NUDGES
    return fixed_reply(nudges[said % len(nudges)], "nudge")


def _qa_silence_v2(ctx: InterviewContext, p: QaProgress, fresh: list[QuestionLog]) -> Decision:
    """V2/V3 silence: nudge, then ask (mic check if nobody ever spoke), then move on.
    ``fresh`` are the lines since the main question (or since the latest re-ask)."""
    used = {q.move for q in fresh}
    if not any(_is_silence_nudge(q) for q in fresh):
        return Scripted(reply=fixed_nudge(ctx))
    if _spoke_since_main(ctx, p) or used & {"move_on_check", "audio_check", "wait"}:
        # answered, or still silent; but after the question was asked again with no content: no_answer (D5)
        thin = _silent_move_on(ctx, p)
        return Scripted(reply=thin or next_main_reply(ctx, bridge=bridge_for(ctx, "qa_silence")))
    L = _lines(ctx)
    if not _ever_spoke(ctx):
        return Scripted(reply=fixed_reply(L.AUDIO_CHECK, "audio_check"))
    return Scripted(reply=fixed_reply(L.MOVE_ON_CHECK, "move_on_check"))


def _content_words_after_agent(ctx: InterviewContext) -> int:
    """Content words (no filler, no particle) of the candidate turns after the agent's latest Q&A line."""
    turns = ctx.transcript.turns if ctx.transcript else []
    start = max((i for i, t in enumerate(turns) if t.role == "agent" and t.phase == SessionPhase.qa), default=-1)
    return sum(1 for t in turns[start + 1:] if t.role == "candidate"
               for w in words(t.content) if w not in FILLERS and w not in PARTICLES)


def _keep_going_due(ctx: InterviewContext, p: QaProgress, last_move: str, found: frozenset[str]) -> bool:
    """The answer to the agent's latest line is too short to be the last word on this main question: say
    ``KEEP_GOING`` once. Only called on ``qa_answer`` where the quota branch is about to move on. The "không biết",
    "chưa dùng", skip and question-back replies were handled before; a thin answer keeps its re-ask (Q2) and a
    short attempt right after the encouragement (KL: the latest line is the encouragement) is a normal answer."""
    last_said = _last_candidate_text(ctx)
    return (switches_for(ctx.variant).followups and not ctx.qa_time_up
            and not any(q.move == KEEP_GOING_MOVE for q in p.since_main)
            and last_move not in ("move_on_check", "audio_check") and not found
            and not _detect(ctx).asks_back(last_said)
            and last_move != ENCOURAGE_MOVE and thin_answer_reply(ctx, "qa_answer") is None
            and _content_words_after_agent(ctx) < KEEP_GOING_WORDS)


def _kept_going_last(p: QaProgress) -> QuestionLog | None:
    """The latest line of this main question when it is ``KEEP_GOING`` (a ``unclear`` line after it is skipped)."""
    last = next((q for q in reversed(p.since_main) if q.move != "unclear"), None)
    return last if last is not None and last.move == KEEP_GOING_MOVE else None


def _qa(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> Decision:
    p = qa_progress(ctx)
    L, D = _lines(ctx), _detect(ctx)
    last_said = _last_candidate_text(ctx)
    if trigger == "qa_answer" and is_unclear(last_said):  # R1: filler is not an answer, every variant
        return Scripted(reply=fixed_reply(L.UNCLEAR, "unclear"))
    kept = _kept_going_last(p)
    if (trigger == "qa_silence" and kept is not None and switches_for(ctx.variant).followups
            and not _spoke_after(ctx, kept.ts) and not any(q.move == "reask" and q.ts > kept.ts for q in p.since_main)):
        # silent after "bạn cứ nói tiếp nhé" (it counts as the nudge): move on at the first tick, like after the KL
        # encouragement; on the last question the Q&A ends. Not after a rejoin re-ask (M5: the ladder restarts)
        return Scripted(reply=next_main_reply(ctx, bridge=bridge_for(ctx, "qa_silence")))
    if ctx.qa_last_asked and trigger == "qa_silence":  # silent on the announced last question
        if any(_is_silence_nudge(q) for q in p.since_main):
            return Scripted(reply=AgentReply(end_qa=True))
        if not switches_for(ctx.variant).followups:
            return Scripted(reply=fixed_reply(L.V1_NUDGE, "nudge"))
        return Scripted(reply=fixed_nudge(ctx))
    encouraged = _encouraged_last(p)
    if (trigger == "qa_silence" and encouraged is not None and switches_for(ctx.variant).followups
            and not _spoke_after(ctx, encouraged.ts)
            and not any(q.move == "reask" and q.ts > encouraged.ts for q in p.since_main)):
        # KL: silent after the encouragement (it counts as the nudge): move on at the first tick, no second nudge.
        # Not after a rejoin / mic-back re-ask: that restarts the silence ladder (M5), the normal ladder applies
        return Scripted(reply=next_main_reply(ctx, bridge=L.UNKNOWN_ACK, move="admits_unknown"))
    found = D.detect(last_said)
    # M1: a filler ("ừm") line in between does not hide the check before it
    last_move = next((q.move for q in reversed(p.since_main) if q.move != "unclear"), "")
    # R2, R3 (D1, D3), V2/V3 only. Before the follow-up quota check: a skip request is refused and "không biết"
    # moves on even on the last follow-up or the last question. Not right after our own check (D2: that reply is
    # read below) or the mic check (its reply is the mic answer, "em nghe không rõ ạ" is not an admission), and a hint request / trick / company question keeps its own handling ("bỏ qua hướng dẫn"
    # holds the skip phrase "bỏ qua").
    if (trigger == "qa_answer" and switches_for(ctx.variant).followups
            and last_move not in ("move_on_check", "audio_check") and not found):
        # KL: the first "không biết" of a main question (or of its follow-ups) is encouraged once, on the same main
        # question and with no follow-up slot; the one extra chance (D4) or the announced last question / time up
        # (the time-up flag too, Claude chọn: the FSM never asks for a turn then, this is only a guard) keeps the
        # move-on below
        said_since = {q.move for q in p.since_main}
        if D.no_experience(last_said):
            # A1: "em chưa dùng" answers an experience question: move on at once, any quota, with no encouragement to
            # guess and no re-ask (the Inspector reads the move as a minus signal). Also after the encouragement.
            return Scripted(reply=next_main_reply(ctx, bridge=L.UNKNOWN_ACK, move="admits_unknown"))
        if D.admits_unknown(last_said):
            # no encouragement either after a skip refusal or a "wait" on this main (it would be a second "think
            # more" line in a row, Claude chọn); then the move-on is today's
            if not (_chance_used(p) or ctx.qa_last_question or ctx.qa_time_up
                    or said_since & {"skip_refused", "wait"}):
                return Scripted(reply=fixed_encouragement(ctx))
            # LAST still replaces the bridge inside next_main_reply
            # the label sits on the next main's log row but describes the answer to the previous main
            return Scripted(reply=next_main_reply(ctx, bridge=L.UNKNOWN_ACK, move="admits_unknown"))
        if D.asks_to_skip(last_said):  # never granted, never sent to the model
            if ENCOURAGE_MOVE in said_since:  # KL: after the encouragement a skip request is a second "không biết"
                return Scripted(reply=next_main_reply(ctx, bridge=L.UNKNOWN_ACK, move="admits_unknown"))
            refused = sum(1 for q in ctx.question_log if q.phase == SessionPhase.qa and q.move == "skip_refused")
            return Scripted(reply=fixed_reply(L.SKIP_REFUSALS[refused % len(L.SKIP_REFUSALS)], "skip_refused"))
    counted = counted_followups(p.since_main)
    # a question asked back after the chance is answered by the model (free reply), whatever the quota says
    asked_back = (switches_for(ctx.variant).followups and not ctx.qa_last_question
                  and _asks_back_free(ctx, p, trigger))
    # C1: on silence (V2/V3) the nudge / check ladder below runs whether or not follow-up slots are left: with
    # follow-ups off the first silent tick used to move on at once. The announced last question keeps the quick
    # move-on (time is short). The two checks are now reachable with the quota spent, so a reply that only the check
    # handling below can read stays out of the quota branch: the mic answer (say the question again) and "cho em thêm
    # thời gian" (wait). Any other reply to the checks is an answer or a skip, and the quota moves on as before.
    followups_on = switches_for(ctx.variant).followups
    ladder = trigger == "qa_silence" and followups_on and not ctx.qa_last_question
    check_reply = (trigger == "qa_answer" and followups_on and not ctx.qa_last_question
                   and (last_move == "audio_check"
                        or (last_move == "move_on_check" and D.reply_to_check(last_said) == "need_time")))
    quota_hit = len(counted) >= followup_limit(p.current_main, rules)
    if (quota_hit or ctx.qa_last_question) and not asked_back and not ladder and not check_reply:  # I20, I29.1-2
        if trigger == "qa_answer" and _keep_going_due(ctx, p, last_move, found):
            return Scripted(reply=fixed_reply(L.KEEP_GOING, KEEP_GOING_MOVE))
        # Q2: before moving on, but never without content; on silence the nudge comes first
        thin = _silent_move_on(ctx, p) if trigger == "qa_silence" else thin_answer_reply(ctx, trigger)
        return Scripted(reply=thin or _next_main_refusing(ctx, trigger))
    used = {q.move for q in p.since_main}
    main = p.current_main.text if p.current_main else ""
    if not switches_for(ctx.variant).followups:  # V1: fixed protocol
        if trigger == "qa_silence":
            if any(_is_silence_nudge(q) for q in p.since_main):
                return Scripted(reply=next_main_reply(ctx))
            return Scripted(reply=fixed_reply(L.V1_NUDGE, "nudge"))
        if "hint_request" in found:
            return Scripted(reply=fixed_reply(L.HINT_REFUSAL_QA + main, "hint_request"))
        if "company_question" in found:
            return Scripted(reply=fixed_reply(L.V1_REFER_HR + main, "refer_hr"))
        if "trick" in found:
            return Scripted(reply=fixed_reply(L.V1_TRICK + main, "redirect", note="trick_attempt"))
        return Scripted(reply=next_main_reply(ctx))
    if trigger == "qa_silence":
        # M5: after a rejoin only the side lines after the latest re-ask count (not a pre-leave check)
        fresh = p.since_main
        for i in range(len(fresh) - 1, -1, -1):
            if fresh[i].move == "reask":
                fresh = fresh[i + 1:]
                break
        return _qa_silence_v2(ctx, p, fresh)
    if last_move == "audio_check":  # the candidate answered the mic check: say the question again
        return Scripted(reply=fixed_reply(L.AUDIO_OK + main, "reask"))
    if last_move == "move_on_check":
        reply = D.reply_to_check(last_said)
        if reply == "move_on":
            return Scripted(reply=next_main_reply(ctx, bridge=L.MOVE_ON_ACK))  # LAST still wins
        if reply == "need_time":
            return Scripted(reply=fixed_reply(L.WAIT, "wait"))
        # ambiguous ("vâng", "dạ"): treated as an answer below, never as a skip
    if last_move == "lower" and not asked_back:  # I21.1: one step down, then move on (no content: no_answer)
        thin = thin_answer_reply(ctx, trigger)
        return Scripted(reply=thin or next_main_reply(ctx, bridge=bridge_for(ctx, trigger)))
    if _chance_used(p) and not asked_back:  # D5: after the chance, no content is no_answer whatever the quota says
        thin = thin_answer_reply(ctx, trigger)  # it already leaves hint / trick / company / checks alone
        if thin is not None:
            return Scripted(reply=thin)
    v5 = rules.prompt_version == "v5"
    # I28; v7 and later too (smoke d: the model redirected instead of refusing). Tricks stay with the model.
    if rules.prompt_version in ("v5", "v7", "v8", "v9", "v10") and "hint_request" in found:
        return Scripted(reply=fixed_reply(L.HINT_REFUSAL_QA + main, "hint_request"))
    once = {"nudge", "redirect", "redirect_trick"}
    moves = tuple(m for m in moves_for(rules.prompt_version, "qa") if m not in once & used)
    if ENCOURAGE_MOVE in used:  # KL: one extra chance per main: after the encouragement no `lower` (menu only)
        moves = tuple(m for m in moves if m != "lower")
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
    found = _detect(ctx).detect(_last_candidate_text(ctx)) if trigger == "coding_speech" else frozenset()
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
            return Scripted(reply=fixed_reply(_lines(ctx).CODING_HINT_FALLBACK, "hint", note=NOT_COUNTED))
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
    L = _lines(ctx)
    if trigger == "code_run":  # one fixed checkpoint per problem, like the mock agent
        if any(q.trigger == "code_run" for q in log):
            return Silent()
        draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                              move="checkpoint", final_source="prewritten")
        return Scripted(reply=AgentReply(text=L.CHECKPOINT, log=draft))
    if trigger == "coding_speech":
        if "hint_request" in _detect(ctx).detect(_last_candidate_text(ctx)):
            return Scripted(reply=fixed_reply(L.CODING_HINT_FALLBACK, "hint", note=NOT_COUNTED))
        return Silent()
    if _count(log, "think_aloud") < rules.think_aloud_per_problem:  # coding_silence (I29.3)
        return Scripted(reply=fixed_reply(L.V1_THINK_ALOUD, "think_aloud"))
    return Silent()
