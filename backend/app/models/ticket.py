"""A support ticket ("Báo lỗi", SOW-05, task 5.1).

Raised by the candidate (room, lobby), the interviewer, or the system when a
session pauses after its retries ran out (SOW-08). A blocking one (the
candidate cannot answer: audio / video / editor) pauses an AI-led session
until the candidate continues or HR resolves it. The AI never decides the
outcome of a ticket.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base

CATEGORIES = ("audio", "video", "editor", "ai_not_responding", "connection", "other")
BLOCKING_CATEGORIES = frozenset({"audio", "video", "editor"})  # the candidate cannot answer
RAISED_BY = ("candidate", "interviewer", "system")
STATUSES = ("open", "acknowledged", "resolved")


class SupportTicket(Base):
    __tablename__ = "support_tickets"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    raised_by: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Browser / device / connection state the page attached (no PII beyond the session).
    diagnostics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    phase_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blocking: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open", index=True
    )
    # {note, action: none | extra_time | reschedule}
    resolution: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
