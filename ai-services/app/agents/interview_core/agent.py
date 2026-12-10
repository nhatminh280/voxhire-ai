"""The live Interview Agent: policy, generation, guard, regeneration and safe lines.

Same port as the mock (``next_turn(ctx, trigger) -> AgentReply``). Stateless:
everything it needs is read from the context. One ``TurnBudget`` per turn is
shared by generation, regeneration and guard calls (I29.5).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from app.contracts import (
    AgentReply,
    GuardResult,
    InterviewContext,
    QuestionDraft,
    QuestionSource,
    SessionPhase,
)
from app.agents.interview_core.context import build_context
from app.agents.interview_core.generate import MIN_CALL_WINDOW_S, GenerationFailed, TurnBudget, generate
from app.agents.interview_core.guard import GuardOutcome, run_guard
from app.agents.interview_core.language import Lang, detect_for, lines_for, session_language
from app.agents.interview_core.lines import REGEN_REASONS
from app.agents.interview_core.moves import KIND_MOVES, has_focus, has_kinds, turn_model
from app.agents.interview_core.policy import (
    Generate, Scripted, Silent, ANSWERS_QUESTION_NOTE, ask_back_free, answers_question_note, bridge_for, decide,
    thin_answer_reply,
)
from app.agents.interview_core.prompts import load_interview_prompt
from app.agents.interview_core.scripted import fixed_reply, next_main_reply, qa_progress
from app.llm.client import LlmClient
from app.orchestrator.config import InterviewRules, switches_for
from app.orchestrator.fsm.common import _bare_line

logger = logging.getLogger(__name__)
_ERROR_TYPE = re.compile(r"(?:^|; )(Llm\w{1,30}):")  # "Type: text; Type: text" -> type names only

TAIL = "\n\nHãy chọn nước đi và câu nói tiếp theo của bạn."
_TAIL: dict[Lang, str] = {"vi": TAIL, "en": "\n\nChoose your move and your next line."}
_GENERATED = QuestionSource.generated


class InterviewUnavailable(Exception):
    """Too many LLM-failed turns in a row: the runner retries, then fails the session."""


class ClosingAnswer(BaseModel):
    """The agent's reply to a candidate question in the closing part."""

    answer: str = ""
    done: bool = False  # the candidate has no more questions: close the interview


_CLOSING_SYS = """Bạn là người phỏng vấn của công ty, đang ở PHẦN CUỐI buổi phỏng vấn: ứng viên đặt câu hỏi.
Quy tắc:
- Chỉ trả lời bằng các THÔNG TIN CÔNG TY bên dưới. Không bịa lương, phúc lợi, ngày tháng, kết quả phỏng vấn
  hay bất kỳ điều gì không có trong danh sách.
- Câu hỏi không có trong thông tin: nói bộ phận nhân sự sẽ phản hồi qua email.
- Nói tự nhiên, tối đa 2 câu, xưng "mình", gọi "bạn", rồi hỏi "Bạn còn câu hỏi nào khác không?".
- Nếu ứng viên nói đã hết câu hỏi: answer là một câu cảm ơn ngắn và done=true.
Trả về JSON: {"answer": "...", "done": false}"""

_CLOSING_SYS_EN = """You are the company's interviewer, in the FINAL PART of the interview: the candidate asks
questions.
Rules:
- Answer only from the COMPANY FACTS below. Do not make up salary, benefits, dates, interview results
  or anything else that is not in the list.
- A question the facts do not cover: say the HR team will get back to the candidate by email.
- Speak naturally, at most 2 sentences, as "I" to "you", then ask "Do you have any other questions?".
- If the candidate says they have no more questions: answer is one short thank-you sentence and done=true.
Always reply in English.
Return JSON: {"answer": "...", "done": false}"""

# The closing call in each session language: system prompt, speaker names, the no-facts line and the user message
_CLOSING: dict[Lang, dict[str, str]] = {
    "vi": {"system": _CLOSING_SYS, "candidate": "Ứng viên", "agent": "Bạn",
           "no_facts": "(không có — mọi câu hỏi đều chuyển cho HR)",
           "user": "THÔNG TIN CÔNG TY:\n{known}\n\nHỘI THOẠI:\n{talk}"},
    "en": {"system": _CLOSING_SYS_EN, "candidate": "Candidate", "agent": "You",
           "no_facts": "(none: every question goes to HR)",
           "user": "COMPANY FACTS:\n{known}\n\nCONVERSATION:\n{talk}"},
}

