"""Document ownership: documents.owner_user_id (the uploader).

Additive only: one nullable column and an index. Existing documents are backfilled from the
ingestion job that created them when that job recorded a user; others stay without an owner
(visible to tenant admins only in ``DOCUMENT_VISIBILITY=owner`` mode).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-23
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.add_column(sa.Column('owner_user_id', sa.String(length=32), nullable=True))
        batch_op.create_index(batch_op.f('ix_documents_owner_user_id'), ['owner_user_id'], unique=False)

    op.execute(sa.text(
        "UPDATE documents SET owner_user_id = ("
        " SELECT j.created_by_user_id FROM ingestion_job_items i"
        " JOIN ingestion_jobs j ON j.id = i.job_id"
        " WHERE i.document_id = documents.id AND i.outcome = 'created' AND j.created_by_user_id IS NOT NULL"
        " ORDER BY i.created_at LIMIT 1)"
        " WHERE owner_user_id IS NULL"
    ))


def downgrade() -> None:
    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_documents_owner_user_id'))
        batch_op.drop_column('owner_user_id')
