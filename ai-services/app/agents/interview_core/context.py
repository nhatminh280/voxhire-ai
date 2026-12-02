"""Render the live InterviewContext as the "Đầu vào cho model" text of the benchmark cases.

The layout (labels, order, punctuation) copies evaluation/benchmark/interview-tinh-huong-v2.md
(Q02, Q11, Q12 for Q&A; C01, C02, C05, C06 for coding) so the benchmark results stay valid.
Pure: no I/O, no clock ("now" is ``ctx.turn_requested_at``), the context is never mutated.
"""

from __future__ import annotations

import re
import unicodedata

from app.contracts import CodingMode, Difficulty, InterviewContext, InterviewState, QaQuestion, QuestionLog, SessionPhase, TranscriptTurn
from app.agents.interview_core.detect import detect
from app.agents.interview_core.moves import has_kinds
from app.agents.interview_core.policy import counted_followups, followup_limit
from app.agents.interview_core.scripted import qa_progress
from app.orchestrator.fsm import RE_ASK_MOVES, planned_qa
from app.orchestrator.config import InterviewRules

_LEVEL = {Difficulty.easy: "dễ", Difficulty.medium: "vừa", Difficulty.hard: "khó"}
_CODE_PHASES = (SessionPhase.coding, SessionPhase.project)
_NOT_ASKED = ("hint", "think_aloud", "explain", "review")  # own counters or scripted lines, not "đã hỏi"
_CV_FALLBACK_CHARS = 300
_KINDS_SHOWN = 12  # Claude chọn: the kinds line stays short in a long session


