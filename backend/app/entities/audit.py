"""Activity log — who did what, when (lookups, overrides, invites, reviews, decisions).

  ┌ activity_log ─────────────────────┐
  │ id          uuid PK               │
  │ case_id     idx (nullable)        │
  │ session_id  (nullable)            │
  │ actor       hr|candidate|<name>|  │
  │             system                │
  │ action      e.g. gate_override    │
  │ detail      JSON                  │
  │ at          timestamptz           │
  └───────────────────────────────────┘
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid


class Activity(Base):
    __tablename__ = "activity_log"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor: Mapped[str] = mapped_column(String(255), default="hr")
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    at: Mapped[datetime] = mapped_column(TS, default=now)


def log(db, action: str, case_id=None, session_id=None, actor="hr", **detail):
    db.add(Activity(case_id=case_id, session_id=session_id, actor=actor, action=action, detail=detail))
