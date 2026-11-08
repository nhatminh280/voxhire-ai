import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.enums import InterviewStatus
from app.databases.session import Base


class Interview(Base):
    __tablename__ = "interviews"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # HR user who created this interview; nullable to preserve existing rows.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Candidate / role inputs
    candidate_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    candidate_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    position: Mapped[str | None] = mapped_column(String(255), nullable=True)
    jd_text: Mapped[str] = mapped_column(Text, nullable=False)
    special_requirements: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Language the interview is conducted in ("en", "vi"); flows to the agent
    # via dispatch metadata so STT/TTS/prompts switch per session.
    language: Mapped[str] = mapped_column(String(8), default="en", nullable=False)
    # Candidate seniority (intern / junior / mid / senior), chosen by HR at
    # creation (B1). Drives the Assignment Agent's problem count and
    # difficulty; None = the agent infers it (pre-B1 rows).
    level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # HR override of the coding task type ("dsa" / "project"); None = the
    # AI-side rule decides from level + position (F7).
    coding_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # HR's structured interview checklist from the create form (issue 4A):
    # an InterviewConfig dump (sections, Q&A count, duration, focus areas,
    # must-ask questions). None = no checklist (pre-4A rows, or HR left
    # every choice on its default).
    config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # CV artifacts
    cv_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    cv_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    cv_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    cv_fields: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Planning agent output
    plan: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Interview room / meeting
    status: Mapped[InterviewStatus] = mapped_column(
        Enum(InterviewStatus, name="interview_status", native_enum=False),
        default=InterviewStatus.CREATED,
        nullable=False,
    )
    room_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    meeting_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Link to the candidate's camera/voice recording in MinIO (object key).
    # Null until the recording is uploaded at the end of the session.
    recording_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Live interview state — persisted so the agent MCP server can observe in real time
    conversation_history: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    current_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Project mode (Sandpack): all files the candidate is editing, keyed by path.
    sandbox_files: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    last_run_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Code Assignment Agent output + state
    # Whether the in-machine AI coding assistant is enabled for this session
    # (DSA challenge -> False, project challenge -> True).
    coding_assistant_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    # The generated Assignment (structured output of the Code Assignment Agent).
    assignment: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # The candidate's answer + grading result for the assignment.
    assignment_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # The candidate's in-progress cognitive answers, synced live so they survive
    # an interview <-> code mode toggle (which remounts the assignment panel).
    cognitive_answers: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Whether the candidate has submitted/finished the assignment. Once true the
    # editor is locked read-only and the agent must not reopen it for editing.
    assignment_finished: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false"
    )
    # Whether the candidate's in-editor coding assistant (AI chat) is available.
    # Toggled by the interview agent via the set_coding_assistant MCP tool.
    assistant_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, server_default="true"
    )
    # Multi-problem coding part (D2, issue #2): the problem being worked on —
    # set ONLY by ui-command ui:problem (None = legacy single-problem session)
    # — and its server deadline (epoch seconds) so a reload restores both (B5).
    current_problem_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    problem_deadline: Mapped[float | None] = mapped_column(Float, nullable=True)
    # One candidate session at a time (services/candidate_session.py): the
    # tab/device holding the lease and its last heartbeat.
    candidate_session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    candidate_session_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Evaluation report (mocked for now)
    report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    report_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    @property
    def has_recording(self) -> bool:
        """Whether a session recording was uploaded (the HR list shows a
        "Recording" shortcut; the presigned link itself is minted per view)."""
        return bool(self.recording_url)
