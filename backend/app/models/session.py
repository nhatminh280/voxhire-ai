"""One live round of an interview (SOW-01 §3.2-3.3).

An ``Interview`` is the candidate case (CV, JD, level); each of its sessions
(OA, screening, technical) has its own structure, room, live state,
recording and report. Live-state columns mirror the ones still on
``interviews`` until the contract release drops those (SOW-01 §5).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.enums import InterviewStatus
from app.databases.session import Base

# Mirrors common.enums.ALLOWED_SESSION_MODES.
_ALLOWED_PAIRS = (
    "(type = 'oa' AND mode = 'proctored') OR "
    "(type = 'screening' AND mode IN ('ai_led', 'human_led')) OR "
    "(type = 'technical' AND mode = 'human_led')"
)


class InterviewSession(Base):
    __tablename__ = "interview_sessions"
    __table_args__ = (
        UniqueConstraint("interview_id", "order", name="uq_interview_sessions_order"),
        CheckConstraint(_ALLOWED_PAIRS, name="ck_interview_sessions_type_mode"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    # Phases + references to bank items (SOW-01 §4); editable until scheduled.
    structure: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Frozen copy of every referenced item, written at session start.
    snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Pre-synthesised question audio (SOW-09 D17, task 3.14): None when the
    # session reads nothing aloud; else {status: pending|ready|failed, voice,
    # language, done, total, keys: {digest: s3 key}, forced, error}.
    audio: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    status: Mapped[InterviewStatus] = mapped_column(
        Enum(InterviewStatus, name="interview_status", native_enum=False),
        default=InterviewStatus.CREATED,
        nullable=False,
    )
    # Orchestrator state mirror (SOW-11).
    fsm_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    room_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    meeting_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Recording (SOW-04): object key + server time the recording started,
    # so flag timestamps map to offsets in the file.
    recording_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    recording_started_at: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Live state (moved from interviews).
    conversation_history: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    current_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    sandbox_files: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    last_run_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    assignment_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    cognitive_answers: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    assignment_finished: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false"
    )
    assistant_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, server_default="true"
    )
    current_problem_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    problem_deadline: Mapped[float | None] = mapped_column(Float, nullable=True)
    candidate_session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    candidate_session_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    report_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # SOW-13 (three-phase POC).
    # HR's evaluation of this phase (B8): free text + pass | fail | hold.
    hr_evaluation: Mapped[str | None] = mapped_column(Text, nullable=True)
    hr_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hr_evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # OA test run (B4, no Orchestrator): {started_at, deadline, answers, code,
    # runs, result, submitted_at, auto}, times in epoch seconds.
    oa_state: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Phase-3 shared notepad (B9): {text, mode, problem, updated_at}.
    notepad: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    interviewer_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Speaker-labelled transcript of a human-led session, built after it from
    # the per-speaker audio tracks: [{speaker, name, t, start_s, end_s, text}].
    transcript: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class SessionParticipant(Base):
    """Who may join a session and as what (replaces the ``hr-<id>`` identity convention)."""

    __tablename__ = "session_participants"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Null for the candidate (they have no account, only a link token).
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    livekit_identity: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Interviewers have no account (SOW-13 P2): HR invites them by email and
    # they type a display name when they open the interviewer link.
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    invited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
