"""Run configuration: V1/V2/V3 switches, per-level defaults and timing rules.

Every number the user has not fixed lives here (docs/thiet-ke-bo-xuong.md §6),
so it can change without touching the FSM.
"""

from __future__ import annotations

from pydantic import BaseModel

from app.contracts import (
    AssignmentDirective,
    CodingMode,
    Difficulty,
    HrOverrides,
    ProblemSpec,
    SeniorityLevel,
    Variant,
)


class Switches(BaseModel):
    """The three I15 switches; V1/V2/V3 are named presets of them (I13 dropped 2026-10-22)."""

    followups: bool      # follow-up questions based on the answer
    code_aware: bool     # questions anchored to the code just written (I14)
    guard: bool          # live-generated questions pass the guard before being spoken


_SWITCHES: dict[Variant, Switches] = {
    Variant.V1: Switches(followups=False, code_aware=False, guard=False),
    Variant.V2: Switches(followups=True, code_aware=True, guard=False),
    Variant.V3: Switches(followups=True, code_aware=True, guard=True),
}


def switches_for(variant: Variant) -> Switches:
    """Switches of a variant (V1: none, V2: all but the guard, V3: all)."""
    return _SWITCHES[variant].model_copy()  # a copy: callers cannot change the variant table


class LevelDefaults(BaseModel):
    coding_mode: CodingMode
    quiz_count: int
    quiz_minutes: int
    qa_minutes: int
    problems: list[ProblemSpec]


def _p(difficulty: Difficulty, minutes: int) -> ProblemSpec:
    return ProblemSpec(difficulty=difficulty, minutes=minutes)


_E, _M, _H = Difficulty.easy, Difficulty.medium, Difficulty.hard

# I31 (user, 2026-10-27): ~1 hour excluding the device precheck. Intern/junior:
# 2 problems x 15'; mid/senior: one 30' project. Intern vs junior differ by the
# second problem's difficulty. Intern/junior code DSA, mid/senior a project (I7, I9).
LEVEL_DEFAULTS: dict[SeniorityLevel, LevelDefaults] = {
    SeniorityLevel.intern: LevelDefaults(
        coding_mode=CodingMode.dsa, quiz_count=8, quiz_minutes=8, qa_minutes=10,
        problems=[_p(_E, 15), _p(_E, 15)],
    ),
    SeniorityLevel.junior: LevelDefaults(
        coding_mode=CodingMode.dsa, quiz_count=10, quiz_minutes=10, qa_minutes=12,
        problems=[_p(_E, 15), _p(_M, 15)],
    ),
    SeniorityLevel.mid: LevelDefaults(
        coding_mode=CodingMode.project, quiz_count=10, quiz_minutes=10, qa_minutes=15,
        problems=[_p(_M, 30)],
    ),
    SeniorityLevel.senior: LevelDefaults(
        coding_mode=CodingMode.project, quiz_count=8, quiz_minutes=8, qa_minutes=18,
        problems=[_p(_H, 30)],
    ),
}


class TimingRules(BaseModel):
    """Session timing in seconds; the decision behind each number is in the comment."""

    early_join_s: int = 600        # #28 the link opens 10' early
    late_window_s: int = 300       # #19 no-show after 5'
    precheck_limit_s: int = 900    # #23
    rejoin_window_s: int = 300     # #5
    hr_timeout_s: int = 86_400     # #20
    warn_before_s: int = 120       # #9
    qa_answer_grace_s: int = 120   # #9 let the last answer finish, capped (Claude chọn)
    post_problem_cap_s: int = 120  # I14.6 answer window after each item (Claude chọn)
    episode_gap_s: float = 10.0    # #25
    agent_retries: int = 2         # port calls retried before AgentFailed
    qa_silence_s: int = 20         # I21.4 silence in Q&A before the agent nudges
    coding_silence_s: int = 60     # silence in coding before a nudge (Claude chọn, tune after pilot)


class InterviewRules(BaseModel):
    """Live Interview Agent turn rules (I14, I20, I29, I30); counts, not seconds, unless named _s."""

    followups_per_main: int = 2             # I20, I29: every model turn under a main question counts
    hints_per_problem: int = 2              # I14.4
    think_aloud_per_problem: int = 2        # I14.5
    coding_nudges_per_problem: int = 1      # Claude chọn
    coding_min_gap_s: int = 120             # I14.2 min gap between coding questions
    consecutive_failures_to_fail: int = 3   # I29: failed turns in a row before the session fails
    context_word_cap: int = 1100            # Claude chọn
    prompt_version: str = "v5"              # I30
    guard_prompt_version: str = "v1"
    generation_agents: tuple[str, ...] = ("interview", "interview", "interview_fallback")  # I29.4 last try: fallback model
    max_generation_calls: int = 3           # I29.5 shared by retry, fallback model and regeneration
    max_guard_calls: int = 2                # I29.5
    turn_deadline_s: float = 15.0           # I29.5 whole turn, then safe fallback
    guard_agent: str = "guard"


def directive_for(level: SeniorityLevel, overrides: HrOverrides | None = None) -> AssignmentDirective:
    """Per-level defaults with HR's per-session overrides on top (I10)."""
    if level not in LEVEL_DEFAULTS:
        raise ValueError(f"no defaults for level {level.value!r} (I4: intern → senior)")
    d, o = LEVEL_DEFAULTS[level], overrides or HrOverrides()
    return AssignmentDirective(
        coding_mode=d.coding_mode,
        ai_assistant_enabled=d.coding_mode == CodingMode.project,
        quiz_count=o.quiz_count or d.quiz_count,
        quiz_minutes=o.quiz_minutes or d.quiz_minutes,
        qa_minutes=o.qa_minutes or d.qa_minutes,
        problems=[p.model_copy() for p in o.problems or d.problems],  # copies: defaults stay untouched
    )
