"""Run configuration: V1/V2/V3 switches, per-level defaults and timing rules.

Every number the user has not fixed lives here (docs/thiet-ke-bo-xuong.md §6),
so it can change without touching the FSM.
"""

from __future__ import annotations

from collections.abc import Mapping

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
from app.proctor.episodes import EPISODE_GAP_S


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
    quiz_count: int
    quiz_minutes: int
    qa_minutes: int
    problems: list[ProblemSpec]


def _p(difficulty: Difficulty, minutes: int) -> ProblemSpec:
    return ProblemSpec(difficulty=difficulty, minutes=minutes)


_E, _M, _H = Difficulty.easy, Difficulty.medium, Difficulty.hard

# I31 (user, 2026-10-27): ~1 hour excluding the device precheck. Intern/junior:
# 2 problems x 15'; mid/senior: one 30' project. Intern vs junior differ by the
# second problem's difficulty. The coding type (DSA or project) is not here: coding_plan decides it.
LEVEL_DEFAULTS: dict[SeniorityLevel, LevelDefaults] = {
    SeniorityLevel.intern: LevelDefaults(
        quiz_count=8, quiz_minutes=8, qa_minutes=10,
        problems=[_p(_E, 15), _p(_E, 15)],
    ),
    SeniorityLevel.junior: LevelDefaults(
        quiz_count=10, quiz_minutes=10, qa_minutes=12,
        problems=[_p(_E, 15), _p(_M, 15)],
    ),
    SeniorityLevel.mid: LevelDefaults(
        quiz_count=10, quiz_minutes=10, qa_minutes=15,
        problems=[_p(_M, 30)],
    ),
    SeniorityLevel.senior: LevelDefaults(
        quiz_count=8, quiz_minutes=8, qa_minutes=18,
        problems=[_p(_H, 30)],
    ),
}


class TimingRules(BaseModel):
    """Session timing in seconds; the decision behind each number is in the comment."""

    early_join_s: int = 600        # #28 the link opens 10' early
    late_window_s: int = 300       # #19 no-show after 5'
    precheck_limit_s: int = 900    # #23
    rejoin_window_s: int = 300     # #5
    rejoin_hold_s: int = 60        # v2 §3.5: the window stands still this long after the BE hands out a join token (Claude chọn)
    hr_timeout_s: int = 86_400     # #20
    warn_before_s: int = 120       # #9
    qa_answer_grace_s: int = 120   # #9 let the last answer finish, capped (Claude chọn)
    qa_last_answer_quiet_s: float = 2.0  # R5: the last answer ends Q&A on the first tick this long after its latest fragment (Claude chọn)
    post_problem_cap_s: int = 120  # I14.6 answer window after each item (Claude chọn)
    episode_gap_s: float = EPISODE_GAP_S    # #25
    agent_retries: int = 2         # port calls retried before AgentFailed
    qa_silence_s: int = 20         # I21.4 silence in Q&A before the agent nudges
    coding_silence_s: int = 60     # silence in coding before a nudge (Claude chọn, tune after pilot)
    quan_sat_cap_extra_s: int = 900  # v2 §3.4: a quan_sat session ends by itself at duration_minutes + 15'
    cap_warn_before_s: int = 300   # v2 §3.4: a quan_sat session's ``cap_in_5m`` warning comes this long before the cap
    worker_lost_notice_s: int = 15  # v2 §3.6: no worker event this long in a room -> HR is told once
    worker_lost_hr_s: int = 120    # v2 §3.6: screening/ai: this long -> awaiting_hr (a system fault)
    hr_reminder_hours: tuple[int, ...] = (24, 48, 72)  # v2 §3.2: HR is reminded this long after awaiting_hr began; the session cancels itself at ``hr_auto_cancel_hours``
    hr_auto_cancel_hours: int = 336  # a session HR leaves undecided this long after awaiting_hr began cancels itself (14 days)
    quiz_grace_s: int = 3          # v2 §5.1: an answer sent this long after the quiz timed out still counts
    mic_muted_s: int = 5           # S2: own mic muted this long while an answer is awaited -> one fixed line
    evidence_wait_s: float = 10.0  # ORCH_EVIDENCE_WAIT_S, v2 §8.1: evaluating waits this long for ``worker_closed``
    judge_wait_s: float = 120.0    # ORCH_JUDGE_WAIT_S, v2 §8.1: ... and this long after a close for its ``judge_result``


