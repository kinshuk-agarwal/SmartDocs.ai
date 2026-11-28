"""Knowledge graph (GraphRAG): entities, mentions, relations and relation evidence.

Additive only: four new tables. Mentions and relation evidence reference their chunk with
ON DELETE CASCADE, so deleting a document's chunks removes its graph evidence. Existing documents
get graph data when they are (re)indexed or with ``python -m smartdocs_ai.cli build-graph``.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'graph_entities',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('key', sa.String(length=255), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('entity_type', sa.String(length=32), nullable=False),
        sa.Column('aliases', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'key'),
    )
    op.create_table(
        'graph_mentions',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('entity_id', sa.String(length=32), nullable=False),
        sa.Column('chunk_id', sa.String(length=32), nullable=False),
        sa.Column('document_id', sa.String(length=32), nullable=False),
        sa.Column('document_version_id', sa.String(length=32), nullable=False),
        sa.Column('surface', sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['entity_id'], ['graph_entities.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['chunk_id'], ['chunks.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_graph_mentions_entity', 'graph_mentions', ['entity_id'], unique=False)
    op.create_index('ix_graph_mentions_chunk', 'graph_mentions', ['chunk_id'], unique=False)
    op.create_table(
        'graph_relations',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('source_id', sa.String(length=32), nullable=False),
        sa.Column('target_id', sa.String(length=32), nullable=False),
        sa.Column('relation', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['source_id'], ['graph_entities.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['target_id'], ['graph_entities.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'source_id', 'target_id', 'relation'),
    )
    op.create_table(
        'graph_relation_evidence',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('tenant_id', sa.String(length=32), nullable=False),
        sa.Column('relation_id', sa.String(length=32), nullable=False),
        sa.Column('chunk_id', sa.String(length=32), nullable=False),
        sa.Column('document_id', sa.String(length=32), nullable=False),
        sa.Column('document_version_id', sa.String(length=32), nullable=False),
        sa.Column('page', sa.Integer(), nullable=True),
        sa.Column('sentence', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['relation_id'], ['graph_relations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['chunk_id'], ['chunks.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_graph_relation_evidence_relation', 'graph_relation_evidence', ['relation_id'], unique=False)
    op.create_index('ix_graph_relation_evidence_chunk', 'graph_relation_evidence', ['chunk_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_graph_relation_evidence_chunk', table_name='graph_relation_evidence')
    op.drop_index('ix_graph_relation_evidence_relation', table_name='graph_relation_evidence')
    op.drop_table('graph_relation_evidence')
    op.drop_table('graph_relations')
    op.drop_index('ix_graph_mentions_chunk', table_name='graph_mentions')
    op.drop_index('ix_graph_mentions_entity', table_name='graph_mentions')
    op.drop_table('graph_mentions')
    op.drop_table('graph_entities')