# Told to the model in an English session when the guard blocks its draft (same codes as ``lines.REGEN_REASONS``)
_REGEN_REASONS_EN: dict[str, str] = {
    "too_long": "the line is too long, say it shorter (at most 35 words)",
    "not_one_question": "the line must have exactly one question mark, that is exactly one question",
    "imperative": "do not open with a command such as \"Please explain\", ask naturally",
    "personal_topic": "the line touches the candidate's private life, ask only about their professional skills",
    "repeats_earlier": "the line is almost the same as a question already asked, ask about something else",
    "move_not_allowed": "this move is not allowed at the current step, choose another move",
    "calls_em": "address the candidate as \"you\"",
    "code_symbols": "the line is read aloud, so do not use code symbols, say it in words",
    "llm": "the checker found the line breaks a questioning rule (for example hinting at the answer or leading)",
    "wrong_language": "the line is not in English, the interview is conducted in English",
}
_REGEN: dict[Lang, tuple[dict[str, str], str]] = {
    "vi": (REGEN_REASONS, "Câu vừa rồi bị chặn vì: {reasons}. Hãy chọn lại nước đi và viết câu khác tránh các lỗi đó."),
    "en": (_REGEN_REASONS_EN, "Your last line was blocked because: {reasons}. "
                              "Choose your move again and write a different line that avoids these problems."),
}