class JobSettings(BaseModel):
    """v2 slow jobs (plan đợt 3): the AI-turn thread pool and how long a worker call waits for its turn."""

    llm_workers: int = 8       # ORCH_LLM_WORKERS: threads that run AI-turn jobs, apart from the default pool
    reply_wait_s: float = 30.0  # ORCH_REPLY_WAIT_S: a worker call waits this long (outside the lock) for its AI turn
    agent_job_timeout_s: float = 60.0  # ORCH_AGENT_JOB_TIMEOUT_S: an AI-turn job nobody runs after this long is lost


def job_settings(env: Mapping[str, str]) -> JobSettings:
    """``JobSettings`` from env; empty or blank values fall back to the defaults. A bad value is a ``ValueError``
    that names the variable (``ORCH_LLM_WORKERS`` a whole number >= 1, ``ORCH_REPLY_WAIT_S`` seconds >= 0,
    ``ORCH_AGENT_JOB_TIMEOUT_S`` seconds > 0)."""
    default = JobSettings()
    raw_workers = env.get("ORCH_LLM_WORKERS", "").strip()
    raw_wait = env.get("ORCH_REPLY_WAIT_S", "").strip()
    raw_timeout = env.get("ORCH_AGENT_JOB_TIMEOUT_S", "").strip()
    try:
        workers = int(raw_workers) if raw_workers else default.llm_workers
        if workers < 1:
            raise ValueError
    except ValueError:
        raise ValueError(f"ORCH_LLM_WORKERS must be a whole number >= 1, got {raw_workers!r}") from None
    try:
        wait = float(raw_wait) if raw_wait else default.reply_wait_s
        if not 0 <= wait < float("inf"):
            raise ValueError
    except ValueError:
        raise ValueError(f"ORCH_REPLY_WAIT_S must be seconds >= 0, got {raw_wait!r}") from None
    try:
        timeout = float(raw_timeout) if raw_timeout else default.agent_job_timeout_s
        if not 0 < timeout < float("inf"):
            raise ValueError
    except ValueError:
        raise ValueError(f"ORCH_AGENT_JOB_TIMEOUT_S must be seconds > 0, got {raw_timeout!r}") from None
    return JobSettings(llm_workers=workers, reply_wait_s=wait, agent_job_timeout_s=timeout)


def cv_analysis_enabled(env: Mapping[str, str]) -> bool:
    """``ORCH_CV_ANALYSIS``: whether a v2 AI screening session gets the Planning Agent's CV analysis in the background.
    Empty, ``1``, ``true`` or ``on`` is on (the default); ``0``, ``false`` or ``off`` is off, any case. Any other value
    is a ``ValueError`` that names the variable."""
    raw = env.get("ORCH_CV_ANALYSIS", "").strip()
    value = raw.lower()
    if value in ("", "1", "true", "on"):
        return True
    if value in ("0", "false", "off"):
        return False
    raise ValueError(f"ORCH_CV_ANALYSIS must be 1, true, on, 0, false or off, got {raw!r}")


def code_review_enabled(env: Mapping[str, str]) -> bool:
    """``ORCH_CODE_REVIEW`` (#78): whether the Inspector writes a per-problem review of an online assessment's code
    (the review never changes a score). ON BY DEFAULT, and it costs one extra LLM call (the ``inspector`` model) per OA
    problem that has code, on both paths: the Orchestrator's grade and the backend's ``/bridge/code-review``. Empty,
    ``1``, ``true`` or ``on`` is on; ``0``, ``false`` or ``off`` is off, any case. Any other value is a ``ValueError``
    that names the variable (the Orchestrator and the AI services refuse to start)."""
    raw = env.get("ORCH_CODE_REVIEW", "").strip()
    value = raw.lower()
    if value in ("", "1", "true", "on"):
        return True
    if value in ("0", "false", "off"):
        return False
    raise ValueError(f"ORCH_CODE_REVIEW must be 1, true, on, 0, false or off, got {raw!r}")


