"""PostgreSQL model for silent-proctoring checkpoints (B14)."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base


class ProctorCheckpoint(Base):
    """One episode of high-severity cheating signals, shown only to HR.

    The voice worker writes these (``POST .../proctor-checkpoints``) and
    re-sends them as an episode grows; the row is keyed by the worker's
    ``checkpoint_id`` so a re-send overwrites instead of adding a line.
    ``start_s`` / ``end_s`` are seconds from the worker's proctoring t0 (the
    offset HR seeks to in the recording). Counts, kind and times only: never
    candidate speech.
    """

    __tablename__ = "proctor_checkpoints"

    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interviews.id", ondelete="CASCADE"),
        primary_key=True,
    )
    checkpoint_id: Mapped[str] = mapped_column(String(255), primary_key=True)

    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    start_ts: Mapped[float] = mapped_column(Float, nullable=False)
    end_ts: Mapped[float] = mapped_column(Float, nullable=False)
    start_s: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    end_s: Mapped[float] = mapped_column(Float, nullable=False)
    n_signals: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
