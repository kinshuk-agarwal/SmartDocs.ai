"""Knowledge domains, document types, custom metadata, classifications and parent-child chunks.

Additive only: new tables, and new nullable (or server-defaulted) columns on ``tenants``,
``documents`` and ``chunks``. On SQLite every added column is a plain ``ALTER TABLE ... ADD
COLUMN`` (no table rebuild), which is why the new reference columns on existing tables
(``documents.document_type_id``, ``chunks.parent_chunk_id``) are not foreign keys; the service
layer validates them. Existing rows keep their data: documents become ``unclassified`` and
existing chunks keep ``chunk_level = NULL`` (flat chunks) until they are re-indexed.

The default taxonomy is seeded per tenant by the application (``ensure_tenant``), not here,
because it is tenant data and configurable (``TAXONOMY_SEED_TEMPLATES``).

Generated with ``alembic revision --autogenerate`` and reviewed by hand.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('document_types',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('aliases', sa.JSON(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('template_key', sa.String(length=64), nullable=True),
    sa.Column('external_id', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_document_types_tenant_id_tenants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_document_types')),
    sa.UniqueConstraint('tenant_id', 'key', name=op.f('uq_document_types_tenant_id_key'))
    )
    with op.batch_alter_table('document_types', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_document_types_tenant_id'), ['tenant_id'], unique=False)

    op.create_table('knowledge_domains',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('aliases', sa.JSON(), nullable=False),
    sa.Column('parent_id', sa.String(length=32), nullable=True),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('template_key', sa.String(length=64), nullable=True),
    sa.Column('external_id', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['parent_id'], ['knowledge_domains.id'], name=op.f('fk_knowledge_domains_parent_id_knowledge_domains')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_knowledge_domains_tenant_id_tenants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_knowledge_domains')),
    sa.UniqueConstraint('tenant_id', 'key', name=op.f('uq_knowledge_domains_tenant_id_key'))
    )
    with op.batch_alter_table('knowledge_domains', schema=None) as batch_op:
        batch_op.create_index('ix_knowledge_domains_tenant_parent', ['tenant_id', 'parent_id'], unique=False)

    op.create_table('metadata_fields',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('label', sa.String(length=120), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('field_type', sa.String(length=16), nullable=False),
    sa.Column('options', sa.JSON(), nullable=True),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_metadata_fields_tenant_id_tenants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_metadata_fields')),
    sa.UniqueConstraint('tenant_id', 'key', name=op.f('uq_metadata_fields_tenant_id_key'))
    )
    with op.batch_alter_table('metadata_fields', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_metadata_fields_tenant_id'), ['tenant_id'], unique=False)

    op.create_table('document_domains',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('document_id', sa.String(length=32), nullable=False),
    sa.Column('domain_id', sa.String(length=32), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('source', sa.String(length=32), nullable=False),
    sa.Column('confidence', sa.Float(), nullable=True),
    sa.Column('assigned_by', sa.String(length=128), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], name=op.f('fk_document_domains_document_id_documents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['domain_id'], ['knowledge_domains.id'], name=op.f('fk_document_domains_domain_id_knowledge_domains')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_document_domains_tenant_id_tenants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_document_domains')),
    sa.UniqueConstraint('document_id', 'domain_id', name=op.f('uq_document_domains_document_id_domain_id'))
    )
    with op.batch_alter_table('document_domains', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_document_domains_document_id'), ['document_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_document_domains_domain_id'), ['domain_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_document_domains_tenant_id'), ['tenant_id'], unique=False)

    op.create_table('document_field_values',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('document_id', sa.String(length=32), nullable=False),
    sa.Column('field_id', sa.String(length=32), nullable=False),
    sa.Column('value', sa.JSON(), nullable=False),
    sa.Column('updated_by', sa.String(length=128), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], name=op.f('fk_document_field_values_document_id_documents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['field_id'], ['metadata_fields.id'], name=op.f('fk_document_field_values_field_id_metadata_fields')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_document_field_values_tenant_id_tenants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_document_field_values')),
    sa.UniqueConstraint('document_id', 'field_id', name=op.f('uq_document_field_values_document_id_field_id'))
    )
    with op.batch_alter_table('document_field_values', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_document_field_values_document_id'), ['document_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_document_field_values_field_id'), ['field_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_document_field_values_tenant_id'), ['tenant_id'], unique=False)

    op.create_table('parent_chunks',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('tenant_id', sa.String(length=32), nullable=False),
    sa.Column('document_id', sa.String(length=32), nullable=False),
    sa.Column('document_version_id', sa.String(length=32), nullable=False),
    sa.Column('parent_index', sa.Integer(), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('text_hash', sa.String(length=64), nullable=False),
    sa.Column('char_count', sa.Integer(), nullable=False),
    sa.Column('token_count', sa.Integer(), nullable=False),
    sa.Column('start_index', sa.Integer(), nullable=True),
    sa.Column('end_index', sa.Integer(), nullable=True),
    sa.Column('page_start', sa.Integer(), nullable=True),
    sa.Column('page_end', sa.Integer(), nullable=True),
    sa.Column('row_start', sa.Integer(), nullable=True),
    sa.Column('row_end', sa.Integer(), nullable=True),
    sa.Column('section_title', sa.String(length=512), nullable=True),
    sa.Column('child_count', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], name=op.f('fk_parent_chunks_document_id_documents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['document_version_id'], ['document_versions.id'], name=op.f('fk_parent_chunks_document_version_id_document_versions'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_parent_chunks_tenant_id_tenants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_parent_chunks')),
    sa.UniqueConstraint('document_version_id', 'parent_index', name=op.f('uq_parent_chunks_document_version_id_parent_index'))
    )
    with op.batch_alter_table('parent_chunks', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_parent_chunks_document_id'), ['document_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_parent_chunks_tenant_id'), ['tenant_id'], unique=False)

    with op.batch_alter_table('chunks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('chunk_level', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('parent_chunk_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('position_in_parent', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('end_index', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('page_end', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('token_count', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('section_title', sa.String(length=512), nullable=True))
        batch_op.create_index(batch_op.f('ix_chunks_parent_chunk_id'), ['parent_chunk_id'], unique=False)

    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.add_column(sa.Column('document_type_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('external_id', sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column('classification_status', sa.String(length=32), server_default='unclassified', nullable=False))
        batch_op.add_column(sa.Column('classification_revision', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('indexed_classification_revision', sa.Integer(), server_default='0', nullable=False))
        batch_op.create_index(batch_op.f('ix_documents_document_type_id'), ['document_type_id'], unique=False)

    with op.batch_alter_table('tenants', schema=None) as batch_op:
        batch_op.add_column(sa.Column('taxonomy_seeded_at', sa.DateTime(timezone=True), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('tenants', schema=None) as batch_op:
        batch_op.drop_column('taxonomy_seeded_at')

    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_documents_document_type_id'))
        batch_op.drop_column('indexed_classification_revision')
        batch_op.drop_column('classification_revision')
        batch_op.drop_column('classification_status')
        batch_op.drop_column('external_id')
        batch_op.drop_column('document_type_id')

    with op.batch_alter_table('chunks', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_chunks_parent_chunk_id'))
        batch_op.drop_column('section_title')
        batch_op.drop_column('token_count')
        batch_op.drop_column('page_end')
        batch_op.drop_column('end_index')
        batch_op.drop_column('position_in_parent')
        batch_op.drop_column('parent_chunk_id')
        batch_op.drop_column('chunk_level')

    with op.batch_alter_table('parent_chunks', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_parent_chunks_tenant_id'))
        batch_op.drop_index(batch_op.f('ix_parent_chunks_document_id'))

    op.drop_table('parent_chunks')
    with op.batch_alter_table('document_field_values', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_document_field_values_tenant_id'))
        batch_op.drop_index(batch_op.f('ix_document_field_values_field_id'))
        batch_op.drop_index(batch_op.f('ix_document_field_values_document_id'))

    op.drop_table('document_field_values')
    with op.batch_alter_table('document_domains', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_document_domains_tenant_id'))
        batch_op.drop_index(batch_op.f('ix_document_domains_domain_id'))
        batch_op.drop_index(batch_op.f('ix_document_domains_document_id'))

    op.drop_table('document_domains')
    with op.batch_alter_table('metadata_fields', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_metadata_fields_tenant_id'))

    op.drop_table('metadata_fields')
    with op.batch_alter_table('knowledge_domains', schema=None) as batch_op:
        batch_op.drop_index('ix_knowledge_domains_tenant_parent')

    op.drop_table('knowledge_domains')
    with op.batch_alter_table('document_types', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_document_types_tenant_id'))

    op.drop_table('document_types')
