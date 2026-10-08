"""PostgreSQL models for coding assignments and candidate submissions."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.databases.session import Base


class CodingAssignment(Base):
    """A coding problem generated for an interview session by the Code Assignment Agent.

    difficulty_level values: 'easy' | 'medium' | 'hard'
    """

    __tablename__ = "coding_assignments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    title: Mapped[str] = mapped_column(String(512), nullable=False)
    problem_statement: Mapped[str] = mapped_column(Text, nullable=False)

    # {"time_complexity": "O(n)", "space_complexity": "O(1)", "notes": "…"}
    constraints: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # [{"id": "tc1", "input": "…", "expected_output": "…", "is_hidden": false}, …]
    test_cases: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    difficulty_level: Mapped[str] = mapped_column(String(20), nullable=False)
    time_limit_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)

    # Supported language slugs the candidate may use.
    allowed_languages: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CodingSubmission(Base):
    """A candidate's code submission for a CodingAssignment.

    status values: 'submitted' | 'running' | 'accepted' | 'wrong_answer' |
                   'runtime_error' | 'time_limit_exceeded' | 'compile_error'
    """

    __tablename__ = "coding_submissions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    assignment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("coding_assignments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("interviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    code: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(50), nullable=False)

    status: Mapped[str] = mapped_column(String(30), nullable=False, default="submitted")

    # Aggregate results: {"passed": 4, "failed": 1, "total": 5, "score": 0.8}
    test_results: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Score in [0, 1].
    score: Mapped[float | None] = mapped_column(nullable=True)
    feedback: Mapped[str | None] = mapped_column(Text, nullable=True)

    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
