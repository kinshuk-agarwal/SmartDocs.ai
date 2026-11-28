"""Temporary documents: uploads that belong to one sign-in session and are purged when it ends.

Additive only: one nullable, indexed column on ``documents``.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.add_column(sa.Column('temporary_session_id', sa.String(length=32), nullable=True))
        batch_op.create_index(batch_op.f('ix_documents_temporary_session_id'), ['temporary_session_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_documents_temporary_session_id'))
        batch_op.drop_column('temporary_session_id')
