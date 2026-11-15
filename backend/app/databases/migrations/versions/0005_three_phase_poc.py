"""three-phase POC: people, integrity events, recording parts, OA run, phase review (SOW-13)

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-15 22:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0005'
down_revision: str | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('integrity_events',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('session_id', sa.UUID(), nullable=False),
    sa.Column('interview_id', sa.UUID(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('severity', sa.String(length=16), server_default='medium', nullable=False),
    sa.Column('started_at', sa.Float(), nullable=False),
    sa.Column('ended_at', sa.Float(), nullable=True),
    sa.Column('detail', sa.Text(), nullable=True),
    sa.Column('frames', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['interview_id'], ['interviews.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['session_id'], ['interview_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_integrity_events_interview_id'), 'integrity_events', ['interview_id'], unique=False)
    op.create_index(op.f('ix_integrity_events_session_id'), 'integrity_events', ['session_id'], unique=False)

    op.create_table('session_recordings',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('session_id', sa.UUID(), nullable=False),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('speaker', sa.String(length=16), nullable=False),
    sa.Column('identity', sa.String(length=128), nullable=True),
    sa.Column('display_name', sa.String(length=255), nullable=True),
    sa.Column('key', sa.String(length=1024), nullable=True),
    sa.Column('started_at', sa.Float(), nullable=True),
    sa.Column('ended_at', sa.Float(), nullable=True),
    sa.Column('size_bytes', sa.BigInteger(), nullable=True),
    sa.Column('status', sa.String(length=16), server_default='recording', nullable=False),
    sa.Column('segments', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['interview_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_session_recordings_session_id'), 'session_recordings', ['session_id'], unique=False)

    op.add_column('interviews', sa.Column('candidate_phone', sa.String(length=32), nullable=True))
    op.add_column('interviews', sa.Column('final_decision', sa.String(length=16), nullable=True))
    op.add_column('interviews', sa.Column('final_note', sa.Text(), nullable=True))
    op.add_column('interviews', sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('interviews', sa.Column('rollup_report', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.create_index(op.f('ix_interviews_candidate_email'), 'interviews', ['candidate_email'], unique=False)
    op.create_index(op.f('ix_interviews_candidate_phone'), 'interviews', ['candidate_phone'], unique=False)

    op.add_column('interview_sessions', sa.Column('hr_evaluation', sa.Text(), nullable=True))
    op.add_column('interview_sessions', sa.Column('hr_decision', sa.String(length=16), nullable=True))
    op.add_column('interview_sessions', sa.Column('hr_evaluated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('interview_sessions', sa.Column('oa_state', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('interview_sessions', sa.Column('notepad', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('interview_sessions', sa.Column('interviewer_notes', sa.Text(), nullable=True))
    op.add_column('interview_sessions', sa.Column('transcript', postgresql.JSONB(astext_type=sa.Text()), nullable=True))

    op.add_column('session_participants', sa.Column('email', sa.String(length=255), nullable=True))
    op.add_column('session_participants', sa.Column('display_name', sa.String(length=255), nullable=True))
    op.add_column('session_participants', sa.Column('invited_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('session_participants', 'invited_at')
    op.drop_column('session_participants', 'display_name')
    op.drop_column('session_participants', 'email')

    op.drop_column('interview_sessions', 'transcript')
    op.drop_column('interview_sessions', 'interviewer_notes')
    op.drop_column('interview_sessions', 'notepad')
    op.drop_column('interview_sessions', 'oa_state')
    op.drop_column('interview_sessions', 'hr_evaluated_at')
    op.drop_column('interview_sessions', 'hr_decision')
    op.drop_column('interview_sessions', 'hr_evaluation')

    op.drop_index(op.f('ix_interviews_candidate_phone'), table_name='interviews')
    op.drop_index(op.f('ix_interviews_candidate_email'), table_name='interviews')
    op.drop_column('interviews', 'rollup_report')
    op.drop_column('interviews', 'decided_at')
    op.drop_column('interviews', 'final_note')
    op.drop_column('interviews', 'final_decision')
    op.drop_column('interviews', 'candidate_phone')

    op.drop_index(op.f('ix_session_recordings_session_id'), table_name='session_recordings')
    op.drop_table('session_recordings')
    op.drop_index(op.f('ix_integrity_events_session_id'), table_name='integrity_events')
    op.drop_index(op.f('ix_integrity_events_interview_id'), table_name='integrity_events')
    op.drop_table('integrity_events')
