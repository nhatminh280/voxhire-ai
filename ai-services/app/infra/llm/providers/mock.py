"""Mock provider — canned agent runners, zero LLM reachability (P4).

With ``LLM_PROVIDER=mock`` the REST routers answer from the fixtures under
``ai-services/mock/`` instead of calling any LLM, so the full HR flow (create
→ review → end → report) runs with no LLM endpoint reachable. The runners are
resolved through the SAME provider registry as every LLM client (the P2 seam,
``ProviderSpec.agent_runner``) — one dispatch mechanism, no second if-chain
mocking layer in the routers.

Scope (deliberate): this spec serves NO LLM clients — the three client
factories raise. Under mock, any code path that tries to build one (a voice
session, a coding-assistant chat, the MCP code review) is out of mock scope
and fails fast instead of silently reaching an endpoint.

Runners stay DETERMINISTIC: fixture content plus light derivation from the
request (position keywords, track, the plan's ASSIGNMENT DIRECTIVE) — no
timestamps, no randomness. The Postgres seed (scripts/seed_db.py) reads the
same fixtures, so demo data has a single source.
"""

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agent_framework.openai import OpenAIChatCompletionClient
from livekit.plugins import openai
from openai import AsyncOpenAI

from app.config import Settings
from app.infra.llm.providers.base import LLMProviderError, ProviderSpec
from app.schemas.assignment import Assignment, AssignmentRequest
from app.schemas.evaluation import (
    EvaluationRequest,
    EvaluationResponse,
    ScoreCard,
    Track,
)
from app.schemas.plan import (
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
    PlanRefineRequest,
    PlanRequest,
)

# Same layout rule as app/agents/interview/lifecycle.py: the fixtures sit in
# <repo>/ai-services/mock (in the image: /app/mock, app package at /app/app).
_MOCK_DIR = Path(__file__).resolve().parents[4] / "mock"

# Agents the mock provider can answer for. Anything else → None → the router
# falls through to the real agent (which then fails fast at client building).
# session_report / report_rollup: reports v2 (SOW-13 P10).
MOCK_AGENTS = ("planning", "planning_refine", "assignment", "inspector",
               "session_report", "report_rollup")

_NO_CLIENTS_MSG = (
    "the mock provider serves canned agent runners (planning/assignment/"
    "inspector) and builds no LLM clients — voice sessions, coding-assistant "
    "chat, and MCP code review are out of mock scope"
)

# First line of a plan's assignment_brief, e.g.
# "ASSIGNMENT DIRECTIVE → type: coding · mode: dsa · ai_assistant: disabled · ..."
_DIRECTIVE_RE = re.compile(
    r"^\s*ASSIGNMENT DIRECTIVE.*?type:\s*(\w+).*?mode:\s*(\w+)",
    re.IGNORECASE,
)

_ASSIGNMENT_DSA = "assignment_dsa.json"
_ASSIGNMENT_PROJECT = "assignment_project.json"
_ASSIGNMENT_COGNITIVE = "assignment_cognitive.json"


def _load_fixture(name: str) -> dict[str, Any]:
    with (_MOCK_DIR / name).open("r", encoding="utf-8") as fh:
        return json.load(fh)


# ── runners (one per REST agent; deterministic fixture answers) ────────────


def _plan_fixture_for(position: str | None) -> str:
    """Pick the plan fixture by position keyword — deterministic."""
    pos = (position or "").lower()
    if "backend" in pos:
        return "plan_backend_engineer.json"
    if "data" in pos:
        return "plan_data_scientist.json"
    return "plan_ai_engineer.json"


async def _planning_runner(req: PlanRequest) -> InterviewPlan:
    plan = InterviewPlan.model_validate(
        _load_fixture(_plan_fixture_for(req.position))
    )
    plan.source = "mock"
    return plan


async def _planning_refine_runner(req: PlanRefineRequest) -> InterviewPlan:
    """Deterministic refine answer: every brief + phase carried over AS-IS,
    with ONE appended qa question carrying the HR message verbatim —
    assertable, no randomness. Ids are re-assigned positionally exactly like
    the real agent's repair step."""
    plan = req.plan.model_copy(deep=True)
    phases = list(plan.phases or [])
    question = PlanQuestion(id="?", text=f"HR refinement: {req.message.strip()}")
    target = next(
        (p for p in phases if p.kind == "qa"), phases[-1] if phases else None
    )
    if target is None:
        # plan without a question set (v1 row): refine materializes one qa phase
        target = PlanPhase(id="?", kind="qa", title="Core Q&A", questions=[])
        phases = [target]
    if len(target.questions) >= 6:  # keep the repair-step ceiling (≤6/phase)
        target.questions = target.questions[:5]
    target.questions.append(question)
    for n, phase in enumerate(phases, 1):
        phase.id = f"phase-{n}"
        for m, q in enumerate(phase.questions, 1):
            q.id = f"{phase.kind}-{m}"
    plan.phases = phases
    return plan