class LiveInterview:
    """LLM-backed Interview Agent behind the Interview port."""

    def __init__(
        self,
        client: LlmClient,
        rules: InterviewRules | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client = client
        self._rules = rules or InterviewRules()
        self._clock = clock

    def next_turn(self, ctx: InterviewContext, trigger: str) -> AgentReply:
        """What the agent says next (or nothing) for ``trigger``."""
        if trigger == "closing_start":
            return fixed_reply(lines_for(session_language(ctx)).CLOSING_INVITE, "closing_invite")
        if trigger == "closing_answer":
            return self._closing_answer(ctx)
        budget = TurnBudget(self._rules, self._clock)
        decision = decide(ctx, trigger, self._rules)
        if isinstance(decision, Silent):
            return AgentReply()
        if isinstance(decision, Scripted):
            reply = decision.reply
            if reply.log is not None:
                reply.log.prompt_version = self._rules.prompt_version
            return reply
        return self._generate_turn(ctx, trigger, decision, budget)

    # --- generated turn -----------------------------------------------------

    def _generate_turn(
        self, ctx: InterviewContext, trigger: str, decision: Generate, budget: TurnBudget
    ) -> AgentReply:
        rules = self._rules
        lang = session_language(ctx)
        context_text = build_context(ctx, trigger, rules)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": load_interview_prompt(rules.prompt_version, decision.phase, lang)},
            {"role": "user", "content": context_text + _TAIL[lang]},
        ]
        turn_type = turn_model(decision.moves, has_kinds(rules.prompt_version, decision.phase),
                               has_focus(rules.prompt_version, decision.phase))
        only = decision.moves[0] if len(decision.moves) == 1 else ""
        base: dict[str, Any] = {
            "source": _GENERATED, "prompt_version": rules.prompt_version,
            "context_text": context_text, "note": decision.note or answers_question_note(ctx, trigger),
        }  # Q1: a reply to a question the candidate asked back is free in the follow-up quota
        try:
            gen = generate(self._client, rules.generation_agents, messages, turn_type,
                           ctx.interview_id, budget)
        except GenerationFailed as exc:
            if self._failed_in_a_row(ctx) + 1 >= rules.consecutive_failures_to_fail:
                raise InterviewUnavailable(str(exc)) from exc
            fields = {**base, "move": only, "llm_error": str(exc), "llm_call_ids": exc.call_ids,
                      "gen_latency_s": exc.latency_s, "note": decision.note}
            return self._safe(ctx, trigger, decision.phase, fields, GuardResult.passed)

        first_draft = gen.answer.question
        guard_on = switches_for(ctx.variant).guard
        earlier = _earlier_questions(ctx, decision.phase)
        call_ids = list(gen.call_ids)
        gen_latency = gen.latency_s
        guard_latency: float | None = None
        block_reasons: list[str] = []
        first_reasons: list[str] = []
        guard_errors: list[str] = []
        regenerated = False

        while True:
            move, text = gen.answer.move, gen.answer.question
            kind = getattr(gen.answer, "kind", None) if move in KIND_MOVES else None  # v8+ only
            fields = {**base, "move": move, "kind": kind, "draft_text": first_draft, "model": gen.record.model,
                      "llm_call_ids": call_ids, "gen_latency_s": gen_latency,
                      "guard_latency_s": guard_latency, "guard_error": "; ".join(guard_errors),
                      "guard_reasons": list(first_reasons)}
            if move == "redirect_trick":
                fields["note"] = "trick_attempt"
            if move == "hint_request" and decision.phase == "qa":
                main = qa_progress(ctx).current_main
                return fixed_reply(lines_for(lang).HINT_REFUSAL_QA + (main.text if main else ""), move,
                                   **{k: v for k, v in fields.items() if k != "move"})
            if move == "next" and decision.phase == "qa":
                thin = thin_answer_reply(ctx, trigger)  # Q2: no content yet, so the model's "next" is not obeyed
                if thin is not None and thin.log is not None:
                    keep = ("prompt_version", "model", "gen_latency_s", "llm_call_ids", "context_text", "draft_text")
                    thin.log = thin.log.model_copy(update={k: fields[k] for k in keep})  # keep the call it cost
                    return thin
                # not a follow-up: the note belongs to the line it was computed for
                return next_main_reply(ctx, bridge=bridge_for(ctx, trigger),
                                       **{**fields, "note": decision.note, "final_source": "next_prewritten",
                                          "guard": GuardResult.not_applicable})
            if not guard_on:
                return _spoken(text, fields, GuardResult.off, "llm")
            outcome = self._guard(text, move, decision.moves, earlier, context_text,
                                  budget, ctx.interview_id, lang)
            if outcome.call_id:
                call_ids.append(outcome.call_id)
            if outcome.latency_s is not None:
                guard_latency = (guard_latency or 0.0) + outcome.latency_s
            if outcome.error:
                guard_errors.append(outcome.error)
            fields.update(llm_call_ids=call_ids, guard_latency_s=guard_latency,
                          guard_error="; ".join(guard_errors))
            if outcome.ok:
                fields["guard_reasons"] = list(first_reasons)
                if regenerated:
                    return _spoken(text, fields, GuardResult.regenerated, "llm_regenerated")
                return _spoken(text, fields, GuardResult.passed, "llm")
            block_reasons += outcome.reasons
            if regenerated:
                break
            first_reasons = list(outcome.reasons)
            messages = messages + [
                {"role": "assistant",
                 "content": json.dumps({"move": move, **_steering(gen.answer, move), "question": text},
                                       ensure_ascii=False)},
                {"role": "user", "content": _regen_message(outcome, lang)},
            ]
            try:
                gen = generate(self._client, rules.generation_agents, messages, turn_type,
                               ctx.interview_id, budget)
            except GenerationFailed as exc:
                call_ids += exc.call_ids
                gen_latency += exc.latency_s
                guard_errors.append(f"regeneration failed: {exc}")
                break
            call_ids += gen.call_ids
            gen_latency += gen.latency_s
            regenerated = True

        fields = {**base, "move": move, "draft_text": first_draft, "model": gen.record.model,
                  "llm_call_ids": call_ids, "gen_latency_s": gen_latency,
                  "guard_latency_s": guard_latency, "guard_error": "; ".join(guard_errors),
                  "guard_reasons": block_reasons, "note": decision.note}  # a main-question row has no free note
        return self._safe(ctx, trigger, decision.phase, fields, GuardResult.fallback)

    def _closing_answer(self, ctx: InterviewContext) -> AgentReply:
        """Answer the candidate's question from HR's facts only (structure v2).
        Any LLM failure defers the question to HR: never an invented answer."""
        lang = session_language(ctx)
        words, defer = _CLOSING[lang], lines_for(lang).CLOSING_DEFER
        facts = list(ctx.request.overrides.closing_facts) if ctx.request.overrides else []
        turns = [t for t in (ctx.transcript.turns if ctx.transcript else [])
                 if t.phase == SessionPhase.closing][-6:]
        talk = "\n".join(f"{words['candidate'] if t.role == 'candidate' else words['agent']}: {t.content}"
                         for t in turns)
        known = "\n".join(f"- {f}" for f in facts) or words["no_facts"]
        messages = [
            {"role": "system", "content": words["system"]},
            {"role": "user", "content": words["user"].format(known=known, talk=talk)},
        ]
        try:
            reply = self._client.call("interview", messages, ClosingAnswer, interview_id=ctx.interview_id)
            text = " ".join(reply.answer.split())
        except Exception as exc:  # noqa: BLE001 - defer to HR, never invent
            logger.warning("closing answer failed: %s", str(exc)[:160])
            return fixed_reply(defer, "closing_defer")
        fields = {"source": QuestionSource.generated, "guard": GuardResult.not_applicable,
                  "final_source": "llm", "move": "closing_answer"}
        if reply.done:  # M8: no LLM goodbye; the FSM's THANKS is the only one
            return AgentReply(text=None, log=QuestionDraft(**fields), end_qa=True)
        if not text:
            return fixed_reply(defer, "closing_defer")
        return AgentReply(text=text, log=QuestionDraft(**fields), end_qa=False)

    # --- pieces ---------------------------------------------------------------

    def _guard(
        self, text: str, move: str, allowed: tuple[str, ...], earlier: list[str],
        context_text: str, budget: TurnBudget, interview_id: str, language: Lang = "vi",
    ) -> GuardOutcome:
        """One guard run inside the budget; with no guard call left only hard rules run."""
        client = self._client if budget.guard_left() > 0 and budget.time_left() >= MIN_CALL_WINDOW_S else None
        budget.spend_guard()
        return run_guard(text, move, allowed, earlier, context_text, client, self._rules, interview_id,
                         timeout_s=budget.time_left(), language=language)

    @staticmethod
    def _failed_in_a_row(ctx: InterviewContext) -> int:
        """Trailing question-log entries whose generation failed."""
        count = 0
        for entry in reversed(ctx.question_log):
            if not entry.llm_error:
                break
            count += 1
        return count

    @staticmethod
    def _safe(
        ctx: InterviewContext, trigger: str, phase: str, fields: dict[str, Any], guard: GuardResult) -> AgentReply:
        """The safe line: next main question (Q&A) or a re-ask of it (thin answer, question back), a fixed
        line (coding speech) or silence.

        Every call logs one warning (ids, branch, codes and error types; never speech or drafts).
        """
        fields = {**fields, "guard": guard, "final_source": "safe_fallback"}
        lang = session_language(ctx)
        L = lines_for(lang)
        thin = thin_answer_reply(ctx, trigger) if phase == "qa" and trigger == "qa_answer" else None
        if thin is not None and thin.log is not None:  # Q2: no content yet, so the safe line does not move on
            branch = "qa_thin"
            keep = ("prompt_version", "model", "gen_latency_s", "guard_latency_s", "guard_error", "llm_error",
                    "llm_call_ids", "context_text", "draft_text", "guard_reasons", "guard", "final_source", "note")
            reply = thin.model_copy(update={"log": thin.log.model_copy(
                update={k: fields[k] for k in keep if k in fields})})  # move/source stay the thin line's own
        elif phase == "qa" and trigger == "qa_answer" and ask_back_free(ctx, trigger):
            # a question back that both drafts failed on: say the main once more, never lose it (G1b)
            branch = "qa_ask_back"
            keep = ("prompt_version", "model", "gen_latency_s", "guard_latency_s", "guard_error", "llm_error",
                    "llm_call_ids", "context_text", "draft_text", "guard_reasons", "guard", "final_source")
            reply = fixed_reply(L.ask_back_fallback_line(qa_progress(ctx).current_main.text), "ask_back_reask",
                                note=ANSWERS_QUESTION_NOTE, **{k: fields[k] for k in keep if k in fields})
        elif phase == "qa":
            branch = "qa"
            reply = next_main_reply(ctx, bridge=bridge_for(ctx, trigger), **fields)
        else:
            no_move = {k: v for k, v in fields.items() if k != "move"}
            found = detect_for(lang).detect(_last_candidate_text(ctx)) if trigger == "coding_speech" else frozenset()
            if "hint_request" in found:
                branch = "hint"
                reply = fixed_reply(L.CODING_HINT_FALLBACK, "hint",
                                    **{**no_move, "note": "not_counted", "final_source": "fixed"})
            elif trigger == "coding_speech":  # (Claude chọn) own move, source fixed: no quota, no 2' gap
                branch = "safe_line"
                reply = fixed_reply(_safe_line_text(ctx), "safe_line",
                                    **{**no_move, "source": QuestionSource.fixed,
                                       "final_source": "fixed_fallback"})
            else:
                branch = "silent"
                reply = AgentReply(text=None, log=QuestionDraft(**{**fields, "final_source": "silent_fallback"}))
        log = reply.log
        # Error type names only: the full text can hold model output (draft, candidate words).
        errors = _ERROR_TYPE.findall(str(fields.get("llm_error", "")))
        logger.warning("interview %s: safe path, trigger=%s branch=%s final_source=%s guard_reasons=%s "
                       "llm_error_types=%s", ctx.interview_id, trigger, branch,
                       log.final_source if log else "", fields.get("guard_reasons") or [], errors)
        return reply


