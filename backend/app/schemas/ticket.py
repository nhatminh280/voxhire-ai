"""Support ticket API shapes (SOW-05, tasks 5.1-5.3)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

Category = Literal["audio", "video", "editor", "ai_not_responding", "connection", "other"]

MAX_DIAGNOSTICS_CHARS = 20_000


class TicketCreate(BaseModel):
    category: Category
    message: str = Field("", max_length=1000)
    diagnostics: dict | None = None
    phase_id: str | None = Field(None, max_length=64)

    @field_validator("diagnostics")
    @classmethod
    def _small(cls, value: dict | None) -> dict | None:
        if value is not None and len(str(value)) > MAX_DIAGNOSTICS_CHARS:
            raise ValueError("diagnostics are too large")
        return value


class TicketUpdate(BaseModel):
    status: Literal["acknowledged", "resolved"]
    note: str | None = Field(None, max_length=1000)
    action: Literal["none", "extra_time", "reschedule"] = "none"


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    interview_id: UUID
    raised_by: str
    category: str
    message: str
    diagnostics: dict | None = None
    phase_id: str | None = None
    blocking: bool
    status: str
    resolution: dict | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    # Inbox context (GET /tickets only).
    candidate_name: str | None = None
    session_type: str | None = None