def build_context(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> str:
    """The model input for this turn, in the benchmark layout; Q&A or coding by the session state."""
    if ctx.state == InterviewState.in_qa:
        return _qa(ctx, trigger, rules)
    return _coding(ctx, trigger, rules)


def _words(text: str) -> int:
    return len(text.split())


def _mss(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


def _left(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60}'" + (f'{s % 60:02d}"' if s % 60 else "")


# ---------------------------------------------------------------------------
# Q&A
# ---------------------------------------------------------------------------


def _qa(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> str:
    p = qa_progress(ctx)
    planned = planned_qa(ctx)  # B11: the HR-approved set when there is one (same list as qa_progress)
    head = [f"- **Vị trí:** {ctx.request.position}. JD: "
            f"{', '.join(s.name for s in ctx.plan.jd_skills) if ctx.plan else ''}."]
    cv = _cv(ctx, p.current_main)
    if cv:
        head.append(f"- **CV:** {cv}")
    parts = []
    for i, q in enumerate(planned):
        label = f"K{i + 1} {q.skill}"
        if p.current_index is not None and i < p.current_index:
            parts.append(f"✓ {label}")
        elif i == p.current_index:
            parts.append(f'▶ **{label}** — câu chính: "{q.text}"')
        else:
            parts.append(f"○ {label}")
    head.append(f"- **Kế hoạch:** {' · '.join(parts)}.")
    if p.current_main and p.current_main.probe:
        head.append(f"- Hướng hỏi tiếp gợi ý: {p.current_main.probe}")
    head.append(_status(ctx, trigger, rules, p))
    kinds = _kinds_used(ctx, rules)
    if kinds:
        head.append(kinds)

    turns = _qa_turns(ctx, trigger, p)

    def render() -> str:
        lines = [f"{n}. {t[0]}" for n, t in enumerate(turns, 1)]
        return "\n".join(head) + "\n\n**Lượt thoại**\n" + "\n".join(lines) + "\n"

    # Oldest turns go first; every turn from the current main question on is protected.
    while _words(render()) > rules.context_word_cap:
        victim = next((k for k, t in enumerate(turns[:-1]) if not t[2]), None)
        if victim is None:
            break
        del turns[victim]
    return render()


def _fold(text: str) -> str:
    """Strip + NFC + casefold: the key two skill or competency names are compared by."""
    return unicodedata.normalize("NFC", text.strip()).casefold()


def _names(text: str, name: str) -> bool:
    """``name`` appears in ``text`` as a whole word: no letter or digit right before or after (so "Java" is not in
    "JavaScript", while "C++", ".NET", "CI/CD" and "Node.js" still match; ``\\b`` fails on a name edged by a symbol).
    A ``++`` or ``#`` right after also counts as part of the word, so the skill "C" is not in "C++" or "C#" (a single
    ``+`` does not: "Java+Spring" has Java)."""
    text, name = unicodedata.normalize("NFC", text), unicodedata.normalize("NFC", name.strip())
    if not name:  # a blank name would match every question
        return False
    return re.search(rf"(?<![^\W_]){re.escape(name)}(?![^\W_]|\+\+|#)", text, re.IGNORECASE) is not None


def _cv(ctx: InterviewContext, question: QaQuestion | None) -> str:
    """The CV line: evidence of the skill the current question names, else of its competency, else a summary."""
    evidence = [e for e in ctx.plan.skill_evidence if e.name.strip()] if ctx.plan else []
    if question and evidence:
        named = [e.evidence for e in evidence if _names(question.text, e.name)]
        if named:
            return "; ".join(named)[:_CV_FALLBACK_CHARS]
        # M4: a must-ask question's skill is "HR"; its competency names the CV evidence to show
        key = _fold(question.competency or question.skill or "")
        found = [e.evidence for e in evidence if _fold(e.name) == key]
        if found:
            return "; ".join(found)[:_CV_FALLBACK_CHARS]
    if evidence:
        return "; ".join(f"{e.name}: {e.evidence}" for e in evidence)[:_CV_FALLBACK_CHARS]
    return " ".join(ctx.request.cv.split())[:_CV_FALLBACK_CHARS]


def _status(ctx: InterviewContext, trigger: str, rules: InterviewRules, p) -> str:
    since = p.since_main
    counted = counted_followups(since)  # same rule as policy.decide (one source)
    nudges = sum(1 for q in since if q.move == "nudge" or q.trigger == "qa_silence")
    redirects = sum(1 for q in since if q.move == "redirect")
    index = p.current_index if p.current_index is not None else p.asked_main
    parts = [f"hỏi tiếp K{index + 1}: {len(counted)}/{followup_limit(p.current_main, rules)}"]
    if trigger == "qa_silence" or nudges > 0:
        parts.append(f"nhắc im lặng đã dùng: {nudges}/1")
    if redirects > 0:
        parts.append(f"kéo về đã dùng: {redirects}/1")
    if ctx.deadline is not None and ctx.turn_requested_at is not None:
        parts.append(f"còn {_left(ctx.deadline - ctx.turn_requested_at)}")
    if ctx.qa_last_question:
        parts.append("câu cuối")
    return f"- **Trạng thái:** {' · '.join(parts)}."


def _kinds_used(ctx: InterviewContext, rules: InterviewRules) -> str | None:
    """v8+: follow-up kinds asked so far in the whole session, oldest first; codes only, never candidate words."""
    if not has_kinds(rules.prompt_version, "qa"):
        return None
    used = [q.kind for q in ctx.question_log if q.phase == SessionPhase.qa and q.kind][-_KINDS_SHOWN:]
    if not used:
        return None
    return f"- **Kiểu hỏi tiếp đã dùng:** {', '.join(used)} (gần nhất: {used[-1]})."


def _qa_turns(ctx: InterviewContext, trigger: str, p) -> list[tuple[str, int, bool]]:
    """Kept turns as (rendered label+text, transcript index, protected)."""
    all_turns = ctx.transcript.turns if ctx.transcript else []
    qa = [(i, t) for i, t in enumerate(all_turns) if t.phase == SessionPhase.qa]
    entries = [q for q in ctx.question_log if q.phase == SessionPhase.qa]
    mains = [q for q in entries if q.main_index is not None]
    main_idx = mains[-1].turn_index if mains else None
    counted = counted_followups(p.since_main)
    follow_pos = {q.turn_index: n for n, q in enumerate(counted, 1) if q.turn_index is not None}
    reask_at = {q.turn_index for q in p.since_main if q.move in RE_ASK_MOVES
                and q.turn_index is not None}
    main_ids = {q.turn_index for q in mains}

    if main_idx is not None:
        before = [(i, t) for i, t in qa if i < main_idx]
        last_agent = max((k for k, (_, t) in enumerate(before) if t.role == "agent"), default=None)
        kept = (before[last_agent:] if last_agent is not None else []) + [(i, t) for i, t in qa if i >= main_idx]
    else:
        kept = qa
    out = []
    for i, t in kept:
        if t.role == "candidate":
            label = "**ƯV:**"
        elif i in follow_pos and i not in main_ids:
            label = f"**Agent (hỏi tiếp {follow_pos[i]}):**"
        elif i in reask_at and i not in main_ids:
            label = "**Agent (nhắc lại):**"
        else:
            label = "**Agent:**"
        out.append((f"{label} {t.content}", i, main_idx is not None and i >= main_idx))
    if trigger == "qa_silence" and kept and kept[-1][1].role == "agent":
        gap = _silence(ctx, kept[-1][1])
        if gap is not None:
            out.append((f"*[im lặng {gap} giây]*", -1, True))
    return out


def _silence(ctx: InterviewContext, last: TranscriptTurn) -> int | None:
    if ctx.turn_requested_at is None or last.ts is None:
        return None
    return max(0, round(ctx.turn_requested_at - last.ts))


# ---------------------------------------------------------------------------
# Coding / project
# ---------------------------------------------------------------------------


def _coding(ctx: InterviewContext, trigger: str, rules: InterviewRules) -> str:
    now = ctx.turn_requested_at
    started = ctx.problem_started_at
    spec = ctx.directive.problems[ctx.problem_index]
    problem = ctx.assignment.problems[ctx.problem_index]
    part = "project" if ctx.directive.coding_mode == CodingMode.project else "coding interview"
    ran = f", đã chạy {_mss(now - started)}" if now is not None and started is not None else ""
    lines = [
        f"- **Phần:** {part}, bài {ctx.problem_index + 1}/{len(ctx.directive.problems)} "
        f"({_LEVEL[spec.difficulty]}, {spec.minutes}'){ran} · Python · {ctx.request.position}.",
        f"- **Đề:** {' '.join(problem.statement.split())}",
        "- **Code:**",
        "  ```python",
        *[f"  {ln}" if ln else "" for ln in ctx.latest_code.splitlines()],
        "  ```",
        _test_line(ctx, trigger),
    ]

    turns = [(i, t) for i, t in enumerate(ctx.transcript.turns if ctx.transcript else [])
             if t.phase in _CODE_PHASES and (started is None or t.ts is None or t.ts >= started)]
    last_agent = max((i for i, t in turns if t.role == "agent"), default=-1)
    # The first candidate turn after a shown agent line is that line's reply; candidate turns after the
    # last agent line that are not a reply form "Lời ƯV" (never on a silence nudge).
    mine = [q for q in ctx.question_log
            if q.phase in _CODE_PHASES and q.turn_index is not None and (started is None or q.ts >= started)]
    hints = [q for q in mine if q.move == "hint"]
    asked = [q for q in mine if q.move not in _NOT_ASKED]
    think = sum(1 for q in mine if q.move == "think_aloud")
    by_index = dict(turns)
    reply_of = {}
    for q in hints + asked:
        nxt = by_index.get(q.turn_index + 1)
        if nxt is not None and nxt.role == "candidate":
            reply_of[q.turn_index] = q.turn_index + 1
    consumed = set(reply_of.values())
    trailing = [(i, t) for i, t in turns if i > last_agent and t.role == "candidate"]
    said = "" if trigger == "coding_silence" else " ".join(t.content for i, t in trailing if i not in consumed)
    heard = trailing[-1][1].content if trailing else ""  # newest words, for the event line

    def replies(after: int) -> str:
        return by_index[reply_of[after]].content if after in reply_of else ""

    def at(q: QuestionLog) -> str:
        return f"({_mss(q.ts - started)}) " if started is not None else ""

    hint_text = ""
    for q in hints:
        r = replies(q.turn_index)
        hint_text += f' — {at(q)}Agent: "{q.text}"' + (f' → ƯV: "{r}"' if r else "")

    def asked_line(items: list[QuestionLog]) -> str:
        parts = []
        for q in items:
            r = replies(q.turn_index)
            parts.append(f'{at(q)}"{q.text}"' + (f' → ƯV: "{r}"' if r else ""))
        return "; ".join(parts) if parts else "chưa có"

    tail = [
        f"- **Nhắc nói to đã dùng:** {think}/{rules.think_aloud_per_problem}"
        if think > 0 or trigger == "coding_silence" else None,
        f"- **Sự kiện:** {_event(ctx, trigger, heard)}.",
        f"- **Lời ƯV:** {said or '(không có)'}",
    ]
    tail = [ln for ln in tail if ln]

    def render(items: list[QuestionLog]) -> str:
        hint_line = (f"- **Gợi ý đã dùng:** {len(hints)}/{rules.hints_per_problem}{hint_text}"
                     f" · **Đã hỏi trong bài:** {asked_line(items)}.")
        return "\n".join(lines + [hint_line] + tail) + "\n"

    while _words(render(asked)) > rules.context_word_cap and len(asked) > 1:
        asked = asked[1:]  # oldest first
    return render(asked)


def _test_line(ctx: InterviewContext, trigger: str) -> str:
    run = ctx.last_run
    if run is None:
        return "- **Test:** chưa chạy."
    if trigger == "code_run" or ctx.problem_started_at is None:
        when = "vừa chạy"
    else:
        when = _mss(run.ts - ctx.problem_started_at)
    fails = "".join(f" Fail: {f.input} mong đợi {f.expected}, nhận {f.got}." for f in run.failures)
    return f"- **Test ({when}):** {run.passed}/{run.total} pass.{fails}"


def _event(ctx: InterviewContext, trigger: str, said: str) -> str:
    if trigger == "coding_silence":
        return "im lâu"
    if trigger == "code_run":
        run = ctx.last_run
        failed = run is not None and (run.failures or run.passed < run.total)
        return "test fail" if failed else "vừa chạy code, test qua hết"
    found = detect(said)
    if "hint_request" in found:
        return "ƯV xin gợi ý"
    if "company_question" in found or "?" in said:
        return "ƯV hỏi"
    return "ƯV nói"