def _safe_line_text(ctx: InterviewContext) -> str:
    """The coding safe line, or its second form when the last line of this problem was the safe line."""
    L = lines_for(session_language(ctx))
    since = ctx.problem_started_at if ctx.problem_started_at is not None else float("-inf")
    said = [q for q in ctx.question_log if q.phase == SessionPhase.coding and q.ts >= since and q.text]
    again = bool(said) and said[-1].move == "safe_line" and said[-1].text == L.CODING_SAFE_LINE
    return L.CODING_SAFE_LINE_2 if again else L.CODING_SAFE_LINE


def _spoken(text: str, fields: dict[str, Any], guard: GuardResult, final_source: str) -> AgentReply:
    """A generated question that is said as written."""
    return AgentReply(text=text, log=QuestionDraft(**{**fields, "guard": guard, "final_source": final_source}))


def _steering(answer: Any, move: str) -> dict[str, str]:
    """v8+ focus (v8, v9 only) and kind of a dig/clarify draft, in schema order, for the echo the model sees on
    regeneration; a v10 turn has no focus. The focus holds candidate words: it goes back to the model only,
    never into the question log."""
    if move not in KIND_MOVES:
        return {}
    fields = {"focus": getattr(answer, "focus", None), "kind": getattr(answer, "kind", None)}
    return {k: v for k, v in fields.items() if v}


