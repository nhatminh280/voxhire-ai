"""Render an InterviewPlan into the markdown block used in the system prompt.

Pure domain logic: no LiveKit, no I/O. The plan is narrative-centric — the
planning agent already produced a golden ``interview_brief`` markdown block, so
rendering hands that brief to the prompt as-is. Schema v2 (P7) appends the
ordered question set (``phases``) when the plan carries one; v1 plans without
it render exactly as before.
"""

from app.agents.interview.domain.plan_models import InterviewPlan, PlanPhase


def _question_set_block(phases: list[PlanPhase]) -> str:
    """Render the ordered question set: one section per phase, every question
    with its code-assigned id (stable reference for the future pacing engine),
    its competency tag and probe note."""
    lines = ["## Question set (ask in order)"]
    for phase in phases:
        lines.append(f"### {phase.title} ({phase.kind})")
        for q in phase.questions:
            tag = f" *({q.competency})*" if q.competency else ""
            # HR must-ask (InterviewConfig.must_ask): never skipped or reworded.
            must = " **[MUST ASK — verbatim, never skip]**" if q.required else ""
            lines.append(f"- [{q.id}] {q.text}{tag}{must}")
            if q.probe:
                lines.append(f"  - probe: {q.probe}")
        lines.append("")
    return "\n".join(lines).rstrip()


def render_plan_to_prompt(plan: InterviewPlan) -> str:
    """Return the interviewer's brief for the system prompt, plus the ordered
    question set (schema v2) when the plan carries one.

    v1 plans (``phases`` absent/null/empty) render exactly as before — brief
    only. The evaluation and assignment briefs still never reach the
    interviewer; the question set, however, is the interviewer's to ask."""
    parts = [plan.interview_brief.strip()] if plan.interview_brief.strip() else []
    if plan.phases:
        parts.append(_question_set_block(plan.phases))
    return "\n\n".join(parts)
