"""answers: one row per AI-led answer with its boundaries (SOW-03 §3.3, task 3.13)

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-15 15:51:57.059120
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('answers',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('session_id', sa.UUID(), nullable=False),
    sa.Column('question_ref', sa.String(length=128), nullable=False),
    sa.Column('question_text', sa.Text(), nullable=False),
    sa.Column('t_question_start', sa.Float(), nullable=False),
    sa.Column('t_question_end', sa.Float(), nullable=True),
    sa.Column('t_answer_start', sa.Float(), nullable=True),
    sa.Column('t_answer_end', sa.Float(), nullable=False),
    sa.Column('transcript', sa.Text(), nullable=False),
    sa.Column('end_reason', sa.String(length=32), nullable=False),
    sa.Column('transcript_status', sa.String(length=16), server_default='live', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['interview_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('session_id', 'question_ref', 't_question_start', name='uq_answers_attempt')
    )
    op.create_index(op.f('ix_answers_session_id'), 'answers', ['session_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_answers_session_id'), table_name='answers')
    op.drop_table('answers')
