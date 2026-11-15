"""baseline: schema as of 2026-11-15 (create_all + init_db ALTERs)

The schema every pre-Alembic database already has (models + the additive
ALTER list init_db used to run). A fresh database is built by this revision;
an existing one is brought to the same shape by the legacy ALTERs in
init_db and then stamped at 0001 — nothing here runs on it.

Revision ID: 0001
Revises:
Create Date: 2026-11-15 13:03:02.146833
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('users',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('username', sa.String(length=80), nullable=False),
    sa.Column('email', sa.String(length=255), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_users_email'), 'users', ['email'], unique=True)
    op.create_table('interviews',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('candidate_name', sa.String(length=255), nullable=True),
    sa.Column('candidate_email', sa.String(length=255), nullable=True),
    sa.Column('position', sa.String(length=255), nullable=True),
    sa.Column('jd_text', sa.Text(), nullable=False),
    sa.Column('special_requirements', sa.Text(), nullable=True),
    sa.Column('language', sa.String(length=8), nullable=False),
    sa.Column('level', sa.String(length=16), nullable=True),
    sa.Column('coding_mode', sa.String(length=16), nullable=True),
    sa.Column('config', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('cv_filename', sa.String(length=512), nullable=True),
    sa.Column('cv_path', sa.String(length=1024), nullable=True),
    sa.Column('cv_text', sa.Text(), nullable=True),
    sa.Column('cv_fields', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('plan', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('status', sa.Enum('DRAFT', 'CREATED', 'SCHEDULED', 'IN_PROGRESS', 'EVALUATING', 'COMPLETED', 'FAILED', 'CANCELED', name='interview_status', native_enum=False), nullable=False),
    sa.Column('room_name', sa.String(length=255), nullable=True),
    sa.Column('meeting_url', sa.String(length=1024), nullable=True),
    sa.Column('recording_url', sa.String(length=1024), nullable=True),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('conversation_history', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('current_code', sa.Text(), nullable=True),
    sa.Column('sandbox_files', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('last_run_result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('coding_assistant_enabled', sa.Boolean(), nullable=False),
    sa.Column('assignment', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('assignment_result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('cognitive_answers', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('assignment_finished', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('assistant_enabled', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('current_problem_index', sa.Integer(), nullable=True),
    sa.Column('problem_deadline', sa.Float(), nullable=True),
    sa.Column('candidate_session_id', sa.String(length=64), nullable=True),
    sa.Column('candidate_session_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('report', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('report_path', sa.String(length=1024), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_interviews_created_by'), 'interviews', ['created_by'], unique=False)
    op.create_table('conversation_logs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('interview_id', sa.UUID(), nullable=True),
    sa.Column('turn_index', sa.Integer(), nullable=False),
    sa.Column('source', sa.String(length=50), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('ai_prompt', sa.Text(), nullable=True),
    sa.Column('model', sa.String(length=128), nullable=True),
    sa.Column('tokens_input', sa.Integer(), nullable=False),
    sa.Column('tokens_output', sa.Integer(), nullable=False),
    sa.Column('latency_ms', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['interview_id'], ['interviews.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_conversation_logs_created_at'), 'conversation_logs', ['created_at'], unique=False)
    op.create_index(op.f('ix_conversation_logs_interview_id'), 'conversation_logs', ['interview_id'], unique=False)
    op.create_table('user_activity_logs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('interview_id', sa.UUID(), nullable=True),
    sa.Column('actor_type', sa.String(length=50), nullable=False),
    sa.Column('actor_id', sa.String(length=255), nullable=True),
    sa.Column('event_type', sa.String(length=100), nullable=False),
    sa.Column('event_data', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('ip_address', sa.String(length=45), nullable=True),
    sa.Column('user_agent', sa.String(length=512), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['interview_id'], ['interviews.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_user_activity_logs_created_at'), 'user_activity_logs', ['created_at'], unique=False)
    op.create_index(op.f('ix_user_activity_logs_event_type'), 'user_activity_logs', ['event_type'], unique=False)
    op.create_index(op.f('ix_user_activity_logs_interview_id'), 'user_activity_logs', ['interview_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_user_activity_logs_interview_id'), table_name='user_activity_logs')
    op.drop_index(op.f('ix_user_activity_logs_event_type'), table_name='user_activity_logs')
    op.drop_index(op.f('ix_user_activity_logs_created_at'), table_name='user_activity_logs')
    op.drop_table('user_activity_logs')
    op.drop_index(op.f('ix_conversation_logs_interview_id'), table_name='conversation_logs')
    op.drop_index(op.f('ix_conversation_logs_created_at'), table_name='conversation_logs')
    op.drop_table('conversation_logs')
    op.drop_index(op.f('ix_interviews_created_by'), table_name='interviews')
    op.drop_table('interviews')
    op.drop_index(op.f('ix_users_email'), table_name='users')
    op.drop_table('users')
