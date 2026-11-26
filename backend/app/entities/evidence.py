"""What the evaluator reads: answers (Phase 2 AI), transcript (2 human / 3), stations, notes, scorecards.

  sessions 1 ── N answers            question_id "<qid>" | "<qid>#f1" (follow-up)
           1 ── N transcript_lines   per speaker, server-clock t (jump = t − part.start − 2 s)
           1 ── N segments           Phase 3 stations (auto: each switch / new problem)
           1 ── N session_notes      one per interviewer per station
           1 ── N session_scorecards one per interviewer

  ┌ answers ──────────────┐ ┌ transcript_lines ┐ ┌ segments ─────────────────┐ ┌ session_notes ─┐ ┌ session_scorecards ┐
  │ id, session_id FK     │ │ id, session_id   │ │ id, session_id FK         │ │ id, session_id │ │ id, session_id     │
  │ question_id           │ │ speaker, role    │ │ order, kind qa|coding     │ │ segment_id?    │ │ participant_id     │
  │ question_text, text   │ │ text             │ │ problem_ref "id@version"  │ │ participant_id │ │ author             │
  │ started_at, ended_at  │ │ t  epoch seconds │ │ started_at, ended_at      │ │ author, text   │ │ ratings JSON 1–5   │
  │ created_at            │ └──────────────────┘ │ opened_by, present JSON   │ │ updated_at     │ │ recommendation     │
  └───────────────────────┘                      │ notepad_text/_language    │ └────────────────┘ │ comment, submitted │
                                                 └───────────────────────────┘                    └────────────────────┘
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid


class Answer(Base):
    """Phase 2 AI mode answers (follow-ups use question_id '<qid>#f1')."""
    __tablename__ = "answers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    question_id: Mapped[str] = mapped_column(String(64))
    question_text: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)


class TranscriptLine(Base):
    __tablename__ = "transcript_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    speaker: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))  # candidate|interviewer|ai
    text: Mapped[str] = mapped_column(Text)
    t: Mapped[float] = mapped_column(Float)  # epoch seconds, server clock


class Segment(Base):
    """A Phase 3 station (SOW-06 §2)."""
    __tablename__ = "segments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    order: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))  # qa | coding
    problem_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime] = mapped_column(TS, default=now)
    ended_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    opened_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    present: Mapped[list] = mapped_column(JSON, default=list)
    notepad_text: Mapped[str] = mapped_column(Text, default="")
    notepad_language: Mapped[str] = mapped_column(String(32), default="plaintext")


class Note(Base):
    __tablename__ = "session_notes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    segment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    participant_id: Mapped[str] = mapped_column(String(36))
    author: Mapped[str] = mapped_column(String(255))
    text: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(TS, default=now, onupdate=now)


class Scorecard(Base):
    __tablename__ = "session_scorecards"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    participant_id: Mapped[str] = mapped_column(String(36))
    author: Mapped[str] = mapped_column(String(255))
    ratings: Mapped[dict] = mapped_column(JSON, default=dict)
    recommendation: Mapped[str] = mapped_column(String(16))
    comment: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime] = mapped_column(TS, default=now)
