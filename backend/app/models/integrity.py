"""One suspected-cheating moment in a session (SOW-13 P7, SOW-04 §6).

A row is opened by the candidate's browser when a detector fires (event id
chosen by the browser, so the start and the later end update are one row)
and closed when the condition clears. Times are epoch seconds on the
SERVER clock (the browser's ``client_now`` corrects its skew), so an event
maps onto a recording part: ``offset = started_at - recording.started_at``.
Evidence frames (look-away, extra face, phone) live in S3 and are listed in
``frames`` as ``[{key, offset_ms}]`` relative to ``started_at``.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base


class IntegrityEvent(Base):
    __tablename__ = "integrity_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The case, so "did this candidate cheat before" is one query (B1).
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, server_default="medium")
    started_at: Mapped[float] = mapped_column(Float, nullable=False)
    ended_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    frames: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
