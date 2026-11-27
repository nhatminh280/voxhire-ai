"""HR interview checklist (issue 4A): apply an ``InterviewConfig`` to a plan.

The planning agent gets the checklist as GUIDANCE (``config_block`` in its
context), but an LLM can ignore guidance — so everything the checklist
promises is enforced IN CODE on the returned plan by ``apply_config``:

- sections: an excluded intro / wrap-up phase is dropped;
- core Q&A size: the qa phases are trimmed to ``qa_questions`` (planner
  questions only — must-ask questions never count and are never trimmed);
- must-ask questions: placed verbatim, in HR's order, at the front of the first
  qa phase and flagged ``required=True`` (a qa phase is created when the plan
  has none); stale ones from an earlier config are removed first, so applying
  twice (plan, then refine) never duplicates them;
- duration: ``duration_minutes`` overrides the seniority default;
- briefs: an "HR checklist" section is appended to the interview brief (what
  the live interviewer — and the vi Orchestrator, which reads the brief as its
  JD — sees) and to the evaluation brief (what the Inspector scores against).
  The section is replaced, not stacked, when the config is applied again.

The planning router applies it after EVERY runner (the real agent and the
mock provider alike), so the guarantees hold under ``LLM_PROVIDER=mock`` too.
"""

import re

from app.agents.planning.sections import (
    enforce_sections,
    evaluation_lines,
    interview_lines,
    sections_block,
)
from app.schemas.plan import InterviewConfig, InterviewPlan, PlanPhase, PlanQuestion

HR_CHECKLIST_HEADING = "## HR checklist"
_HEADING_LINE = f"{HR_CHECKLIST_HEADING} (set by the hiring team — binding)"


def _key(text: str) -> str:
    return " ".join(text.lower().split())


def _numbered(items: list[str]) -> list[str]:
    return [f"  {i}. {text}" for i, text in enumerate(items, 1)]


def config_block(config: InterviewConfig | None, *, vietnamese: bool = False) -> str:
    """The checklist as LLM context (planning + refine). Empty when there is
    nothing beyond the defaults, so a config-less request reads exactly as
    before. Structure v2 (``config.sections``) replaces the v1 lines."""
    if config is None:
        return ""
    if config.sections is not None:
        block = sections_block(config.sections, vietnamese=vietnamese)
        if config.focus_areas:
            block += ("\nFocus areas — top-priority competencies: "
                      + "; ".join(config.focus_areas))
        return block
    lines: list[str] = []
    if config.duration_minutes:
        lines.append(f"Total duration: {config.duration_minutes} minutes.")
    if not config.include_intro:
        lines.append('NO opening phase — do not produce an "intro" phase.')
    if not config.include_wrapup:
        lines.append('NO closing phase — do not produce a "wrapup" phase.')
    if config.qa_questions:
        lines.append(
            f"Core Q&A: exactly {config.qa_questions} questions across the "
            '"qa" phases.'
        )
    if config.focus_areas:
        lines.append(
            "Focus areas — HR wants these assessed; treat them as top-priority "
            "competencies: " + "; ".join(config.focus_areas)
        )
    if config.must_ask:
        lines.append(
            "Must-ask questions — the system inserts these verbatim, so do NOT "
            "repeat or rephrase them in your question set:"
        )
        lines.extend(_numbered(config.must_ask))
    if not lines:
        return ""
    return "=== HR INTERVIEW CHECKLIST (binding) ===\n" + "\n".join(lines)


def _interview_checklist(config: InterviewConfig) -> list[str]:
    lines: list[str] = []
    if config.duration_minutes:
        lines.append(
            f"- Time budget: about {config.duration_minutes} minutes in total."
        )
    if not config.include_intro:
        lines.append(
            "- No opening small talk: after a one-line greeting, go straight "
            "to the core questions."
        )
    if not config.include_wrapup:
        lines.append(
            "- No wrap-up phase: close briefly right after the last question."
        )
    if config.qa_questions:
        lines.append(
            f"- Core Q&A: about {config.qa_questions} questions besides the "
            "must-ask ones."
        )
    if config.focus_areas:
        lines.append(
            "- Focus areas — spend most of the time here: "
            + "; ".join(config.focus_areas)
        )
    if config.must_ask:
        lines.append(
            "- Must-ask questions — ask each one verbatim, in this order; "
            "none may be skipped:"
        )
        lines.extend(_numbered(config.must_ask))
    return lines


def _evaluation_checklist(config: InterviewConfig) -> list[str]:
    lines: list[str] = []
    if config.focus_areas:
        lines.append(
            "- Focus areas — score each one explicitly in the report: "
            + "; ".join(config.focus_areas)
        )
    if config.must_ask:
        lines.append(
            "- Must-ask questions — assess the candidate's answer to each:"
        )
        lines.extend(_numbered(config.must_ask))
    return lines


def with_checklist(brief: str, lines: list[str]) -> str:
    """``brief`` with its HR checklist section (re)placed at the end: any
    previous section is cut first, so re-applying never stacks copies; no
    lines → the brief without a section."""
    base = brief
    # The full heading line, searched from the end: a brief the LLM wrote
    # with its own "HR checklist" heading is never cut short.
    cut = base.rfind(_HEADING_LINE)
    if cut != -1:
        base = base[:cut]
    base = base.rstrip()
    if not lines:
        return base
    section = "\n".join([_HEADING_LINE, *lines])
    return f"{base}\n\n{section}" if base else section


