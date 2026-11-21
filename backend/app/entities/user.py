"""User — the ONE HR account (SOW-02 §2.1, T4).

  ┌──────────────────────────────┐
  │ users                        │   exactly one row in production;
  ├──────────────────────────────┤   interviewers / candidates have NO account
  │ id             uuid PK       │   (they work through mailed links)
  │ email          varchar UQ    │
  │ name           varchar       │
  │ password_hash  varchar       │   pbkdf2$salt$digest
  │ created_at     timestamptz   │
  └──────────────────────────────┘
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..db import Base
from .base import TS, now, uid


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str] = mapped_column(String(255), default="HR")
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(TS, default=now)
