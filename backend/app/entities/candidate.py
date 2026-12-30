"""Candidate (a person) → Case (one application) → CaseDecision (history) — SOW-01, SOW-07.

  candidates 1 ──── N cases 1 ──── 3 sessions            (see session.py)
                        │ 1
                        └──── N case_decisions            (every Save / Complete)

  ┌ candidates ───────────────────┐  ┌ cases ─────────────────────────────┐  ┌ case_decisions ──────────┐
  │ id            uuid PK         │  │ id                uuid PK          │  │ id           uuid PK     │
  │ full_name     varchar         │  │ candidate_id      FK candidates    │  │ case_id      FK cases    │
  │ email_norm    varchar  idx    │  │ candidate_name/   snapshot at      │  │ decision     hire|reject │
  │ phone_norm    varchar  idx    │  │  _email/_phone    intake           │  │              |hold       │
  │ created_at    timestamptz     │  │ position, language en|vi           │  │ note         text        │
  │ updated_at    timestamptz     │  │ jd_text, cv_text  (optional)       │  │ decided_at   timestamptz │
  └───────────────────────────────┘  │ override_reason   "different       │  │ completed    bool        │
   match rule: email_norm = OR         │                   person" reason   │  │ mail_template/subject/   │
   phone_norm = (SOW-01 §4.3)          │ final_decision/_note/decided_at    │  │  body/status/sent_at     │
                                       │ completed_at      lock (Complete)  │  └──────────────────────────┘
                                       │ rollup JSON, rollup_status         │
                                       │ rollup_generated_at, changed_at    │  changed_at > generated_at
                                       │ legal_hold        bool             │  ⇒ roll-up "out of date"
                                       └────────────────────────────────────┘
"""
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid

if TYPE_CHECKING:  # only for the string annotation `list["PhaseSession"]`
    from .session import PhaseSession


class Candidate(Base):
    """A person (SOW-01 §3.1). Matched by normalised email OR phone."""
    __tablename__ = "candidates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    full_name: Mapped[str] = mapped_column(String(255))
    email_norm: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    phone_norm: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)
    updated_at: Mapped[datetime] = mapped_column(TS, default=now, onupdate=now)


class Case(Base):
    """One application for one position: three phase sessions, a final decision."""
    __tablename__ = "cases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    candidate_id: Mapped[str] = mapped_column(ForeignKey("candidates.id"), index=True)
    candidate_name: Mapped[str] = mapped_column(String(255))
    candidate_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    candidate_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    position: Mapped[str] = mapped_column(String(255))
    language: Mapped[str] = mapped_column(String(4), default="en")
    jd_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    cv_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    final_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    rollup: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    rollup_status: Mapped[str] = mapped_column(String(16), default="none")  # none|pending|ready|failed
    rollup_generated_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(TS, default=now)  # any input of the roll-up changed
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)

    candidate: Mapped[Candidate] = relationship()
    sessions: Mapped[list["PhaseSession"]] = relationship(
        back_populates="case", order_by="PhaseSession.order", cascade="all, delete-orphan")


class CaseDecision(Base):
    __tablename__ = "case_decisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    decision: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(TS, default=now)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    mail_template: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mail_subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    mail_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    mail_status: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mail_sent_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
