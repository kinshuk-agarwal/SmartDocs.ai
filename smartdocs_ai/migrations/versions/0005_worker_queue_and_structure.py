"""Background ingestion worker and structured extraction.

Additive only - no column is dropped, renamed or rewritten:

- ingestion_jobs: claim/lease/retry columns for the database-backed worker queue
  (``claimed_by``, ``lease_expires_at``, ``attempts``, ``max_attempts``, ``next_attempt_at``).
  Existing jobs keep ``attempts = 0`` and their terminal status; they are never re-run.
- ingestion_job_items.current_stage: the stage an item is in (live progress for the UI).
- document_extractions: the parser output of a document version (pages + detected structure),
  so a retry resumes after parsing instead of re-parsing. Empty for existing versions: they are
  re-parsed only if they are reindexed.
- parent_chunks.section_path / section_level, chunks.section_path: the heading hierarchy of a
  section-aware chunk. NULL on existing chunks (they keep working until reindexed).

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-26
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('ingestion_jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('claimed_by', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('max_attempts', sa.Integer(), nullable=False, server_default='3'))
        batch_op.add_column(sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index('ix_ingestion_jobs_status_next', ['status', 'next_attempt_at'], unique=False)

    with op.batch_alter_table('ingestion_job_items', schema=None) as batch_op:
        batch_op.add_column(sa.Column('current_stage', sa.String(length=32), nullable=True))

    op.create_table(
        'document_extractions',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('document_id', sa.String(length=32), nullable=False),
        sa.Column('document_version_id', sa.String(length=32), nullable=False),
        sa.Column('parser', sa.String(length=64), nullable=False),
        sa.Column('page_count', sa.Integer(), nullable=True),
        sa.Column('char_count', sa.Integer(), nullable=False),
        sa.Column('pages', sa.JSON(), nullable=False),
        sa.Column('structure', sa.JSON(), nullable=True),
        sa.Column('duration_ms', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['document_version_id'], ['document_versions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('document_version_id', 'parser'),
    )
    op.create_index('ix_document_extractions_document_id', 'document_extractions', ['document_id'], unique=False)

    with op.batch_alter_table('parent_chunks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('section_path', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('section_level', sa.Integer(), nullable=True))

    with op.batch_alter_table('chunks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('section_path', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('chunks', schema=None) as batch_op:
        batch_op.drop_column('section_path')
    with op.batch_alter_table('parent_chunks', schema=None) as batch_op:
        batch_op.drop_column('section_level')
        batch_op.drop_column('section_path')
    op.drop_index('ix_document_extractions_document_id', table_name='document_extractions')
    op.drop_table('document_extractions')
    with op.batch_alter_table('ingestion_job_items', schema=None) as batch_op:
        batch_op.drop_column('current_stage')
    with op.batch_alter_table('ingestion_jobs', schema=None) as batch_op:
        batch_op.drop_index('ix_ingestion_jobs_status_next')
        batch_op.drop_column('next_attempt_at')
        batch_op.drop_column('max_attempts')
        batch_op.drop_column('attempts')
        batch_op.drop_column('lease_expires_at')
        batch_op.drop_column('claimed_by')
