"""Alembic migrations: apply cleanly, match the models, and are reversible."""
from __future__ import annotations

import io
from contextlib import redirect_stdout

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect

from smartdocs_ai.db import Base, make_engine
from smartdocs_ai.db import migrate

EXPECTED_TABLES = {
    "tenants", "documents", "document_versions", "chunks", "index_records",
    "ingestion_jobs", "ingestion_job_items", "ingestion_stages", "audit_events",
    "parent_chunks", "knowledge_domains", "document_types", "metadata_fields", "document_domains",
    "document_field_values", "users", "memberships", "user_scopes", "document_permissions", "auth_sessions",
    "query_logs",
}


def test_0002_is_additive_and_keeps_existing_rows(tmp_path):
    """Upgrading a Phase 1 database keeps every row; documents become unclassified, chunks stay flat,
    and the starter taxonomy is seeded once by the application, not the migration."""
    from sqlalchemy import text

    from smartdocs_ai.db import ensure_tenant, make_session_factory
    from smartdocs_ai.taxonomy import TaxonomyService

    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    migrate.upgrade(url, "0001")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tenants (id, slug, name, created_at, updated_at) "
                          "VALUES ('default', 'default', 'default', '2026-01-01', '2026-01-01')"))
        conn.execute(text(
            "INSERT INTO documents (id, tenant_id, filename, active_key, file_type, status, current_version_id, "
            "latest_version_number, created_at, updated_at) VALUES ('d1', 'default', 'a.txt', 'a.txt', 'txt', "
            "'indexed', 'v1', 1, '2026-01-01', '2026-01-01')"))
        conn.execute(text(
            "INSERT INTO document_versions (id, document_id, tenant_id, version_number, content_hash, size_bytes, "
            "original_filename, storage_path, file_type, status, created_at, updated_at) VALUES ('v1', 'd1', "
            "'default', 1, 'h', 3, 'a.txt', 'x', 'txt', 'indexed', '2026-01-01', '2026-01-01')"))
        conn.execute(text(
            "INSERT INTO chunks (id, tenant_id, document_id, document_version_id, chunk_index, text, text_hash, "
            "char_count, created_at) VALUES ('c1', 'default', 'd1', 'v1', 0, 'abc', 'h', 3, '2026-01-01')"))
    engine.dispose()

    migrate.upgrade(url)
    engine = make_engine(url)
    with engine.connect() as conn:
        doc = conn.execute(text("SELECT filename, classification_status, classification_revision, "
                                "indexed_classification_revision, document_type_id FROM documents")).one()
        chunk = conn.execute(text("SELECT text, chunk_level, parent_chunk_id FROM chunks")).one()
        assert conn.execute(text("SELECT count(*) FROM knowledge_domains")).scalar() == 0
    assert tuple(doc) == ("a.txt", "unclassified", 0, 0, None)
    assert tuple(chunk) == ("abc", None, None)
    with make_session_factory(engine)() as session:
        ensure_tenant(session, "default")
        assert len(TaxonomyService(session, "default").domains()) > 0
    engine.dispose()


def test_upgrade_creates_schema_at_head(tmp_path):
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    migrate.upgrade(url)
    engine = make_engine(url)
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    assert migrate.current_revision(engine) == migrate.head_revision(url)
    engine.dispose()


def test_models_and_migrations_are_in_sync(tmp_path):
    """Fails if someone changes a model without adding a migration."""
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    migrate.upgrade(url)
    engine = make_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == []


def test_downgrade_and_reupgrade(tmp_path):
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    migrate.upgrade(url)
    migrate.downgrade(url, "base")
    engine = make_engine(url)
    assert set(inspect(engine).get_table_names()) - {"alembic_version"} == set()
    engine.dispose()
    migrate.upgrade(url)
    engine = make_engine(url)
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    engine.dispose()


def test_upgrade_is_idempotent(tmp_path):
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    migrate.upgrade(url)
    migrate.upgrade(url)  # no-op, must not fail


def test_postgresql_ddl_renders(tmp_path):
    """PostgreSQL compatibility smoke test: render the migration as PostgreSQL DDL offline."""
    cfg = migrate.alembic_config("postgresql://user:pass@localhost/smartdocs")
    buf = io.StringIO()
    cfg.output_buffer = buf
    with redirect_stdout(buf):
        command.upgrade(cfg, "head", sql=True)
    sql = buf.getvalue()
    for table in EXPECTED_TABLES:
        assert f"CREATE TABLE {table}" in sql
    assert "ON DELETE CASCADE" in sql
    assert "TIMESTAMP WITH TIME ZONE" in sql