def _regen_message(outcome: GuardOutcome, language: Lang = "vi") -> str:
    """Tell the model, in the session language, why its draft was blocked."""
    reasons, template = _REGEN[language]
    phrases: list[str] = []
    for code in outcome.reasons:
        phrase = reasons["llm"] if code.startswith("llm") else reasons.get(code, code)
        if phrase not in phrases:
            phrases.append(phrase)
    if outcome.llm_reason:
        phrases.append(outcome.llm_reason)
    return template.format(reasons="; ".join(phrases))


def _last_candidate_text(ctx: InterviewContext) -> str:
    turns = ctx.transcript.turns if ctx.transcript else []
    return next((t.content for t in reversed(turns) if t.role == "candidate"), "")


def _earlier_questions(ctx: InterviewContext, phase: str) -> list[str]:
    """Agent questions under the current main question (Q&A) or current problem (coding)."""
    turns = ctx.transcript.turns if ctx.transcript else []
    if phase == "qa":
        mains = [q.turn_index for q in ctx.question_log
                 if q.phase == SessionPhase.qa and q.main_index is not None and q.turn_index is not None]
        start = mains[-1] if mains else 0
        # S6: a main line carries a bridge/"last"/refusal prefix; the guard compares the bare plan text
        return [_bare_line(ctx, i) or t.content for i, t in enumerate(turns) if i >= start and t.role == "agent"]
    since = ctx.problem_started_at if ctx.problem_started_at is not None else float("-inf")
    return [t.content for t in turns if t.role == "agent" and t.ts is not None and t.ts >= since]
