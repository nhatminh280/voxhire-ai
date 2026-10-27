import logging

import httpx

from app.config import settings
from app.models.interview import Interview
from app.schemas.interview import AssistantMessage

logger = logging.getLogger(__name__)


def _problem_statement(interview: Interview) -> str | None:
    """The coding statement from the generated assignment.

    The assignment is generated and persisted at link creation, so its coding
    sub-object is normally present; the plan's assignment_brief is the safety
    net when the assignment is missing.
    """
    assignment = interview.assignment if isinstance(interview.assignment, dict) else {}
    coding = assignment.get("coding")
    if isinstance(coding, dict) and coding.get("statement"):
        return coding["statement"]
    plan = interview.plan if isinstance(interview.plan, dict) else {}
    return plan.get("assignment_brief") or None


async def get_assistant_reply(
    interview: Interview,
    messages: list[AssistantMessage],
    code: str | None,
    language: str,
) -> dict:
    """Forward the candidate's coding question to ai-services.

    Returns the full ai-services payload: reply, prompt, model, tokens_input,
    tokens_output. Raises on transport/HTTP failure so the API layer can
    surface a 502 — there is no useful local fallback for an LLM answer.
    """
    payload = {
        "messages": [m.model_dump() for m in messages],
        "code": code,
        "problem_statement": _problem_statement(interview),
        "language": language,
    }
    async with httpx.AsyncClient(timeout=settings.ai_request_timeout) as client:
        resp = await client.post(settings.coding_assistant_url, json=payload)
        resp.raise_for_status()
        return resp.json()
