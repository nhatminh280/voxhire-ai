"""session audio: pre-synthesised question audio status per session (task 3.14)

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-15 16:04:18.962301
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('interview_sessions', sa.Column('audio', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('interview_sessions', 'audio')
