"""Answers of an AI-led session and HR's session controls (task 3.13).

SOW-03 §3.3: the worker saves every closed answer with its boundaries.
SOW-08: a session is never canceled by the system — only HR resumes,
reschedules or cancels it.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

EndReason = Literal["button", "said_done", "silence_confirmed", "skipped", "disconnected"]
TranscriptStatus = Literal["live", "pending_offline", "done"]


class SaveAnswerRequest(BaseModel):
    """The Orchestrator's ``save_answer`` effect, as the voice worker relays it."""

    question_id: str = Field(..., min_length=1, max_length=128)
    question_text: str = Field(..., max_length=5000)
    t_question_start: float = Field(..., ge=0)
    t_question_end: float | None = Field(None, ge=0)
    t_answer_start: float | None = Field(None, ge=0)
    t_answer_end: float = Field(..., ge=0)
    transcript: str = Field("", max_length=50_000)
    end_reason: EndReason
    transcript_status: TranscriptStatus = "live"


class AnswerOut(BaseModel):
    id: UUID
    question_id: str
    question_text: str
    t_question_start: float
    t_question_end: float | None
    t_answer_start: float | None
    t_answer_end: float
    transcript: str
    end_reason: str
    transcript_status: str
    created_at: datetime


class SaveAnswerResponse(BaseModel):
    ok: bool = True
    answer_id: UUID
    duplicate: bool = False  # the same attempt was saved already (a resend)


class AnswerListResponse(BaseModel):
    session_id: UUID
    answers: list[AnswerOut]


class RescheduleRequest(BaseModel):
    scheduled_at: str = Field(..., description="ISO-8601, in the future")


class CancelRequest(BaseModel):
    reason: str | None = Field(None, max_length=500)


class SessionControlResponse(BaseModel):
    session_id: UUID
    status: str
    # The Orchestrator's state after the action; None when the session is not
    # Orchestrator-run (e.g. an English session on the legacy path).
    fsm_state: str | None = None
    scheduled_at: datetime | None = None
    invite_email_sent: bool | None = None


class AudioRequest(BaseModel):
    # False: make the missing audio again; True: let the session start without it.
    force: bool = False


class AudioStatus(BaseModel):
    """A session's pre-synthesised question audio (task 3.14); HR shows "audio pending"."""

    status: Literal["pending", "ready", "failed"] | None = None
    done: int = 0
    total: int | None = None
    forced: bool = False
    error: str | None = None

    @classmethod
    def of(cls, audio: dict | None) -> "AudioStatus | None":
        if audio is None:
            return None
        return cls(status=audio.get("status"), done=audio.get("done") or 0,
                   total=audio.get("total"), forced=bool(audio.get("forced")),
                   error=audio.get("error"))
