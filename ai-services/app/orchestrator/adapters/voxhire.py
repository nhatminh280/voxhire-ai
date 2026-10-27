"""Temporary glue between VoxHire's backend and the Orchestrator (lát 1).

Every block is a stand-in for something the team will build (docs/orchestrator/hop-dong-api.md,
section 8); delete the block when its requirement lands. Only ``serve.py`` imports this module
(and only with ``ORCHESTRATOR_VOXHIRE_GLUE=1``); the FSM never knows the glue exists.
"""

from __future__ import annotations

import logging
from typing import Any

from app.contracts import (
    AssignmentContract,
    AssignmentDirective,
    CodingProblem,
    Difficulty,
    HrOverrides,
    InterviewContext,
    InterviewRequest,
    InterviewState as S,
    PlanContract,
    ProblemSpec,
    SeniorityLevel,
    TestCase,
)
from app.orchestrator.config import LEVEL_DEFAULTS
from app.orchestrator.ports import AssignmentPort
from app.orchestrator.sessions import SessionStore, SessionView

logger = logging.getLogger(__name__)

DEFAULT_NAME = "Ứng viên"  # also the name for an empty ``candidate_name`` / ``position``
_SRC_PROBLEM = "voxhire"
_SRC_NO_PROBLEM = "voxhire-no-problem"


# KEO TẠM — xoá khi: B8 (JD/CV toàn văn), B1 (cấp) — K1: GET /interviews/{id} -> InterviewRequest
def _flatten(value: Any) -> str:
    """Plain text of a JSON value: strings as is, lists and dicts joined, nothing -> ''."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return "; ".join(t for t in (_flatten(v) for v in value.values()) if t)
    if isinstance(value, (list, tuple)):
        return "\n".join(t for t in (_flatten(v) for v in value) if t)
    return str(value)


def _join(parts: list[Any]) -> str:
    return "\n".join(t for t in (_flatten(p) for p in parts) if t)


def level_from_detail(detail: dict, default: SeniorityLevel) -> SeniorityLevel:
    """``detail["level"]`` when it names a level with defaults (B1 will send it), else ``default``."""
    raw = str(detail.get("level") or "").strip().lower()
    try:
        level = SeniorityLevel(raw)
    except ValueError:
        return default
    return level if level in LEVEL_DEFAULTS else default  # manager has no defaults


def request_from_detail(detail: dict, default_level: SeniorityLevel) -> InterviewRequest:
    """Build the request: JD from the plan briefs, CV from ``cv_fields`` (no full text exists yet)."""
    plan, cv_fields = detail.get("plan") or {}, detail.get("cv_fields") or {}
    position = _flatten(detail.get("position")) or DEFAULT_NAME
    jd = _join([plan.get("interview_brief"), plan.get("assignment_brief")]) or position
    skills = ", ".join(str(s) for s in cv_fields.get("skills") or [] if str(s).strip())
    cv = _join([cv_fields.get("summary"), skills, cv_fields.get("experience"), cv_fields.get("education")])
    level = level_from_detail(detail, default_level)
    problems = problems_from_detail(detail)
    overrides = None
    if problems:
        defaults = LEVEL_DEFAULTS[level].problems
        overrides = HrOverrides(problems=[
            ProblemSpec(difficulty=p.difficulty, minutes=defaults[min(i, len(defaults) - 1)].minutes)
            for i, p in enumerate(problems)])  # minutes: the level's slot at the same place, else the last
    return InterviewRequest(candidate_name=_flatten(detail.get("candidate_name")) or DEFAULT_NAME,
                            position=position, jd=jd, cv=cv, level=level, scheduled_at=0, overrides=overrides)


# KEO TẠM — xoá khi: B3 (assignment.problems[] theo directive) — K2: đề code của VoxHire thay đề giả
def _difficulty(raw: Any) -> Difficulty:
    try:
        return Difficulty(str(raw or "").strip().lower())
    except ValueError:
        return Difficulty.medium  # unknown label: the middle one (Claude chọn)


def _problem(raw: dict) -> CodingProblem:
    cases = [TestCase(label=str(c.get("label") or f"Case {i + 1}"), inputs=list(c.get("inputs") or []),
                      expected=c.get("expected"))
             for i, c in enumerate(raw.get("test_cases") or []) if isinstance(c, dict)]
    extra = {k: raw[k] for k in ("function_name", "starter_code") if raw.get(k)}
    return CodingProblem(title=_flatten(raw.get("title")) or "Bài code", difficulty=_difficulty(raw.get("difficulty")),
                         statement=_flatten(raw.get("statement")), test_cases=cases, **extra)


def problems_from_detail(detail: dict) -> list[CodingProblem]:
    """Coding items of the interview: ``assignment.problems`` (B3) or the single ``assignment.coding``."""
    assignment = detail.get("assignment") or {}
    if str(assignment.get("type") or "coding").lower() == "cognitive":
        return []
    items = assignment.get("problems") or ([assignment["coding"]] if assignment.get("coding") else [])
    return [_problem(p) for p in items if isinstance(p, dict)]


class VoxHireAssignment:
    """Assignment port that swaps in VoxHire's coding items; quiz and Q&A stay from ``base``."""

    def __init__(self, base: AssignmentPort, problems: list[CodingProblem]) -> None:
        self._base, self._problems = base, problems

    def assign(self, request: InterviewRequest, plan: PlanContract, directive: AssignmentDirective,
               attempt: int) -> AssignmentContract:
        contract = self._base.assign(request, plan, directive, attempt)
        if not self._problems:  # cognitive or no problem: keep the base items, mark them for K4
            return contract.model_copy(update={"source": _SRC_NO_PROBLEM})
        return contract.model_copy(update={"problems": self._problems, "source": _SRC_PROBLEM})