def _without_hr_questions(
    phases: list[PlanPhase], must_keys: set[str]
) -> list[PlanPhase]:
    """Deep copies with every previously placed must-ask question removed —
    flagged ones and planner copies of the current must-ask texts alike."""
    kept: list[PlanPhase] = []
    for phase in phases:
        copy = phase.model_copy(deep=True)
        copy.questions = [
            q
            for q in copy.questions
            if not q.required and _key(q.text) not in must_keys
        ]
        kept.append(copy)
    return kept


def _trim_qa(phases: list[PlanPhase], budget: int) -> None:
    for phase in phases:
        if phase.kind != "qa":
            continue
        phase.questions = phase.questions[: max(budget, 0)]
        budget -= len(phase.questions)


def _place_must_ask(phases: list[PlanPhase], must_ask: list[str]) -> None:
    qa = next((p for p in phases if p.kind == "qa"), None)
    if qa is None:
        qa = PlanPhase(id="?", kind="qa", title="HR questions", questions=[])
        # After any opening phase, before everything else.
        at = next(
            (i for i, p in enumerate(phases) if p.kind != "intro"), len(phases)
        )
        phases.insert(at, qa)
    qa.questions = [
        PlanQuestion(id="?", text=text, required=True) for text in must_ask
    ] + qa.questions


def _renumber(phases: list[PlanPhase]) -> None:
    """Same positional ids as the planning agent's repair step."""
    for n, phase in enumerate(phases, 1):
        phase.id = f"phase-{n}"
        for m, question in enumerate(phase.questions, 1):
            question.id = f"{phase.kind}-{m}"


def enforce_phases(
    phases: list[PlanPhase] | None,
    config: InterviewConfig | None,
    *,
    trim_qa: bool = True,
) -> list[PlanPhase] | None:
    """The question set with the checklist enforced (see the module doc).

    ``trim_qa=False`` keeps the qa size as is — refine passes it, since an
    explicit HR refine message ("add a question about X") is newer intent
    than the create-form count. A plan without a question set (v1) stays
    without one: the brief checklist carries the must-ask questions instead.
    Phases left empty are dropped; nothing left → ``None``."""
    if not phases or config is None:
        return phases
    must_keys = {_key(text) for text in config.must_ask}
    kept = [
        p
        for p in _without_hr_questions(phases, must_keys)
        if (p.kind != "intro" or config.include_intro)
        and (p.kind != "wrapup" or config.include_wrapup)
    ]
    if trim_qa and config.qa_questions:
        _trim_qa(kept, config.qa_questions)
    if config.must_ask:
        _place_must_ask(kept, list(config.must_ask))
    kept = [p for p in kept if p.questions]
    _renumber(kept)
    return kept or None


_DIRECTIVE_TYPE = re.compile(r"type:\s*(coding|cognitive)", re.IGNORECASE)


def _assignment_type(plan: InterviewPlan, config: InterviewConfig) -> str | None:
    """The test type: HR's explicit choice, else the plan's directive line."""
    kind = config.sections.assignment.kind if config.sections else "auto"
    if kind != "auto":
        return kind
    first = (plan.assignment_brief or "").lstrip().split("\n", 1)[0]
    found = _DIRECTIVE_TYPE.search(first) if first.upper().startswith("ASSIGNMENT DIRECTIVE") else None
    return found.group(1).lower() if found else None


def _apply_sections(plan: InterviewPlan, config: InterviewConfig, vietnamese: bool) -> InterviewPlan:
    sections = config.sections
    interview = interview_lines(sections)
    evaluation = evaluation_lines(sections)
    if config.focus_areas:
        interview.append("- Focus areas — spend most of the time here: " + "; ".join(config.focus_areas))
        evaluation.append("- Focus areas — score each one explicitly in the report: "
                          + "; ".join(config.focus_areas))
    update: dict = {
        "phases": enforce_sections(plan.phases, sections, vietnamese=vietnamese,
                                   assignment_type=_assignment_type(plan, config)),
        "interview_brief": with_checklist(plan.interview_brief, interview),
        "evaluation_brief": with_checklist(plan.evaluation_brief, evaluation),
    }
    total = sections.total_minutes() or config.duration_minutes
    if total:
        update["duration_minutes"] = max(15, min(total, 120))
    return plan.model_copy(update=update)


def apply_config(
    plan: InterviewPlan,
    config: InterviewConfig | None,
    *,
    trim_qa: bool = True,
    vietnamese: bool = False,
) -> InterviewPlan:
    """``plan`` with the HR checklist enforced; ``None`` → ``plan`` unchanged.
    Structure v2 (``config.sections``) builds the question set part by part
    (app/agents/planning/sections.py) instead of the v1 rules."""
    if config is None:
        return plan
    if config.sections is not None:
        return _apply_sections(plan, config, vietnamese)
    update: dict = {
        "phases": enforce_phases(plan.phases, config, trim_qa=trim_qa),
        "interview_brief": with_checklist(
            plan.interview_brief, _interview_checklist(config)
        ),
        "evaluation_brief": with_checklist(
            plan.evaluation_brief, _evaluation_checklist(config)
        ),
    }
    if config.duration_minutes:
        update["duration_minutes"] = config.duration_minutes
    return plan.model_copy(update=update)
