"""Guard runner: hard rules first, then one fast LLM check."""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel

from app.agents.interview_core.guard_rules import check_rules
from app.agents.interview_core.language import Lang
from app.agents.interview_core.prompts import load_guard_prompt
from app.llm.client import LlmClient
from app.llm.errors import (
    LlmError,
    LlmOutputError,
    LlmTimeout,
    LlmTransportError,
)
from app.orchestrator.config import InterviewRules

logger = logging.getLogger(__name__)

# Moves that restate an unanswered question, so F1 (repeats) is always true of them (S5)
# lower hỏi lại câu chưa trả lời bằng cách dễ hơn (buổi 23a08690)
F1_WAIVED_MOVES = frozenset({"nudge", "rephrase", "redirect", "redirect_trick", "lower"})

FType = Literal["F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10"]

# The line under check, after the context, in each session language
_DRAFT: dict[Lang, str] = {
    "vi": '{context}\n\nCâu agent định nói (nước đi {move}): "{text}"',
    "en": '{context}\n\nThe line the agent intends to say (move {move}): "{text}"',
}


class GuardVerdict(BaseModel):
    """The guard model's JSON answer."""

    ok: bool
    types: list[FType] = []
    reason: str = ""


class GuardOutcome(BaseModel):
    """Result of one guard run."""

    ok: bool
    reasons: list[str]
    llm_reason: str = ""
    error: str = ""
    latency_s: float | None = None
    call_id: str = ""
    called_llm: bool = False


def run_guard(
    text: str,
    move: str,
    allowed: tuple[str, ...],
    earlier_questions: list[str],
    context_text: str,
    client: LlmClient | None,
    rules: InterviewRules,
    interview_id: str,
    timeout_s: float | None = None,
    language: Lang = "vi",
) -> GuardOutcome:
    """Check a drafted question; hard rules never reach the LLM.

    A guard that fails (timeout, transport, bad output) trusts the hard rules.
    Config and budget errors are re-raised. `timeout_s` caps the LLM call.
    `language` is the session's: it picks the hard rules and the guard prompt.
    """
    reasons = check_rules(text, move, allowed, earlier_questions, language=language)
    if reasons:
        return GuardOutcome(ok=False, reasons=reasons)
    if client is None:
        return GuardOutcome(ok=True, reasons=[])
    messages = [
        {"role": "system", "content": load_guard_prompt(rules.guard_prompt_version, language)},
        {
            "role": "user",
            "content": _DRAFT[language].format(context=context_text, move=move, text=text),
        },
    ]
    try:
        verdict, record = client.call_with_record(
            rules.guard_agent, messages, GuardVerdict, interview_id=interview_id,
            timeout_s=timeout_s,
        )
    except (LlmTimeout, LlmTransportError, LlmOutputError) as exc:
        return _failed(exc)
    if (not verdict.ok and verdict.types and move in F1_WAIVED_MOVES
            and all(t == "F1" for t in verdict.types)):  # F1 is the only complaint: waive it
        logger.info("interview %s: guard F1 waived for move %s", interview_id, move)
        return GuardOutcome(
            ok=True,
            reasons=[],
            llm_reason=f"F1 bỏ qua (nước đi {move}): {verdict.reason}",
            latency_s=record.total_s,
            call_id=record.call_id,
            called_llm=True,
        )
    live = [f"llm:{t}" for t in verdict.types]
    if not verdict.ok and not live:
        live = ["llm"]
    return GuardOutcome(
        ok=verdict.ok,
        reasons=[] if verdict.ok else live,
        llm_reason=_trace(verdict),
        latency_s=record.total_s,
        call_id=record.call_id,
        called_llm=True,
    )


def _failed(exc: LlmError) -> GuardOutcome:
    """Guard error: pass the draft (hard rules already passed), note the error."""
    record = exc.record
    return GuardOutcome(
        ok=True,
        reasons=[],
        error=f"{type(exc).__name__}: {exc}",
        latency_s=record.total_s if record else None,
        call_id=record.call_id if record else "",
        called_llm=True,
    )


def _trace(verdict: GuardVerdict) -> str:
    """Reason to log: blocked -> model reason; ok with types -> inconsistency."""
    if not verdict.ok:
        return verdict.reason
    if verdict.types:
        return f"ok=true nhưng types={verdict.types}: {verdict.reason}"
    return ""