async def create_from_detail(store: SessionStore, interview_id: str, detail: dict,
                             default_level: str) -> SessionView:
    """Create a session from a VoxHire detail; bad ``default_level`` or item count -> ``ValueError``."""
    level = SeniorityLevel(default_level)  # ValueError on a bad value
    if level not in LEVEL_DEFAULTS:
        raise ValueError(f"default_level {default_level!r} has no defaults")
    request = request_from_detail(detail, level)
    problems = problems_from_detail(detail)
    if not problems:
        logger.warning("interview %s: no coding problem in the detail; mock items are used", interview_id)
    ports = store.ports_factory()
    ports.assignment = VoxHireAssignment(ports.assignment, problems)  # always wrapped (K4 reads the source)
    return await store.create(interview_id, request, ports=ports)


# KEO TẠM — xoá khi: F2 (màn kiểm tra thiết bị, đồng ý ghi hình), F3 + D3 (màn quiz) — K3: tự qua precheck và quiz
def follow_up(ctx: InterviewContext, event: dict) -> list[dict]:
    """Events to send after ``event``, by the state it left: join -> device check + quiz, both automatic.

    Fabricated data: recording consent is ``True`` and the quiz is submitted unanswered (score 0/N).
    """
    if ctx.state == S.precheck:
        return [{"type": "precheck_result", "passed": True, "consent": True, "detail": "auto (keo K3)"},
                {"type": "part_submitted"}]
    if ctx.state == S.in_quiz:
        return [{"type": "part_submitted"}]
    return []


# KEO TẠM — xoá khi: F3 + D3 (bài cognitive thành quiz) — K4: buổi cognitive im lặng khi làm bài
def action_filter(ctx: InterviewContext, actions: list[dict]) -> list[dict]:
    """No spoken line while a session without a VoxHire coding problem sits in the coding part.

    The screen shows no mock item then, so the agent must not talk about one. Limit: such a
    session is silent for ~34 minutes of the work part.
    """
    if ctx.assignment is not None and ctx.assignment.source == _SRC_NO_PROBLEM and ctx.state == S.in_coding:
        return [a for a in actions if "say" not in a]
    return actions