CODE_REVIEW_BUDGET_S = 45.0  # ORCH_CODE_REVIEW_BUDGET_S default


def code_review_budget_s(env: Mapping[str, str]) -> float:
    """``ORCH_CODE_REVIEW_BUDGET_S`` (#78): how long the Orchestrator's grade may wait for the code reviews of one OA,
    all problems together (they run at once); the review is skipped when less time is left. ``CODE_REVIEW_BUDGET_S``
    (45) when empty or blank; a bad value (not seconds > 0) is a ``ValueError`` that names the variable."""
    raw = env.get("ORCH_CODE_REVIEW_BUDGET_S", "").strip()
    if not raw:
        return CODE_REVIEW_BUDGET_S
    try:
        value = float(raw)
        if not 0 < value < float("inf"):
            raise ValueError
    except ValueError:
        raise ValueError(f"ORCH_CODE_REVIEW_BUDGET_S must be seconds > 0, got {raw!r}") from None
    return value


def check_code_review_env(env: Mapping[str, str]) -> None:
    """Both code-review settings are valid (``code_review_enabled``, ``code_review_budget_s``): a ``ValueError`` that
    names the variable otherwise. Called at start, so a typo stops the server instead of silently turning the review
    off at every OA."""
    code_review_enabled(env)
    code_review_budget_s(env)


class GraderSettings(BaseModel):
    """v2 grading queue (plan đợt 3, Task 6): how many sessions are graded at once and how each attempt is bounded."""

    concurrency: int = 4              # GRADER_CONCURRENCY: Inspector calls running at once (one thread each)
    attempt_timeout_s: float = 300.0  # GRADER_ATTEMPT_TIMEOUT_S: one attempt is given up after this long
    max_attempts: int = 3             # GRADER_MAX_ATTEMPTS: failed attempts before ``evaluation_failed``
    lease_s: float = 360.0            # GRADER_LEASE_S: a claimed job nobody finished is claimed again after this long
    max_age_s: float = 3600.0         # GRADER_MAX_AGE_S: a job not graded this long after its first try ended fails


def grader_settings(env: Mapping[str, str]) -> GraderSettings:
    """``GraderSettings`` from env; empty or blank values fall back to the defaults. A bad value is a ``ValueError``
    that names the variable (``GRADER_CONCURRENCY`` / ``GRADER_MAX_ATTEMPTS`` whole numbers >= 1, the two times
    seconds > 0, ``GRADER_MAX_AGE_S`` too). The lease must outlast an attempt, else a job still running would be
    claimed again."""
    default = GraderSettings()
    values: dict[str, float] = {}
    for name, field, whole in (("GRADER_CONCURRENCY", "concurrency", True),
                               ("GRADER_ATTEMPT_TIMEOUT_S", "attempt_timeout_s", False),
                               ("GRADER_MAX_ATTEMPTS", "max_attempts", True),
                               ("GRADER_LEASE_S", "lease_s", False),
                               ("GRADER_MAX_AGE_S", "max_age_s", False)):
        raw = env.get(name, "").strip()
        if not raw:
            values[field] = getattr(default, field)
            continue
        try:
            value = int(raw) if whole else float(raw)
            if not 0 < value < float("inf"):
                raise ValueError
        except ValueError:
            kind = "a whole number >= 1" if whole else "seconds > 0"
            raise ValueError(f"{name} must be {kind}, got {raw!r}") from None
        values[field] = value
    if values["lease_s"] <= values["attempt_timeout_s"]:
        raise ValueError("GRADER_LEASE_S must be longer than GRADER_ATTEMPT_TIMEOUT_S")
    return GraderSettings(**values)


def retention_days(env: Mapping[str, str]) -> int:
    """``ORCH_RETENTION_DAYS`` (spec 1): how many days a finished session (``completed`` / ``canceled`` / ``failed``)
    stays before the sweeper deletes it; 30 when empty or blank. A bad value (not a whole number >= 1) is a
    ``ValueError`` that names the variable."""
    raw = env.get("ORCH_RETENTION_DAYS", "").strip()
    if not raw:
        return 30
    try:
        days = int(raw)
        if days < 1:
            raise ValueError
    except ValueError:
        raise ValueError(f"ORCH_RETENTION_DAYS must be a whole number >= 1, got {raw!r}") from None
    return days


