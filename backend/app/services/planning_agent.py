import logging

import httpx

from app.config import settings
from app.schemas.cv import CVFields
from app.schemas.plan import (
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
    PlanRefineRequest,
    PlanRequest,
)

logger = logging.getLogger(__name__)


def _mock_plan(req: PlanRequest, cv: CVFields) -> InterviewPlan:
    """Local fallback when the Planning Agent (ai-services) is unreachable.

    Produces the same shape as the real agent (3 briefs + the v2 question set)
    so downstream agents and the frontend behave identically — just with
    generic, non-tailored content.
    """
    role = req.position or "the target role"
    top_skills = cv.skills[:5] or ["problem solving", "communication"]
    skills_csv = ", ".join(top_skills)

    interview_brief = f"""# Interview Brief — {role}

**Candidate snapshot:** Applicant for {role}. Core skills on file: {skills_csv}.
(Mock brief — the Planning Agent was unavailable, so this is generic.)

## Competencies to assess (by priority)
- **Technical depth** (high): depth in the role's core technologies.
- **Problem solving** (medium): how they break down and solve problems.
- **Communication & collaboration** (medium): clarity and teamwork.

## Topics & questions
### Background & motivation
- Walk me through your most relevant recent project.
- Why are you interested in {role}?

### Role-specific deep dive
- How have you applied {top_skills[0]} in production?
- Describe a hard technical trade-off you made and why.

### Behavioral
- Tell me about a conflict on a team and how you handled it.
"""

    evaluation_brief = f"""# Evaluation Brief — {role}

Score the candidate on these observable criteria (mock — replace with real plan):

- **Correctness & completeness** (high): answers are accurate and address the
  question fully; strong answers include concrete examples from real work.
- **Technical depth** (high): demonstrates real understanding of {top_skills[0]},
  not surface-level keywords.
- **Communication clarity** (medium): explains reasoning clearly and concisely.
- **JD alignment** (medium): experience maps to what {role} actually requires.
"""

    assignment_brief = """ASSIGNMENT DIRECTIVE → type: coding · mode: dsa · ai_assistant: disabled · difficulty: medium

# Assignment Brief — Longest Substring Without Repeating Characters

**Task:** Given a string `s`, return the length of the **longest substring**
without repeating characters.

**Target function:** `length_of_longest_substring(s: str) -> int`

**Examples the solution should satisfy:**
- `"abcabcbb"` → `3` (`"abc"`)
- `"bbbbb"` → `1`
- `"pwwkew"` → `3` (`"wke"`)
- `""` → `0`

**Expected approach:** sliding window with a seen-character map for O(n) time.
Watch for off-by-one on the window and correct handling of empty input.
"""

    # v2 question set — mirrors the briefs' own competency list so the mock
    # plan stays internally consistent. The directive says coding, so the
    # coding phase is legal here (repair rules: coding iff type coding).
    competencies = ("Technical depth", "Problem solving",
                    "Communication & collaboration")
    phases = [
        PlanPhase(
            id="phase-1",
            kind="intro",
            title="Opening",
            questions=[
                PlanQuestion(
                    id="intro-1",
                    text=(
                        f"Walk me through your most relevant recent project "
                        f"as a {role}."
                    ),
                ),
            ],
        ),
        PlanPhase(
            id="phase-2",
            kind="qa",
            title="Core competency Q&A",
            questions=[
                PlanQuestion(
                    id=f"qa-{i}",
                    text=f"Talk me through real work that shows your {name}.",
                    competency=name,
                )
                for i, name in enumerate(competencies, 1)
            ],
        ),
        PlanPhase(
            id="phase-3",
            kind="coding",
            title="Assignment walkthrough",
            questions=[
                PlanQuestion(
                    id="coding-1",
                    text=(
                        "Restate the assignment in your own words, then talk "
                        "through your approach before you start coding."
                    ),
                ),
            ],
        ),
        PlanPhase(
            id="phase-4",
            kind="wrapup",
            title="Closing",
            questions=[
                PlanQuestion(
                    id="wrapup-1",
                    text="What questions do you have about the role or the team?",
                ),
            ],
        ),
    ]

    return InterviewPlan(
        interview_brief=interview_brief,
        evaluation_brief=evaluation_brief,
        assignment_brief=assignment_brief,
        phases=phases,
        duration_minutes=45,
        source="mock",
    )


async def generate_plan(req: PlanRequest, cv: CVFields) -> InterviewPlan:
    """Call the planning agent (ai-services); fall back to a mock plan.

    A failed/unreachable call degrades gracefully to a locally generated mock
    plan so the rest of the pipeline (link generation, interview) keeps working.
    """
    try:
        # Planning's own budget, not the 120s global one: on glm-api a full
        # brief legitimately runs ~250s, and the global budget would silently
        # degrade every such run to the mock plan below.
        async with httpx.AsyncClient(
            timeout=settings.planning_request_timeout
        ) as client:
            resp = await client.post(
                settings.planning_url, json=req.model_dump()
            )
            resp.raise_for_status()
            plan = InterviewPlan.model_validate(resp.json())
            # Normalize provenance, but keep the mock marker: plans served by
            # the mock provider (LLM_PROVIDER=mock, P4) stay identifiable as
            # demo data in storage and the UI.
            if plan.source != "mock":
                plan.source = "planning-agent"
            return plan
    except Exception as exc:  # noqa: BLE001 - any failure -> mock fallback
        logger.warning(
            "Planning agent unavailable (%s); using mock plan.", exc
        )
        return _mock_plan(req, cv)


async def refine_plan(req: PlanRefineRequest) -> InterviewPlan:
    """Call the planning agent's refine endpoint. NO mock fallback: a failed
    refine RAISES so the caller (the route) keeps the previous plan and
    surfaces a visible error — a refine must never persist garbage."""

    async with httpx.AsyncClient(
        timeout=settings.planning_request_timeout
    ) as client:
        resp = await client.post(
            settings.planning_refine_url, json=req.model_dump()
        )
        resp.raise_for_status()
        return InterviewPlan.model_validate(resp.json())
