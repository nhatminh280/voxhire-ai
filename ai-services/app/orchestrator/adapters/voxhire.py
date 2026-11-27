"""Temporary glue between VoxHire's backend and the Orchestrator (lát 1).

Every block is a stand-in for something the team will build (requirements in
docs/orchestrator/hop-dong-api.md section 8, the K1–K4 table in section 9); delete the block when its requirement lands. Only ``serve.py`` imports this module
(and only with ``ORCHESTRATOR_VOXHIRE_GLUE=1``); the FSM never knows the glue exists.
"""

from __future__ import annotations

import logging
from typing import Any

from app.agents.planning.agent import FALLBACK_QUESTION_TEXTS
from app.contracts import (
    AssignmentContract,
    AssignmentDirective,
    CodingMode,
    CodingProblem,
    Difficulty,
    HrOverrides,
    InterviewContext,
    InterviewRequest,
    InterviewState as S,
    PlanContract,
    ProblemSpec,
    QaQuestion,
    SeniorityLevel,
    TestCase,
)
from app.orchestrator.config import LEVEL_DEFAULTS, coding_plan
from app.orchestrator.ports import AssignmentPort
from app.orchestrator.store.sessions import SessionStore, SessionView

logger = logging.getLogger(__name__)

DEFAULT_NAME = "Ứng viên"  # also the name for an empty ``candidate_name`` / ``position``
_SRC_PROBLEM = "voxhire"
_SRC_NO_PROBLEM = "voxhire-no-problem"
_HR_SKILL = "HR"  # label of an HR must-ask question, or of an approved question with no competency
_MAX_APPROVED = 40  # HrOverrides.qa_questions cap
_DEFAULT_CLOSING_MIN = 5  # the candidate's questions when HR set no minutes (Claude chọn)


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
    """Build the request: JD from position + plan briefs, CV from ``cv_fields`` (no full text exists yet)."""
    plan, cv_fields = detail.get("plan") or {}, detail.get("cv_fields") or {}
    position = _flatten(detail.get("position")) or DEFAULT_NAME
    jd = _join([position, plan.get("interview_brief"), plan.get("assignment_brief")])  # position first
    skills = ", ".join(str(s) for s in cv_fields.get("skills") or [] if str(s).strip())
    cv = _join([cv_fields.get("summary"), skills, cv_fields.get("experience"), cv_fields.get("education")])
    level = level_from_detail(detail, default_level)
    problems = problems_from_detail(detail)
    fields: dict[str, Any] = {}
    if problems:
        mode = mode_from_detail(detail)  # the type VoxHire's screen shows beats the level/position rule
        slots = coding_plan(level, position, mode).problems
        fields.update(coding_mode=mode, problems=[
            ProblemSpec(difficulty=p.difficulty, minutes=slots[min(i, len(slots) - 1)].minutes)
            for i, p in enumerate(problems)])  # minutes: the plan's slot at the same place, else the last
    approved = qa_from_detail(detail)
    if approved:
        fields["qa_questions"] = approved[:_MAX_APPROVED]  # B11
    fields.update(_structure_overrides(detail, fields.get("problems")))
    overrides = HrOverrides(**fields) if fields else None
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


def _items(detail: dict) -> list[dict]:
    """Raw coding items: ``assignment.problems`` (B3) or the single ``assignment.coding``; cognitive -> none."""
    assignment = detail.get("assignment") or {}
    if str(assignment.get("type") or "coding").lower() == "cognitive":
        return []
    items = assignment.get("problems") or ([assignment["coding"]] if assignment.get("coding") else [])
    return [p for p in items if isinstance(p, dict)]


def problems_from_detail(detail: dict) -> list[CodingProblem]:
    """Coding items of the interview: ``assignment.problems`` (B3) or the single ``assignment.coding``."""
    return [_problem(p) for p in _items(detail)]


def mode_from_detail(detail: dict) -> CodingMode | None:
    """Type of the first item (``mode``: "dsa" / "project"); missing or unknown -> ``None`` (no override).

    Read from the raw item: ``CodingProblem`` does not carry ``mode``. The first item stands for the
    whole interview (one directive, one type).
    """
    items = _items(detail)
    try:
        return CodingMode(str(items[0].get("mode") or "").strip().lower()) if items else None
    except ValueError:
        return None


def _sections(detail: dict) -> dict:
    config = detail.get("config") if isinstance(detail.get("config"), dict) else {}
    sections = config.get("sections")
    return sections if isinstance(sections, dict) else {}


def _part(sections: dict, key: str) -> dict:
    part = sections.get(key)
    return part if isinstance(part, dict) else {}


