"""Closed-set enums.

Part of the ``app.contracts`` package; see ``app/contracts/__init__.py``.
"""

from __future__ import annotations

from enum import Enum


# ---------------------------------------------------------------------------
# Enums (closed sets)
# ---------------------------------------------------------------------------


class SeniorityLevel(str, Enum):
    """Session level, chosen by HR when creating the interview (I4: intern → senior)."""

    intern = "intern"
    junior = "junior"
    mid = "mid"
    senior = "senior"
    manager = "manager"  # kept for old data; has no level defaults (orchestrator/config.py)


class Track(str, Enum):
    """Assessment track. Decides chart set + which assignment is built."""

    tech = "tech"
    nontech = "nontech"


class CodingMode(str, Enum):
    """Two flavours of a coding challenge with opposite AI-assist policy."""

    dsa = "dsa"          # self-contained algorithm — AI assistant disabled
    project = "project"  # applied build — AI assistant enabled


class AssignmentType(str, Enum):
    coding = "coding"
    cognitive = "cognitive"


class Recommendation(str, Enum):
    strong_hire = "strong_hire"
    hire = "hire"
    lean_hire = "lean_hire"
    no_hire = "no_hire"
    strong_no_hire = "strong_no_hire"


class Severity(str, Enum):
    info = "info"
    low = "low"
    medium = "medium"
    high = "high"


class RiskLevel(str, Enum):
    clean = "clean"
    low = "low"
    medium = "medium"
    high = "high"


class SessionValidity(str, Enum):
    """Outcome of the tier-2 integrity review (decision #14, option 1)."""

    pending_review = "pending_review"  # episodes exist, no human review yet
    valid = "valid"
    invalidated = "invalidated"        # confirmed cheating → re-interview; score untouched


class SessionPhase(str, Enum):
    """Which part of the live session the candidate is in (I5)."""

    quiz = "quiz"        # multiple choice on screen, agent silent (I6)
    qa = "qa"            # spoken questions
    coding = "coding"    # coding interview (intern/junior), AI assistant off
    project = "project"  # short project (mid/senior), in-page AI assistant on (I8)
    closing = "closing"  # the candidate asks, the agent answers from HR's facts (structure v2)


class InterviewState(str, Enum):
    """Explicit FSM state owned by the Orchestrator (docs/thiet-ke-bo-xuong.md §4)."""

    created = "created"
    planned = "planned"
    assigned = "assigned"
    scheduled = "scheduled"
    precheck = "precheck"          # device check, max 15' (#23)
    in_quiz = "in_quiz"
    in_qa = "in_qa"
    in_coding = "in_coding"        # coding interview or project, one clock per item (I11)
    in_closing = "in_closing"      # the candidate's questions (structure v2), after coding
    disconnected = "disconnected"  # 5' to rejoin, clock keeps running (#5)
    awaiting_hr = "awaiting_hr"    # HR decides, system decides after 24 h (#6, #20)
    evaluating = "evaluating"
    awaiting_review = "awaiting_review"  # a human reviews flagged episodes on video (#21)
    completed = "completed"
    failed = "failed"
    canceled = "canceled"


class Variant(str, Enum):
    """Internal baselines (I15). Same code, different switches (orchestrator/config.py)."""

    V1 = "V1"  # structured protocol: pre-written questions only, no adaptation
    V2 = "V2"  # V3 without the question guard
    V3 = "V3"  # the real system: adaptive + guard


class Difficulty(str, Enum):
    easy = "easy"
    medium = "medium"
    hard = "hard"


class ScoreColumn(str, Enum):
    """The 5 fixed scoring columns shared by every IT area (I3, rubric.md §4)."""

    technical_depth = "technical_depth"
    domain_knowledge = "domain_knowledge"
    problem_solving = "problem_solving"
    communication = "communication"
    collaboration = "collaboration"


class SkillKind(str, Enum):
    """Why a JD skill is asked about (I2, I2b)."""

    core = "core"            # the JD asks for it
    verify_cv = "verify_cv"  # the CV claims it: check it is real
    jd_gap = "jd_gap"        # the JD requires it, the CV is silent


class QaPurpose(str, Enum):
    main = "main"
    check = "check"                  # verification question (I2b)


class QuestionSource(str, Enum):
    prewritten = "prewritten"  # written before the session, guard-checked offline
    generated = "generated"    # generated live from the answer or the code
    fixed = "fixed"            # fixed refusal / nudge sentence, no LLM (I29.3)


class GuardResult(str, Enum):
    passed = "passed"
    blocked = "blocked"
    off = "off"                        # guard switched off (V2)
    not_applicable = "not_applicable"  # pre-written question
    regenerated = "regenerated"        # blocked once, regenerated and passed (I29.5)
    fallback = "fallback"              # guard/LLM budget spent: safe fallback sentence (I29.4)


class HrChoice(str, Enum):
    """HR buttons at 'Chờ HR quyết' (#6) and after a no-show / failed device check."""

    score_partial = "score_partial"
    cancel = "cancel"
    reschedule = "reschedule"
    continue_ = "continue"  # v2: back to the part the candidate left (spec 3.5); ``continue`` is a keyword
    rescore = "rescore"     # v2: score again what exists, after ``failed`` (spec 5.1)


class EndReason(str, Enum):
    completed = "completed"
    no_show = "no_show"                  # #19
    precheck_failed = "precheck_failed"  # #23
    hr_canceled = "hr_canceled"
    hr_timeout = "hr_timeout"            # v2: HR did not decide within ``hr_auto_cancel_hours`` of ``awaiting_hr``
    agent_failed = "agent_failed"
    time_cap = "time_cap"                # v2: the quan_sat ceiling (duration + 15') ended the session
    end_requested = "end_requested"      # v2: the interviewer / HR pressed the end button of a quan_sat session
    evaluation_failed = "evaluation_failed"  # v2: grading failed every attempt (spec 8.1); HR chooses rescore / cancel