def _assignment_fixture_for(req: AssignmentRequest) -> str:
    """Explicit track/mode wins; else honor the plan's ASSIGNMENT DIRECTIVE
    (the same first line the real agent reads); else the dsa default."""
    if req.track == "nontech":
        return _ASSIGNMENT_COGNITIVE
    mode = req.coding_mode
    if mode is None:
        first_line = (req.assignment_brief or "").split("\n", 1)[0]
        match = _DIRECTIVE_RE.match(first_line)
        if match:
            directive_type, mode = match.group(1).lower(), match.group(2).lower()
            if directive_type == "cognitive":
                return _ASSIGNMENT_COGNITIVE
    if mode == "project":
        return _ASSIGNMENT_PROJECT
    if mode == "cognitive":
        return _ASSIGNMENT_COGNITIVE
    return _ASSIGNMENT_DSA


async def _assignment_runner(req: AssignmentRequest) -> Assignment:
    assignment = Assignment.model_validate(
        _load_fixture(_assignment_fixture_for(req))
    )
    assignment.source = "mock"
    return assignment


def _evaluation_track(req: EvaluationRequest) -> str:
    """Mirror the real agent's first derivation branches: explicit track,
    else the assignment's type (coding → tech, cognitive → nontech)."""
    if req.track in ("tech", "nontech"):
        return req.track
    asg_type = (req.assignment or {}).get("type")
    if asg_type == "cognitive":
        return "nontech"
    return "tech"


async def _inspector_runner(req: EvaluationRequest) -> EvaluationResponse:
    # Lazy import: the runner is the only mock path that needs the agent
    # module (for the deterministic integrity/coverage rollups), and
    # providers stay importable without pulling the agent framework.
    from app.agents.inspector.agent import _summarize_coverage, _summarize_integrity

    track = _evaluation_track(req)
    # Built from the real schema: the fixture is validated THROUGH ScoreCard
    # (a malformed fixture fails loudly), identity stamped from the request
    # like the real path's _backfill, and the report dict gets the exact
    # shape the real agent emits (scorecard + integrity + is_mock) —
    # integrity and coverage computed by the real deterministic code from
    # the request's proctor events and plan phases + transcript tags.
    scorecard = ScoreCard.model_validate(
        _load_fixture(
            "evaluation_tech.json"
            if track == "tech"
            else "evaluation_nontech.json"
        )
    )
    scorecard.candidate_name = req.candidate_name or scorecard.candidate_name
    scorecard.position = req.position or scorecard.position
    scorecard.track = Track.tech if track == "tech" else Track.nontech

    report = scorecard.model_dump(mode="json")
    report["integrity"] = _summarize_integrity(req.proctor_events).model_dump(
        mode="json"
    )
    coverage = _summarize_coverage(req)
    if coverage is not None:
        report["coverage"] = coverage.model_dump(mode="json")
    report["is_mock"] = True

    return EvaluationResponse(
        interview_id=req.interview_id,
        report=report,
        report_markdown="",
        pdf_base64="",  # no PDF under mock — the backend's /report.pdf 404s
        source="mock",
    )


async def _session_report_runner(req: Any) -> Any:
    # Lazy import (like the inspector runner): providers stay importable alone.
    from app.agents.session_report.agent import mock_session_report

    return await mock_session_report(req)


async def _report_rollup_runner(req: Any) -> Any:
    from app.agents.session_report.agent import mock_rollup

    return await mock_rollup(req)


# ── the spec ────────────────────────────────────────────────────────────────


class MockProviderSpec(ProviderSpec):
    """``llm_provider: mock`` — canned runners, no clients, no reachability."""

    provider_id = "mock"

    def chat_client(self, purpose: str) -> OpenAIChatCompletionClient:
        raise LLMProviderError(_NO_CLIENTS_MSG)

    def raw_async_client(self, purpose: str) -> AsyncOpenAI:
        raise LLMProviderError(_NO_CLIENTS_MSG)

    def livekit_llm(self) -> openai.LLM:
        raise LLMProviderError(_NO_CLIENTS_MSG)

    def agent_runner(
        self, agent: str
    ) -> Callable[[Any], Awaitable[Any]] | None:
        if agent not in MOCK_AGENTS:
            return None
        return {
            "planning": _planning_runner,
            "planning_refine": _planning_refine_runner,
            "assignment": _assignment_runner,
            "inspector": _inspector_runner,
            "session_report": _session_report_runner,
            "report_rollup": _report_rollup_runner,
        }[agent]
