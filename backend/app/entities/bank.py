"""Question bank — SOW-03 §3. Versioned items synced from data/bank/*.json on start-up.

  ┌ problems ───────────────────────────────┐   ┌ question_sets ─────────────────┐
  │ pk          "<id>@<version>" PK         │   │ id         uuid PK             │
  │ id          stable item id              │   │ name, language en|vi           │
  │ version     1, 2, …  (edit = new row)   │   │ questions  JSON [{id, text,    │
  │ kind        quiz | dsa                  │   │   tag qa|behavioral, expected, │
  │ status      approved | draft | retired  │   │   must_ask, followup auto|off, │
  │ title, topic, difficulty, language      │   │   est_minutes}]                │
  │ content     JSON  quiz: question/options│   │ status                         │
  │             /answer · dsa: statement,   │   └────────────────────────────────┘
  │             tests[{stdin,stdout,hidden, │
  │             weight}], checker, starters,│   a test runs the SNAPSHOT taken at start
  │             reference_solution (never   │   (sessions.oa_state.snapshot)
  │             sent to a browser)          │
  └─────────────────────────────────────────┘
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid


class Problem(Base):
    """Bank item, versioned: id@version. status approved|draft|retired."""
    __tablename__ = "problems"
    pk: Mapped[str] = mapped_column(String(80), primary_key=True)  # "<id>@<version>"
    id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(8))  # quiz | dsa
    status: Mapped[str] = mapped_column(String(10), default="approved")
    title: Mapped[str] = mapped_column(String(255))
    topic: Mapped[str] = mapped_column(String(64), default="")
    difficulty: Mapped[str] = mapped_column(String(8), default="medium")
    language: Mapped[str] = mapped_column(String(4), default="en")
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)


class QuestionSet(Base):
    __tablename__ = "question_sets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    language: Mapped[str] = mapped_column(String(4), default="en")
    questions: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(10), default="approved")