SAVER_SHARDS = 8  # ORCH_SAVER_SHARDS default: one checkpoint lock per shard (final review I3; Claude chọn)


def saver_shards(env: Mapping[str, str]) -> int:
    """``ORCH_SAVER_SHARDS``: how many Postgres checkpoint savers (each with its own lock) share the pool; a session's
    calls always go to the same one (``store/saver.py``). ``SAVER_SHARDS`` when empty or blank; a bad value (not a
    whole number >= 1) is a ``ValueError`` that names the variable."""
    raw = env.get("ORCH_SAVER_SHARDS", "").strip()
    if not raw:
        return SAVER_SHARDS
    try:
        shards = int(raw)
        if shards < 1:
            raise ValueError
    except ValueError:
        raise ValueError(f"ORCH_SAVER_SHARDS must be a whole number >= 1, got {raw!r}") from None
    return shards


def evaluation_waits(env: Mapping[str, str], rules: TimingRules) -> TimingRules:
    """``rules`` with the v2 evidence waits from env (``ORCH_EVIDENCE_WAIT_S``, ``ORCH_JUDGE_WAIT_S``, seconds >= 0);
    empty or blank values keep the defaults. A bad value is a ``ValueError`` that names the variable."""
    update: dict[str, float] = {}
    for name, field in (("ORCH_EVIDENCE_WAIT_S", "evidence_wait_s"), ("ORCH_JUDGE_WAIT_S", "judge_wait_s")):
        raw = env.get(name, "").strip()
        if not raw:
            continue
        try:
            value = float(raw)
            if not 0 <= value < float("inf"):
                raise ValueError
        except ValueError:
            raise ValueError(f"{name} must be seconds >= 0, got {raw!r}") from None
        update[field] = value
    return rules.model_copy(update=update) if update else rules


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


# Mid/senior positions whose name contains one of these get a project, not DSA (case-insensitive).
# Substring match, so "Reactive systems" counts too: accepted (Claude chọn).
PROJECT_KEYWORDS: tuple[str, ...] = ("frontend", "front-end", "full-stack", "fullstack", "react")


class CodingPlan(BaseModel):
    """What the candidate codes: the type and the item list."""

    mode: CodingMode
    problems: list[ProblemSpec]


def coding_plan(level: SeniorityLevel, position: str = "", mode: CodingMode | None = None) -> CodingPlan:
    """The one rule for coding type and items: intern/junior DSA; mid/senior project when the
    position matches PROJECT_KEYWORDS, else DSA; HR's ``mode`` beats the rule. Items follow the level."""
    if level not in LEVEL_DEFAULTS:
        raise ValueError(f"no defaults for level {level.value!r} (I4: intern → senior)")
    if mode is None:
        senior_side = level in (SeniorityLevel.mid, SeniorityLevel.senior)
        is_project = senior_side and any(k in position.lower() for k in PROJECT_KEYWORDS)
        mode = CodingMode.project if is_project else CodingMode.dsa
    # copies: defaults stay untouched; an HR-forced project keeps the level's items (validator allows <= 2)
    return CodingPlan(mode=mode, problems=[p.model_copy() for p in LEVEL_DEFAULTS[level].problems])


def directive_for(level: SeniorityLevel, overrides: HrOverrides | None = None,
                  position: str = "") -> AssignmentDirective:
    """Per-level defaults with HR's per-session overrides on top (I10); ``position`` picks DSA vs project."""
    if level not in LEVEL_DEFAULTS:
        raise ValueError(f"no defaults for level {level.value!r} (I4: intern → senior)")
    d, o = LEVEL_DEFAULTS[level], overrides or HrOverrides()
    plan = coding_plan(level, position, o.coding_mode)
    return AssignmentDirective(
        coding_mode=plan.mode,
        ai_assistant_enabled=plan.mode == CodingMode.project,
        quiz_count=o.quiz_count or d.quiz_count,
        quiz_minutes=o.quiz_minutes or d.quiz_minutes,
        qa_minutes=o.qa_minutes or d.qa_minutes,
        problems=[p.model_copy() for p in o.problems or plan.problems],
    )
