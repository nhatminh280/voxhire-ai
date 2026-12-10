"""Proctoring evidence + recordings — SOW-04 (Phase 1 and 3 proctored; Phase 2 recorded only).

  sessions 1 ──── N integrity_events   (one row per episode: start … end, server clock)
           1 ──── N recording_parts    (each recorder start = one part; jump = t − part.start − 5 s)

  ┌ integrity_events ───────────────────────────┐  ┌ recording_parts ─────────────────────┐
  │ id             uuid PK                      │  │ id             uuid PK               │
  │ session_id     FK sessions                  │  │ session_id     FK sessions           │
  │ episode_id     client episode id            │  │ started_at     server clock          │
  │ kind           gaze_away|multiple_faces|... │  │ ended_at, last_chunk_at              │
  │ severity       high|medium|low              │  │ chunks         count (10 s each)     │
  │ counted        bool (inventory/unsupported  │  │ status         recording|processing| │
  │                = false)                     │  │                ready|deleted (90 d)  │
  │ started_at, ended_at                        │  │ mime                                 │
  │ details        JSON                         │  └──────────────────────────────────────┘
  │ frames         0..7 (−3 s … +3 s)           │   files: MEDIA_DIR/{sid}/rec/{rid}.webm
  │ review_status  unreviewed|confirmed|        │          MEDIA_DIR/{sid}/integrity/{eid}/{i}.jpg
  │                dismissed  (T3: confirmed ⇒  │
  │                "cheated before")            │
  │ review_note, reviewed_at                    │
  └─────────────────────────────────────────────┘
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid


class IntegrityEvent(Base):
    __tablename__ = "integrity_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    episode_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8), default="medium")
    counted: Mapped[bool] = mapped_column(Boolean, default=True)
    started_at: Mapped[datetime] = mapped_column(TS)
    ended_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    frames: Mapped[int] = mapped_column(Integer, default=0)
    review_status: Mapped[str] = mapped_column(String(12), default="unreviewed")
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


class RecordingPart(Base):
    __tablename__ = "recording_parts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(TS, default=now)
    ended_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_chunk_at: Mapped[datetime] = mapped_column(TS, default=now)
    chunks: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="recording")  # recording|processing|ready|failed|deleted
    mime: Mapped[str] = mapped_column(String(64), default="video/webm")
