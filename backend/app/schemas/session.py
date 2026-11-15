"""Session (round) API shapes (SOW-01 §3.2, §4, §6)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.common.enums import InterviewStatus, SessionMode, SessionType

PhaseKind = Literal[
    "intro", "qa", "behavioral", "quiz", "coding", "project", "conversation", "closing",
]
# Phases with an enforced timer in an OA (D13); voice phases of an AI-led
# session are untimed (D11).
OA_TIMED_KINDS = frozenset({"quiz", "coding", "project"})
UNTIMED_AI_KINDS = frozenset({"intro", "qa", "behavioral", "closing"})


class Phase(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    kind: PhaseKind
    # OA: enforced; human_led: advisory; ai_led voice phases: must be absent.
    minutes: int | None = Field(default=None, ge=1, le=240)
    # id@version references into the banks, e.g. {"question_set": "…@2"}.
    refs: dict | None = None


class SessionStructure(BaseModel):
    version: int = 1
    phases: list[Phase] = Field(default_factory=list)
    context_refs: dict | None = None
    # C3: does the candidate see the cheat counter? "counter" (default) shows
    # it ("recorded for review, the interview continues"); "off" shows it to
    # the HR observer only. Never a decision either way (SOW-04 D7).
    integrity_notice: Literal["counter", "off"] = "counter"
    # SOW-13 P5: an AI-led screening may ask ONE LLM follow-up per question.
    # On by default; only an AI-led screening uses it (a structure stored
    # without the key counts as on — see snapshot_service.followups_enabled).
    followups: bool = True


class SessionCreate(BaseModel):
    type: SessionType
    mode: SessionMode
    structure: SessionStructure | None = None
    scheduled_at: datetime | None = None


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    interview_id: uuid.UUID
    order: int
    type: SessionType
    mode: SessionMode
    status: InterviewStatus
    structure: dict | None
    scheduled_at: datetime | None
    meeting_url: str | None
    has_recording: bool = False
    has_report: bool = False
    # Pre-synthesised question audio (task 3.14): None when nothing is read aloud.
    audio: dict | None = None
    created_at: datetime
