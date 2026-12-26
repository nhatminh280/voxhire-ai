"""PhaseSession (one of the 3 phases) + its people (Participant) + RescheduleRequest — SOW-01 §6, SOW-02.

  cases 1 ── 3 sessions  (order 1 oa/proctored · 2 screening/ai_led|human_led · 3 interview/human_led)
                 │ 1
                 ├── N participants          (≤ 4 visible interviewers, ≤ 2 hidden observers)
                 └── N reschedule_requests   (≤ 2 per phase, 1 open at a time)

  ┌ sessions ─────────────────────────────────────┐  ┌ participants ──────────────────────┐
  │ id              uuid PK  (phase 1 id = case id)│  │ id               uuid PK           │
  │ case_id         FK cases                       │  │ session_id       FK sessions       │
  │ order           1|2|3                          │  │ email | label    invite / open link│
  │ type            oa|screening|interview         │  │ hidden, is_hr    observer / HR     │
  │ mode            proctored|ai_led|human_led     │  │ token_hash       sha256(token)     │
  │ status          draft|invited|in_progress|     │  │ token_nonce      token=HMAC(id:n)  │
  │                 evaluating|done|canceled|skipped│  │ invite_expires_at, revoked_at     │
  │ skipped_reason  text                           │  │ display_name, joined_at (on join)  │
  │ structure       JSON  content + ai_assist +    │  │ last_mail_status/_at               │
  │                       proctoring profile       │  └────────────────────────────────────┘
  │ scheduled_at, duration_min                     │  ┌ reschedule_requests ───────────────┐
  │ link_version    ↑ on Change timeline           │  │ id, session_id FK                  │
  │ candidate_mail_status/_at                      │  │ reason (10–500), proposed JSON ≤3  │
  │ started_at, ended_at, consent_at/_ip           │  │ availability_text                  │
  │ oa_state        JSON snapshot/answers/drafts/  │  │ status open|accepted|declined|     │
  │                       deadline/result          │  │        withdrawn                   │
  │ live            JSON asked ticks, follow-ups   │  │ hr_note, created_at, resolved_at   │
  │ report          JSON report v2 (SOW-09 §3)     │  └────────────────────────────────────┘
  │ hr_evaluation, hr_decision pass|fail|hold      │
  │ hr_decided_at, gate_override                   │   display state (not stored): not_set_up,
  └────────────────────────────────────────────────┘   ready, expired — see services.phase_state
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid
from .candidate import Case  # noqa: F401 — relationship target


class PhaseSession(Base):
    """One of the three phases. status: draft|invited|in_progress|evaluating|done|canceled|skipped."""
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    order: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(16))  # oa | screening | interview
    mode: Mapped[str] = mapped_column(String(16))  # proctored | ai_led | human_led
    status: Mapped[str] = mapped_column(String(16), default="draft")
    skipped_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    structure: Mapped[dict] = mapped_column(JSON, default=dict)
    scheduled_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    duration_min: Mapped[int] = mapped_column(Integer, default=45)
    link_version: Mapped[int] = mapped_column(Integer, default=1)
    candidate_mail_status: Mapped[str | None] = mapped_column(String(255), nullable=True)
    candidate_mail_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    consent_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    consent_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    oa_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    live: Mapped[dict] = mapped_column(JSON, default=dict)  # asked questions, follow-up count…
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    hr_evaluation: Mapped[str | None] = mapped_column(Text, nullable=True)
    hr_decision: Mapped[str | None] = mapped_column(String(8), nullable=True)  # pass|fail|hold
    hr_decided_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    gate_override: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)

    case: Mapped[Case] = relationship(back_populates="sessions")
    participants: Mapped[list["Participant"]] = relationship(cascade="all, delete-orphan")


class Participant(Base):
    """Invited interviewer / observer — one row per invite, filled on join (SOW-02 §2.2)."""
    __tablename__ = "participants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)  # observer
    is_hr: Mapped[bool] = mapped_column(Boolean, default=False)
    token_hash: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    token_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)  # token = HMAC(secret, id:nonce)
    invite_expires_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    joined_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    last_mail_status: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_mail_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)


class RescheduleRequest(Base):
    __tablename__ = "reschedule_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    proposed: Mapped[list] = mapped_column(JSON, default=list)
    availability_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|accepted|declined|withdrawn
    hr_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=now)
    resolved_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
