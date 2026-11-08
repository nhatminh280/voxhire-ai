"""The HR observer's live questions: dictate -> polish -> queue.

HR adds a question to a part of the interview that is still running or still
to come; it is queued at the END of that part (never interrupting the
question under way). Everything follows the session language HR picked when
creating the interview (``interviews.language``): speech-to-text uses that
language's Whisper, and the polished question is written in it.

Where the queue lives depends on who runs the session:

* Orchestrator sessions (``vi``): the Orchestrator owns the queue. The event
  ``hr_question_added`` is sent synchronously, so HR learns at once whether
  it was accepted or why it was refused.
* Legacy sessions (``en``): the worker's question engine owns the queue. The
  question is relayed to the worker ONLY (``destination_identities``) — a
  room broadcast would hand the candidate's browser the question text — and
  the worker reports the outcome to the HR observer as ``ui:hr_questions``.
"""

import logging
import uuid

import httpx

from app.common.language import normalize_language
from app.config import settings
from app.models.interview import Interview
from app.services import livekit_service, orchestrator_client

logger = logging.getLogger(__name__)

PACED_KINDS = ("quiz", "qa")  # the legacy engine asks these parts verbatim
ORCHESTRATOR_PARTS = ("quiz", "qa", "coding", "project")


class HrQuestionError(Exception):
    """Refused (``status``: 409 state / 422 input / 502 upstream) with a reason for HR."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _plan_phases(interview: Interview) -> list[dict]:
    plan = interview.plan if isinstance(interview.plan, dict) else {}
    return [p for p in plan.get("phases") or [] if isinstance(p, dict)]


def existing_questions(interview: Interview) -> list[str]:
    """Every question text of the approved plan (the duplicate check's list)."""
    out: list[str] = []
    for phase in _plan_phases(interview):
        for q in phase.get("questions") or []:
            text = str(q.get("text") or "").strip() if isinstance(q, dict) else ""
            if text:
                out.append(text)
    return out


def _phase_kind(interview: Interview, phase_id: str) -> str | None:
    if orchestrator_client.enabled_for(interview):
        return phase_id if phase_id in ORCHESTRATOR_PARTS else None
    for phase in _plan_phases(interview):
        if phase.get("id") == phase_id:
            return str(phase.get("kind") or "")
    return None


async def transcribe(interview: Interview, audio: bytes, filename: str, content_type: str) -> dict:
    """HR's dictated question -> text, in the session language."""
    data = {"language": normalize_language(interview.language)}
    files = {"file": (filename or "question.webm", audio, content_type or "audio/webm")}
    try:
        async with httpx.AsyncClient(timeout=settings.ai_request_timeout) as client:
            resp = await client.post(f"{settings.hr_assist_url}/transcribe", data=data, files=files)
    except httpx.HTTPError as exc:
        logger.warning("hr transcribe unreachable: %r", exc)
        raise HrQuestionError(502, "Speech-to-text is unavailable — type the question instead") from exc
    if resp.status_code in (413, 422):
        raise HrQuestionError(422, resp.json().get("detail") or "The recording could not be used")
    if resp.status_code >= 400:
        raise HrQuestionError(502, "Speech-to-text is unavailable — type the question instead")
    return resp.json()


async def polish(interview: Interview, phase_id: str, text: str) -> dict:
    """One clean question in the session language + duplicate check."""
    kind = _phase_kind(interview, phase_id)
    if kind is None:
        raise HrQuestionError(422, "Unknown interview part")
    existing = existing_questions(interview)
    body = {
        "language": normalize_language(interview.language),
        "text": text,
        "phase_kind": kind,
        "existing": existing[:80],
    }
    try:
        async with httpx.AsyncClient(timeout=settings.ai_request_timeout) as client:
            resp = await client.post(f"{settings.hr_assist_url}/polish", json=body)
            resp.raise_for_status()
            result = resp.json()
    except httpx.HTTPError as exc:
        logger.warning("hr polish unavailable: %r", exc)
        # Never block HR: their own text, unpolished, still goes to review.
        result = {"original": text, "question": " ".join(text.split()), "polished": False,
                  "language": body["language"], "duplicate_of": None}
    dup = result.get("duplicate_of")
    if isinstance(dup, int) and 1 <= dup <= len(existing):
        result["duplicate_text"] = existing[dup - 1]
    return result


async def queue(interview: Interview, phase_id: str, text: str) -> dict:
    """Queue the reviewed question at the end of ``phase_id``."""
    text = " ".join(text.split())
    kind = _phase_kind(interview, phase_id)
    if kind is None:
        raise HrQuestionError(422, "Unknown interview part")
    qid = f"hr-{uuid.uuid4().hex[:10]}"

    if orchestrator_client.enabled_for(interview):
        event = {"type": "hr_question_added", "id": qid, "text": text, "phase": phase_id}
        try:
            view = await orchestrator_client.send_event_now(interview, event)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise HrQuestionError(409, "The interview session has not started yet") from exc
            raise HrQuestionError(502, "The interview orchestrator is unavailable") from exc
        except httpx.HTTPError as exc:
            raise HrQuestionError(502, "The interview orchestrator is unavailable") from exc
        rejected = view.get("rejected") or []
        if rejected:
            raise HrQuestionError(409, str(rejected[0]))
        return {"id": qid, "status": "queued", "items": view.get("hr_questions") or []}

    if kind not in PACED_KINDS:
        raise HrQuestionError(409, "Only the quiz and Q&A parts take HR questions")
    if not interview.room_name:
        raise HrQuestionError(409, "The interview has no live session")
    try:
        agents = await livekit_service.agent_identities(interview.room_name)
        if not agents:
            raise HrQuestionError(409, "The AI interviewer is not in the room")
        await livekit_service.send_room_data(
            interview.room_name,
            {"type": "hr:queue_question", "id": qid, "phase_id": phase_id, "text": text},
            destination_identities=agents,
        )
    except HrQuestionError:
        raise
    except Exception as exc:  # noqa: BLE001 - LiveKit unreachable
        raise HrQuestionError(502, "Failed to reach the interview room") from exc
    # The worker answers the observer with ui:hr_questions (queued / rejected).
    return {"id": qid, "status": "pending", "items": []}
