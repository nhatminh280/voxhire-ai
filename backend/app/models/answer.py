"""One answer of an AI-led session, with its exact boundaries (SOW-03 §3.3).

The voice worker saves it when the Orchestrator closes an answer
(``save_answer``). Times are epoch seconds on the server clock, so with the
session's ``recording_started_at`` HR can jump the recording to any answer,
and an answer whose live transcript was lost (``pending_offline``) can be
rebuilt from the recording by the batch STT job (SOW-08).
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base

# How an answer was closed (ai-services contracts.AnswerEndReason).
END_REASONS = ("button", "said_done", "silence_confirmed", "skipped", "disconnected")
# live: from the live STT; pending_offline: STT failed, batch STT fills it; done: batch-filled.
TRANSCRIPT_STATUSES = ("live", "pending_offline", "done")


class Answer(Base):
    __tablename__ = "answers"
    __table_args__ = (
        # One row per attempt at a question: a resend of the same save is a no-op,
        # a question read again (rejoin / resume) is a new attempt.
        UniqueConstraint(
            "session_id", "question_ref", "t_question_start", name="uq_answers_attempt"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    question_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    t_question_start: Mapped[float] = mapped_column(Float, nullable=False)
    t_question_end: Mapped[float | None] = mapped_column(Float, nullable=True)
    t_answer_start: Mapped[float | None] = mapped_column(Float, nullable=True)
    t_answer_end: Mapped[float] = mapped_column(Float, nullable=False)
    transcript: Mapped[str] = mapped_column(Text, nullable=False, default="")
    end_reason: Mapped[str] = mapped_column(String(32), nullable=False)
    transcript_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="live", server_default="live"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
