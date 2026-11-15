import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import InterviewStatus, SessionMode, SessionType
from app.databases.session import Base
from app.models.session import InterviewSession


class Interview(Base):
    __tablename__ = "interviews"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # HR user who created this interview; nullable to preserve existing rows.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Candidate / role inputs. Email (lower/trimmed) and phone (digits) are
    # indexed: a new case is checked against earlier ones (SOW-13 B1).
    candidate_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    candidate_email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    candidate_phone: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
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

    # Code Assignment Agent output (case level: the design every session snapshots).
    # Whether the in-machine AI coding assistant is enabled for this session
    # (DSA challenge -> False, project challenge -> True).
    coding_assistant_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    # The generated Assignment (structured output of the Code Assignment Agent).
    assignment: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # HR's final call over all phases (SOW-13 B10): hire | reject | hold,
    # and the AI roll-up report it was made with.
    final_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    final_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rollup_report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # The rounds of this case (SOW-01). Loaded with every interview so the
    # live-state proxies below never lazy-load inside async code.
    sessions: Mapped[list["InterviewSession"]] = relationship(
        order_by="InterviewSession.order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    @property
    def primary_session(self) -> "InterviewSession":
        """The first session (id = the interview id); created on first use.

        Until the frontend moves to /sessions/{sid} (SOW-10 F2), the old
        /interviews/{id} flow runs on this session through the proxies below.
        """
        if not self.sessions:
            if self.id is None:
                self.id = uuid.uuid4()
            # Same id as the case: deterministic (seed merges stay idempotent)
            # and the Orchestrator key of the single-session flow is unchanged.
            self.sessions.append(InterviewSession(
                id=self.id,
                order=1,
                type=SessionType.SCREENING,
                mode=SessionMode.AI_LED,
                status=InterviewStatus.CREATED,
                assignment_finished=False,
                assistant_enabled=True,
            ))
        return self.sessions[0]

    @property
    def active_session(self) -> "InterviewSession":
        """The session the live-field proxies act on: the one a /sessions/{sid}
        route bound (``bind_session``), else the first session."""
        return self.__dict__.get("_bound_session") or self.primary_session

    def bind_session(self, target: "InterviewSession") -> None:
        """Point the live-field proxies at ``target`` (one of this case's sessions)."""
        if target.interview_id != self.id:
            raise ValueError("session belongs to another interview")
        self.__dict__["_bound_session"] = target

    @property
    def session_id(self) -> uuid.UUID:
        return self.active_session.id

    @property
    def session_type(self) -> str:
        return self.active_session.type

    @property
    def session_mode(self) -> str:
        return self.active_session.mode

    @property
    def has_recording(self) -> bool:
        """Whether a session recording was uploaded (the HR list shows a
        "Recording" shortcut; the presigned link itself is minted per view)."""
        return bool(self.recording_url)


def _live(name: str) -> property:
    """Read/write ``name`` on the interview's active session."""

    def get(self: Interview):
        return getattr(self.active_session, name)

    def set_(self: Interview, value) -> None:
        setattr(self.active_session, name, value)

    return property(get, set_, doc=f"Proxy to active_session.{name}.")


# Live state lives on the session; these keep `interview.<name>` working.
LIVE_FIELDS = (
    "status", "room_name", "meeting_url", "scheduled_at", "recording_url",
    "conversation_history", "current_code", "sandbox_files", "last_run_result",
    "assignment_result", "cognitive_answers", "assignment_finished",
    "assistant_enabled", "current_problem_index", "problem_deadline",
    "candidate_session_id", "candidate_session_seen_at", "report", "report_path", "snapshot",
)
for _name in LIVE_FIELDS:
    setattr(Interview, _name, _live(_name))
