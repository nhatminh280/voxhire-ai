"""Reusable items a session structure references as ``id@version`` (SOW-01 §3.4).

Editing an item bumps ``version``; a scheduled session keeps the version it
referenced, and its snapshot freezes the content at start.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base


class _BankItem:
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft"
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Earlier versions [{version, ...content fields}], so a structure that
    # still references id@<older version> resolves to what HR picked.
    history: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class Problem(_BankItem, Base):
    """A coding / project / quiz problem."""

    __tablename__ = "problems"
    CONTENT = ("title", "kind", "difficulty", "statement", "starter_code", "content", "tags")

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # dsa | project | quiz
    difficulty: Mapped[str | None] = mapped_column(String(16), nullable=True)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    # {language: code}; tests / quiz options + answer live in `content`.
    starter_code: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    tags: Mapped[list | None] = mapped_column(JSONB, nullable=True)


class QuestionSet(_BankItem, Base):
    """An ordered list of spoken questions (QA / behavioral)."""

    __tablename__ = "question_sets"
    CONTENT = ("name", "type", "language", "questions")

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)  # qa | behavioral | oa
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    # [{text, must_ask, skippable, rubric_ref}]
    questions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)


class Rubric(_BankItem, Base):
    __tablename__ = "rubrics"
    CONTENT = ("name", "criteria")

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # [{name, weight, anchors}]
    criteria: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
