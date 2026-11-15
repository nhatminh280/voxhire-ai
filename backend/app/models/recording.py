"""One recorder run in a session (SOW-13 P6).

Every start of a browser recorder is its own part: the candidate's camera
video (with the mixed room audio) or, in a human-led session, one speaker's
mic-only audio for the transcript. A rejoin starts a new part instead of
overwriting the old one. ``started_at`` / ``ended_at`` are epoch seconds on
the server clock, so integrity events and transcript lines map onto the
right part and offset.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base


class SessionRecording(Base):
    __tablename__ = "session_recordings"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # video | audio
    speaker: Mapped[str] = mapped_column(String(16), nullable=False)  # candidate | interviewer
    identity: Mapped[str | None] = mapped_column(String(128), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # S3 key in the recordings bucket: {session_id}/rec/{id}.webm
    key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    ended_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # recording | ready | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="recording")
    # STT segments of an audio part: [{start, end, text}] (seconds in the file).
    segments: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
