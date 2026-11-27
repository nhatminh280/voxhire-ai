import json
import logging

from agent_framework import Agent

from app.agents.assignment.domain.prompts import build_instructions, build_user_prompt
from app.agents.assignment.domain.tools import search_problem_bank
from app.contracts import CodingMode as ContractMode, Difficulty as ContractDifficulty, SeniorityLevel
from app.infra.llm import get_chat_client, get_chat_options
from app.orchestrator.config import LEVEL_DEFAULTS, coding_plan
from app.schemas.assignment import (
    Assignment, AssignmentRequest, AssignmentType, CodingChallenge, CodingMode,
)

logger = logging.getLogger(__name__)


def _build_agent() -> Agent:
    """Create the Assignment Agent. Same MAF wiring as the Planning Agent:
    provider-agnostic OpenAI-compatible client, model/endpoint from config.

    No set_coding_assistant tool: the AI-assistant toggle is taken directly from
    the returned assignment's ``ai_assistant_enabled`` field by the caller, so an
    extra tool round-trip (which also 404s when the interview row doesn't exist
    yet during link creation) is pure overhead."""
    client = get_chat_client("assignment")
    return Agent(
        client,
        build_instructions(),
        name="AssignmentAgent",
        tools=[search_problem_bank],
    )


def _parse_assignment(text: str) -> Assignment:
    """Parse an Assignment from model text that may be fenced in ```json ... ```."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        text = text[4:].strip() if text.lstrip().startswith("json") else text.strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    return Assignment.model_validate_json(text)


async def _generate_one(req: AssignmentRequest) -> Assignment:
    """One LLM call: build the Assignment Agent's prompt for ``req`` and return a validated Assignment.

    Single path: ask for ONE JSON object matching the schema and parse it. We do
    NOT use the gateway's ``response_format`` — Gemma truncates long structured
    JSON ("Invalid JSON: EOF"), the exact failure the Planning Agent dropped JSON
    to avoid — so going straight to JSON-in-prompt skips a guaranteed-failing call
    and is faster. Retry once on a parse failure (transient truncation)."""
    agent = _build_agent()
    schema = json.dumps(Assignment.model_json_schema(), ensure_ascii=False)
    prompt = (
        f"{build_user_prompt(req)}\n\n"
        f"Return ONLY one JSON object matching this schema "
        f"(no prose, no markdown fence):\n{schema}"
    )

    last_text = ""
    for attempt in (1, 2):
        result = await agent.run(
            prompt,
            options=get_chat_options("assignment"),
        )
        last_text = (result.text or "").strip()
        if last_text:
            try:
                return _parse_assignment(last_text)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "assignment JSON parse failed (attempt %d): %s",
                    attempt, str(exc)[:160],
                )

    raise ValueError(
        f"Assignment Agent did not return valid JSON. text_head={last_text[:200]!r}"
    )


def _valid_level(level: str | None) -> SeniorityLevel | None:
    """The level if it has defaults (intern..senior), else None (old single-call behaviour)."""
    try:
        lv = SeniorityLevel((level or "").strip().lower())
    except ValueError:
        return None
    return lv if lv in LEVEL_DEFAULTS else None


def _norm(title: str) -> str:
    return title.strip().lower()


def _with_hr_items(plan, req: AssignmentRequest):  # noqa: ANN001, ANN202 (orchestrator CodingPlan)
    """HR's create-form choices beat the level rule: the number of problems
    (the last slot repeats / extra slots drop) and one difficulty for all."""
    specs = list(plan.problems)
    if req.problem_count:
        count = min(req.problem_count, 2) if plan.mode == ContractMode.project else req.problem_count
        specs = [specs[min(i, len(specs) - 1)].model_copy() for i in range(count)]  # project: <= 2 (I9)
    if req.difficulty in ("easy", "medium", "hard"):
        specs = [s.model_copy(update={"difficulty": ContractDifficulty(req.difficulty)}) for s in specs]
    return plan.model_copy(update={"problems": specs})


async def run_assignment_agent(req: AssignmentRequest) -> Assignment:
    """D2: with a valid ``level`` on the tech track, build the rule's items into ``problems[]``;
    otherwise one call as before, ``problems`` = [coding] or [].

    Items are generated one after another (Claude chọn): the problem bank has one problem per
    (domain, level), so parallel calls would return the same problem twice. Items 2..N get the
    earlier titles as ``exclude_titles``; a repeated title or a wrong ``mode`` is retried once,
    then fails.
    Any failed item fails the whole call: a half set of problems is worse than a retry."""
    level = _valid_level(req.level)
    if level is None and req.problem_count and req.track != "nontech":
        level = SeniorityLevel.mid  # HR set a problem count: the multi-problem path needs a level
    if level is None or req.track == "nontech":
        one = await _generate_one(req)
        one.problems = [one.coding] if one.coding else []
        if one.cognitive and req.quiz_questions:
            one.cognitive.questions = one.cognitive.questions[: req.quiz_questions]
        return one

    hr_raw = (req.coding_mode or "").strip().lower()  # HR may type "Project" / "DSA" (M4)
    hr_mode = ContractMode(hr_raw) if hr_raw in ("dsa", "project") else None
    plan = coding_plan(level, req.position or "", hr_mode)
    plan = _with_hr_items(plan, req)
    mode = CodingMode(plan.mode.value)  # contracts enum -> schema enum, by value
    problems: list[CodingChallenge] = []
    first: Assignment | None = None
    for i, spec in enumerate(plan.problems):
        # item 1 keeps the request's own track (None = the agent decides); later items are tech
        update = {"coding_mode": mode.value, "difficulty": spec.difficulty.value,
                  "exclude_titles": [p.title for p in problems]}
        if i:
            update["track"] = "tech"
        item_req = req.model_copy(update=update)
        used = {_norm(p.title) for p in problems}
        for attempt in (1, 2):
            one = await _generate_one(item_req)
            if one.type != AssignmentType.coding or one.coding is None:
                if i == 0 and req.track != "tech":
                    # the agent judged the role non-tech: pass its assignment through (Claude chọn)
                    one.problems = []
                    return one
                raise ValueError("Assignment Agent returned no coding item for a coding item call")
            # I3: a wrong mode means a wrong shape (starter_files vs test_cases): never relabel it
            issue = (f"mode {one.coding.mode.value!r} instead of {mode.value!r}" if one.coding.mode != mode
                     else f"repeated problem {one.coding.title!r}" if _norm(one.coding.title) in used
                     else None)
            if issue is None:
                break
            logger.warning("assignment item %d: %s (attempt %d)", i + 1, issue, attempt)
        else:
            raise ValueError(f"Assignment Agent returned {issue} for item {i + 1}")
        # the rule is authoritative for the labels: overwrite what the model chose (Claude chọn)
        one.coding.difficulty = spec.difficulty.value
        one.coding.ai_assistant_enabled = mode == CodingMode.project
        problems.append(one.coding)
        first = first or one
    return Assignment(
        type=AssignmentType.coding, summary=first.summary, coding=problems[0], problems=problems,
    )
