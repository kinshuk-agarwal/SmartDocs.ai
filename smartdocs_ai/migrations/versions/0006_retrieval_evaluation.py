"""Retrieval evaluation runs and per-query results.

Additive only: two new tables, nothing existing is touched.

- evaluation_runs: one execution of an evaluation dataset - dataset name/version/sha256, whether
  its labels were verified, embedding model, index version, collection, retrieval configuration,
  aggregate metrics, timestamps and duration.
- evaluation_query_results: per query - expected passages, retrieved passages (with a text
  snapshot), metrics, first relevant rank, top distance.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'evaluation_runs',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('triggered_by_user_id', sa.String(length=32), nullable=True),
        sa.Column('actor', sa.String(length=320), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('dataset_name', sa.String(length=64), nullable=False),
        sa.Column('dataset_version', sa.String(length=32), nullable=False),
        sa.Column('dataset_sha256', sa.String(length=64), nullable=False),
        sa.Column('dataset_purpose', sa.String(length=32), nullable=False),
        sa.Column('labels_verified', sa.Boolean(), nullable=False),
        sa.Column('mode', sa.String(length=16), nullable=False),
        sa.Column('corpus_tenant_id', sa.String(length=32), nullable=True),
        sa.Column('embedding_model', sa.String(length=255), nullable=False),
        sa.Column('index_version', sa.String(length=32), nullable=False),
        sa.Column('collection_name', sa.String(length=128), nullable=False),
        sa.Column('retrieval_config', sa.JSON(), nullable=False),
        sa.Column('query_count', sa.Integer(), nullable=False),
        sa.Column('scored_query_count', sa.Integer(), nullable=False),
        sa.Column('invalid_query_count', sa.Integer(), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('duration_ms', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['triggered_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_evaluation_runs_tenant_started', 'evaluation_runs', ['tenant_id', 'started_at'], unique=False)

    op.create_table(
        'evaluation_query_results',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('run_id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('query_id', sa.String(length=64), nullable=False),
        sa.Column('category', sa.String(length=32), nullable=False),
        sa.Column('query', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('expected', sa.JSON(), nullable=False),
        sa.Column('retrieved', sa.JSON(), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('first_relevant_rank', sa.Integer(), nullable=True),
        sa.Column('top_distance', sa.Float(), nullable=True),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['run_id'], ['evaluation_runs.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'query_id'),
    )
    op.create_index('ix_evaluation_query_results_run_id', 'evaluation_query_results', ['run_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_evaluation_query_results_run_id', table_name='evaluation_query_results')
    op.drop_table('evaluation_query_results')
    op.drop_index('ix_evaluation_runs_tenant_started', table_name='evaluation_runs')
    op.drop_table('evaluation_runs')