def _structure_overrides(detail: dict, problems: list[ProblemSpec] | None) -> dict:
    """Structure v2 (create form) -> Orchestrator overrides: the spoken minutes, no test part,
    the test's minutes split over its problems, and the candidate's questions with HR's facts."""
    sections = _sections(detail)
    if not sections:
        return {}
    out: dict[str, Any] = {}
    spoken = [p for p in (_part(sections, k) for k in ("intro", "technical", "behavioral"))
              if p.get("enabled", True) is not False]
    minutes = sum(int(p.get("minutes") or 0) for p in spoken)
    if minutes:
        out["qa_minutes"] = max(1, min(minutes, 30))
    test = _part(sections, "assignment")
    if test.get("enabled", True) is False:
        out["skip_coding"] = True
    elif problems and test.get("minutes"):
        each = max(1, min(int(test["minutes"]) // len(problems), 60))
        out["problems"] = [p.model_copy(update={"minutes": each}) for p in problems]
    closing = _part(sections, "candidate_questions")
    if closing.get("enabled", True) is not False:
        out["closing_minutes"] = max(1, min(int(closing.get("minutes") or _DEFAULT_CLOSING_MIN), 30))
        out["closing_facts"] = [str(f).strip() for f in closing.get("facts") or [] if str(f).strip()][:20]
    return out


# KEO TẠM — xoá khi: Assignment Agent thật sinh câu hỏi hỏi đáp từ plan (R1)
def is_planning_fallback(plan: dict | None) -> bool:
    """True when the plan is the Planning Agent's ENGLISH deterministic fallback (its LLM phases call failed).

    The English fallback questions (``FALLBACK_QUESTION_TEXTS``) would be asked in the Orchestrator's
    Vietnamese interview; the backend overwrites the plan ``source``, so the texts are the only reliable
    marker. Needs at least one question, and EVERY question of every phase must start with a fallback text.
    (The Vietnamese fallback of a Vietnamese session is a normal question set.)
    """
    phases = plan.get("phases") if isinstance(plan, dict) else None
    texts: list[str] = []
    for phase in phases if isinstance(phases, list) else []:
        questions = phase.get("questions") if isinstance(phase, dict) else None
        for raw in questions if isinstance(questions, list) else []:
            texts.append(" ".join(_flatten(raw.get("text")).split()) if isinstance(raw, dict) else "")
    return bool(texts) and all(t.startswith(FALLBACK_QUESTION_TEXTS) for t in texts)


def qa_from_plan(plan: dict | None, kinds: tuple[str, ...] = ("intro", "qa")) -> list[QaQuestion]:
    """Spoken questions of the plan: the phases of ``kinds``, kind by kind in that order, each in plan
    order; empty or repeated text dropped (R1). Each keeps ``required`` (B11 must-ask), ``competency``
    and ``probe`` (the follow-up hint, R1). ``skill``: "HR" for a must-ask or a question with no
    competency, else the competency (B11). A dropped duplicate that is must-ask makes the kept one
    must-ask (M3). Tolerant of a malformed plan (returns what it can read)."""
    phases = plan.get("phases") if isinstance(plan, dict) else None
    phases = [p for p in phases if isinstance(p, dict)] if isinstance(phases, list) else []
    out: list[QaQuestion] = []
    seen: dict[str, int] = {}  # casefolded text -> index in ``out``
    for kind in kinds:
        for phase in (p for p in phases if p.get("kind") == kind):
            questions = phase.get("questions")
            for raw in questions if isinstance(questions, list) else []:
                text = " ".join(_flatten(raw.get("text")).split()) if isinstance(raw, dict) else ""
                if not text:
                    continue
                required = bool(raw.get("required"))
                kept = seen.get(text.casefold())
                if kept is not None:
                    if required and not out[kept].required:  # M3: the must-ask flag survives the dedup
                        q = out[kept]  # M8: empty competency / probe come from the dropped must-ask copy
                        out[kept] = q.model_copy(update={
                            "required": True, "skill": _HR_SKILL,
                            "competency": q.competency or _flatten(raw.get("competency")),
                            "probe": q.probe or " ".join(_flatten(raw.get("probe")).split())})
                    continue
                seen[text.casefold()] = len(out)
                competency = _flatten(raw.get("competency"))
                out.append(QaQuestion(skill=_HR_SKILL if required else competency or _HR_SKILL, text=text,
                                      required=required, competency=competency,
                                      probe=" ".join(_flatten(raw.get("probe")).split())))
    return out


def qa_from_detail(detail: dict) -> list[QaQuestion]:
    """B11: the HR-approved spoken questions (must-ask first, ``required``, as the planning service
    placed them). The Orchestrator gets them in ``HrOverrides.qa_questions`` and asks only them. With
    structure v2 (``config.sections``) the warm-up (``intro``) questions open the list; otherwise only
    the ``qa`` phases (the other kinds stay with the Orchestrator's own flow). No question set (v1 plan
    without phases) -> ``[]``. R1: the ENGLISH planning fallback -> ``[]`` too (the Vietnamese templates
    of the Assignment port are asked instead). At most ``_MAX_APPROVED``."""
    plan = detail.get("plan")
    if is_planning_fallback(plan):
        return []
    kinds = ("intro", "qa") if _sections(detail) else ("qa",)
    return qa_from_plan(plan, kinds)[:_MAX_APPROVED]


# KEO TẠM — xoá khi: B3 (assignment.problems[] theo directive) — K2: đề code của VoxHire thay đề giả
class VoxHireAssignment:
    """Assignment port that swaps in VoxHire's coding items (K2); the quiz and the Q&A stay from
    ``base`` (the plan's / HR-approved Q&A questions travel in the request, B11 + R1)."""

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
    fallback_plan = is_planning_fallback(detail.get("plan"))  # English fallback: the Vietnamese templates
    qa = request.overrides.qa_questions if request.overrides else None  # B11 + R1: the plan's set, or none
    ports.assignment = VoxHireAssignment(ports.assignment, problems)  # always wrapped (K4 reads the source)
    view = await store.create(interview_id, request, ports=ports)
    if view.created:  # one line per glue-created session: what the glue made up
        notes = ["consent auto (K3a)", "quiz auto-submitted, score 0/N (K3b)",
                 "JD/CV built from position, plan briefs and cv_fields (K1)"]
        if not problems:
            notes.append("coding says muted, no VoxHire problem (K4)")
        logger.warning("glue_notes interview_id=%s: %s", interview_id, "; ".join(notes))
        if not qa:
            logger.warning("interview_id=%s: qa questions: template fallback (%s)", interview_id,
                           "planning fallback plan" if fallback_plan else "no plan questions")
    return view


_QUIZ_ENTRY = frozenset({"candidate_joined", "candidate_rejoined", "precheck_result"})  # events that open the quiz


# KEO TẠM — xoá khi: F2 (màn kiểm tra thiết bị, đồng ý ghi hình) — K3a: tự qua kiểm tra thiết bị
def _auto_precheck(ctx: InterviewContext, event: dict) -> list[dict]:
    """First join into precheck -> pass it with consent. Fabricated: consent is ``True``.

    Only on ``candidate_joined``: the context keeps no record of a refusal, so a rejoin could
    not tell "never asked" from "refused" and must not fake consent. An explicit
    ``precheck_result`` is never overridden.
    """
    if ctx.state == S.precheck and event.get("type") == "candidate_joined":
        return [{"type": "precheck_result", "passed": True, "consent": True, "detail": "auto (keo K3)"}]
    return []


# KEO TẠM — xoá khi: F3 (màn quiz ABCD) — K3b: tự nộp quiz
def _auto_quiz(ctx: InterviewContext, event: dict, *, just_opened: bool = False) -> list[dict]:
    """Quiz just opened -> submit it unanswered (score 0/N). Never on ``quiz_answered``.

    ``just_opened``: K3a's own precheck_result opens it (``ctx`` still shows precheck). Never
    submits a quiz the candidate has started answering.
    """
    if ctx.quiz_draft:
        return []
    if just_opened or (ctx.state == S.in_quiz and event.get("type") in _QUIZ_ENTRY):
        return [{"type": "part_submitted"}]
    return []


def follow_up(ctx: InterviewContext, event: dict) -> list[dict]:
    """Events to send after ``event`` (ctx is the state after it): K3a, then K3b.

    First join into precheck -> auto precheck_result + part_submitted; an event that opened the
    quiz -> part_submitted. Candidate input is never overridden.
    """
    precheck = _auto_precheck(ctx, event)
    return precheck + _auto_quiz(ctx, event, just_opened=bool(precheck))


# KEO TẠM — xoá khi: F3 + D3 (bài cognitive thành quiz) — K4: buổi cognitive im lặng khi làm bài
def action_filter(ctx: InterviewContext, actions: list[dict]) -> list[dict]:
    """No spoken line and no ``ui:problem`` while a session without a VoxHire coding problem sits in
    the coding part.

    The screen shows no mock item then, so the agent must not talk about one and the room must not
    show "Bài 1/N". Other ui actions (``ui:timer_warning``) pass. Limit: such a session is silent
    for ~34 minutes of the work part.
    """
    if ctx.assignment is not None and ctx.assignment.source == _SRC_NO_PROBLEM and ctx.state == S.in_coding:
        return [a for a in actions if "say" not in a and a.get("ui", {}).get("type") != "ui:problem"]
    return actions
