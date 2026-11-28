"""Relational system of record.

The database is canonical: every document, version, chunk (including its text)
and every vector written to Chroma has a row here. Chroma is a derived
retrieval index that can be rebuilt from these tables.

Portability notes (SQLite now, PostgreSQL later):
- IDs are 32-char hex strings, generated in Python (no DB-specific UUID type).
- Status columns are plain strings validated by the application enums below,
  so adding a status never requires an enum-type migration on PostgreSQL.
- ``documents.current_version_id`` is deliberately *not* a foreign key: a
  documents <-> document_versions FK cycle cannot be created on SQLite without
  table rebuilds. The service layer maintains it and tests verify it.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, UTCDateTime, new_id, utcnow

ID = String(32)
TS = UTCDateTime()


class DocumentStatus(StrEnum):
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"
    DELETING = "deleting"
    DELETED = "deleted"


class VersionStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    DELETED = "deleted"


class IndexStatus(StrEnum):
    PENDING = "pending"
    INDEXED = "indexed"  # written to Chroma AND verified by reading it back
    FAILED = "failed"
    REMOVED = "removed"  # vector deliberately removed (superseded version)


class JobType(StrEnum):
    UPLOAD = "upload"
    REINDEX = "reindex"
    RETRY = "retry"
    IMPORT = "import"


class JobStatus(StrEnum):
    RECEIVING = "receiving"  # the request is still storing files: not claimable yet
    QUEUED = "queued"  # waiting for a worker (new, or scheduled for an automatic retry)
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIALLY_FAILED = "partially_failed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class ItemStatus(StrEnum):
    QUEUED = "queued"  # stored, waiting to be processed by a worker
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    DUPLICATE = "duplicate"
    FAILED = "failed"


class ItemOutcome(StrEnum):
    CREATED = "created"
    NEW_VERSION = "new_version"
    DUPLICATE = "duplicate"
    REINDEX = "reindex"
    RETRY = "retry"


class StageName(StrEnum):
    STORE = "store"
    PARSE = "parse"
    CHUNK = "chunk"
    PERSIST_CHUNKS = "persist_chunks"
    EMBED = "embed"
    INDEX = "index"
    VERIFY = "verify"


class StageStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class ClassificationStatus(StrEnum):
    UNCLASSIFIED = "unclassified"  # no knowledge domain assigned
    NEEDS_CLASSIFICATION = "needs_classification"  # explicitly flagged for (re)classification
    CLASSIFIED = "classified"  # at least one knowledge domain assigned


class ClassificationRole(StrEnum):
    PRIMARY = "primary"  # at most one per document; optional
    SECONDARY = "secondary"


class ClassificationSource(StrEnum):
    """Provenance of a domain assignment."""

    MANUAL = "manual"  # a person in the UI
    API = "api"  # an integration calling the API
    IMPORT = "import"  # bulk import from another system
    RULE = "rule"  # a deterministic (non-LLM) rule
    UPLOAD = "upload"  # chosen by the uploader when the document was created (primary scope)


class ChunkLevel(StrEnum):
    PARENT = "parent"  # section-sized; stored in parent_chunks, not embedded
    CHILD = "child"  # passage-sized; embedded and indexed
    # NULL chunk_level on a ``chunks`` row = flat chunk (Phase 0.1 strategy / CHUNKING_MODE=flat)


class MetadataFieldType(StrEnum):
    STRING = "string"
    TEXT = "text"
    NUMBER = "number"
    BOOLEAN = "boolean"
    DATE = "date"  # ISO 8601 calendar date, YYYY-MM-DD
    ENUM = "enum"
    URL = "url"


class Role(StrEnum):
    """Tenant roles. Capabilities per role live in smartdocs_ai.access (code, not data)."""

    TENANT_ADMIN = "tenant_admin"
    KNOWLEDGE_MANAGER = "knowledge_manager"
    MEMBER = "member"


class MembershipStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    PENDING = "pending"  # requested access through sign-up; no access until an admin approves it


class AccessEffect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow, nullable=False)


class Tenant(TimestampMixin, Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Set once the starter taxonomy has been seeded, so deleting seeded entries never re-creates them.
    taxonomy_seeded_at: Mapped[datetime | None] = mapped_column(TS)


class Document(TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        # active_key == filename while the document is live and NULL once deleted.
        # NULLs are distinct in both SQLite and PostgreSQL, so this enforces
        # "one live document per filename per tenant" while keeping tombstones.
        UniqueConstraint("tenant_id", "active_key"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    active_key: Mapped[str | None] = mapped_column(String(255))
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=DocumentStatus.PROCESSING)
    current_version_id: Mapped[str | None] = mapped_column(ID, index=True)
    latest_version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)
    # The user who uploaded the document (NULL for documents created before accounts existed or by
    # the CLI). Not a foreign key so the column could be added without a table rebuild on SQLite.
    owner_user_id: Mapped[str | None] = mapped_column(ID, index=True)
    # Set for a temporary upload: the auth session it belongs to. Such a document (with its stored
    # file, extracted text, chunks, graph evidence and vectors) is purged when that session ends
    # (logout, expiry, revocation). Not a foreign key, so the column is added without a table rebuild.
    temporary_session_id: Mapped[str | None] = mapped_column(ID, index=True)

    @property
    def temporary(self) -> bool:
        return self.temporary_session_id is not None

    # Classification (document-level: it applies to every version). document_type_id is not a
    # foreign key so the column could be added without rebuilding this table on SQLite; the
    # taxonomy service validates it and refuses to delete a referenced document type.
    document_type_id: Mapped[str | None] = mapped_column(ID, index=True)
    external_id: Mapped[str | None] = mapped_column(String(255))
    classification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ClassificationStatus.UNCLASSIFIED,
        server_default=ClassificationStatus.UNCLASSIFIED.value,
    )
    # Bumped whenever a classification reference stored in vector metadata changes. The index is
    # in sync when indexed_classification_revision == classification_revision.
    classification_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    indexed_classification_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    versions: Mapped[list[DocumentVersion]] = relationship(
        back_populates="document", order_by="DocumentVersion.version_number", passive_deletes=True
    )


class DocumentVersion(TimestampMixin, Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_number"),
        Index("ix_document_versions_tenant_hash", "tenant_id", "content_hash"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256 of raw bytes
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(1024), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)  # relative to DATA_DIR
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=VersionStatus.PENDING)
    chunking_strategy: Mapped[str | None] = mapped_column(String(128))
    page_count: Mapped[int | None] = mapped_column(Integer)
    char_count: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    indexed_at: Mapped[datetime | None] = mapped_column(TS)
    # Human-readable title (PDF metadata, first heading, or the filename); used as embedding context.
    title: Mapped[str | None] = mapped_column(String(512))

    document: Mapped[Document] = relationship(back_populates="versions")


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (UniqueConstraint("document_version_id", "chunk_index"),)

    # Deterministic: uuid5(version_id, chunking_strategy, chunk_index, text_hash).
    id: Mapped[str] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    start_index: Mapped[int | None] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)  # 1-based, PDFs only
    row: Mapped[int | None] = mapped_column(Integer)  # 1-based data row, CSVs only
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)

    # Parent-child chunking (all NULL on flat chunks). parent_chunk_id is not a foreign key so the
    # column could be added without rebuilding this table; a child and its parent always share a
    # version and are written and deleted together by the ingestion service.
    chunk_level: Mapped[str | None] = mapped_column(String(16))
    parent_chunk_id: Mapped[str | None] = mapped_column(ID, index=True)
    position_in_parent: Mapped[int | None] = mapped_column(Integer)
    end_index: Mapped[int | None] = mapped_column(Integer)  # exclusive offset in the version's text
    page_end: Mapped[int | None] = mapped_column(Integer)
    token_count: Mapped[int | None] = mapped_column(Integer)
    section_title: Mapped[str | None] = mapped_column(String(512))
    section_path: Mapped[list[str] | None] = mapped_column(JSON)  # heading hierarchy, outermost first


class ParentChunk(Base):
    """A section-sized span of a document version. Canonical text lives here; it is not embedded.

    Child chunks (``chunks`` rows with ``chunk_level='child'``) point at their parent and are the
    units that get embedded, indexed and retrieved.
    """

    __tablename__ = "parent_chunks"
    __table_args__ = (UniqueConstraint("document_version_id", "parent_index"),)

    # Deterministic: uuid5(version_id, chunking_strategy, "parent", parent_index, text_hash).
    id: Mapped[str] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False
    )
    parent_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    start_index: Mapped[int | None] = mapped_column(Integer)  # offset in the version's extracted text
    end_index: Mapped[int | None] = mapped_column(Integer)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    row_start: Mapped[int | None] = mapped_column(Integer)
    row_end: Mapped[int | None] = mapped_column(Integer)
    section_title: Mapped[str | None] = mapped_column(String(512))
    section_path: Mapped[list[str] | None] = mapped_column(JSON)  # heading hierarchy, outermost first
    section_level: Mapped[int | None] = mapped_column(Integer)  # depth of the section heading (1 = top)
    child_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class DocumentExtraction(Base):
    """Parser output of one document version: per-page text and detected structure.

    Canonical input of chunking. Stored so that a retry (or a reclaimed job) resumes after the
    parse stage, and so the structure (headings, tables) is inspectable. One row per
    (version, parser); a different parser produces its own row.
    """

    __tablename__ = "document_extractions"
    __table_args__ = (UniqueConstraint("document_version_id", "parser"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False
    )
    parser: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. "pypdf:7.1.1"
    page_count: Mapped[int | None] = mapped_column(Integer)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pages: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)  # [{"text", "metadata"}]
    structure: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # {"headings": [...], "tables": [...]}
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class IndexRecord(TimestampMixin, Base):
    """One row per (chunk, collection): the state of that chunk's vector."""

    __tablename__ = "index_records"
    __table_args__ = (
        UniqueConstraint("chunk_id", "collection_name"),
        Index("ix_index_records_collection_status", "collection_name", "status"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    collection_name: Mapped[str] = mapped_column(String(128), nullable=False)
    index_version: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(255), nullable=False)
    embedding_dim: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=IndexStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    indexed_at: Mapped[datetime | None] = mapped_column(TS)
    verified_at: Mapped[datetime | None] = mapped_column(TS)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (Index("ix_ingestion_jobs_status_next", "status", "next_attempt_at"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=JobStatus.RUNNING)
    parent_job_id: Mapped[str | None] = mapped_column(ForeignKey("ingestion_jobs.id"))
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(TS)
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    # Who started the job (users.id); NULL for jobs from the CLI or before authentication existed.
    created_by_user_id: Mapped[str | None] = mapped_column(ID, index=True)

    # Worker queue. A worker claims a queued job (or one whose lease expired) with a conditional
    # UPDATE, so exactly one worker wins; it renews the lease while working.
    claimed_by: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TS)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default="3")
    next_attempt_at: Mapped[datetime | None] = mapped_column(TS)  # automatic retry not before this

    # Metrics snapshot, computed from persisted rows when the job finishes.
    documents_received: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    documents_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    documents_duplicate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    documents_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text_chars_extracted: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    chunks_generated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_accepted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_rejected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_persisted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_successes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vectors_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vectors_verified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_model: Mapped[str | None] = mapped_column(String(255))
    embedding_dimensions: Mapped[int | None] = mapped_column(Integer)
    index_version: Mapped[str | None] = mapped_column(String(32))
    collection_name: Mapped[str | None] = mapped_column(String(128))

    items: Mapped[list[IngestionJobItem]] = relationship(
        back_populates="job", order_by="IngestionJobItem.position", passive_deletes=True
    )
    stages: Mapped[list[IngestionStage]] = relationship(
        back_populates="job", order_by="IngestionStage.started_at", passive_deletes=True
    )


class IngestionJobItem(Base):
    """One file (or one document version) processed by a job."""

    __tablename__ = "ingestion_job_items"

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(ForeignKey("ingestion_jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(String(1024), nullable=False)
    document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    document_version_id: Mapped[str | None] = mapped_column(ForeignKey("document_versions.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ItemStatus.RUNNING)
    outcome: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    current_stage: Mapped[str | None] = mapped_column(String(32))  # live progress while processing

    job: Mapped[IngestionJob] = relationship(back_populates="items")


class IngestionStage(Base):
    """A timed pipeline stage for one job item, with its input/output counts."""

    __tablename__ = "ingestion_stages"

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(ForeignKey("ingestion_jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    job_item_id: Mapped[str | None] = mapped_column(ForeignKey("ingestion_job_items.id", ondelete="CASCADE"), index=True)
    document_version_id: Mapped[str | None] = mapped_column(ForeignKey("document_versions.id", ondelete="SET NULL"))
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    input_count: Mapped[int | None] = mapped_column(Integer)
    output_count: Mapped[int | None] = mapped_column(Integer)
    failed_count: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    job: Mapped[IngestionJob] = relationship(back_populates="stages")


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_entity", "entity_type", "entity_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False, default="local")
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False, index=True)


# =========================================================================== taxonomy


class KnowledgeDomain(TimestampMixin, Base):
    """A tenant-configurable knowledge domain; ``parent_id`` makes it a subdomain.

    Domains say which area of knowledge a document belongs to. They are deliberately separate
    from document types, entities and query intents.
    """

    __tablename__ = "knowledge_domains"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key"),
        Index("ix_knowledge_domains_tenant_parent", "tenant_id", "parent_id"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)  # stable identifier, unique per tenant
    name: Mapped[str] = mapped_column(String(120), nullable=False)  # unique among siblings
    description: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # No ON DELETE: a domain with subdomains cannot be deleted (the service refuses).
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("knowledge_domains.id"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    template_key: Mapped[str | None] = mapped_column(String(64))  # starter template it came from
    external_id: Mapped[str | None] = mapped_column(String(255))


class DocumentType(TimestampMixin, Base):
    """What kind of document it is (policy, runbook, ...). Independent of knowledge domains."""

    __tablename__ = "document_types"
    __table_args__ = (UniqueConstraint("tenant_id", "key"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    template_key: Mapped[str | None] = mapped_column(String(64))
    external_id: Mapped[str | None] = mapped_column(String(255))


class MetadataField(TimestampMixin, Base):
    """A tenant-defined custom document metadata field."""

    __tablename__ = "metadata_fields"
    __table_args__ = (UniqueConstraint("tenant_id", "key"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    field_type: Mapped[str] = mapped_column(String(16), nullable=False)
    options: Mapped[list[str] | None] = mapped_column(JSON)  # allowed values of an enum field
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class DocumentDomain(TimestampMixin, Base):
    """One knowledge-domain assignment of a document, with its provenance."""

    __tablename__ = "document_domains"
    __table_args__ = (UniqueConstraint("document_id", "domain_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    # No ON DELETE: a referenced domain cannot be deleted (the service reports it as in use).
    domain_id: Mapped[str] = mapped_column(ForeignKey("knowledge_domains.id"), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default=ClassificationRole.SECONDARY)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default=ClassificationSource.MANUAL)
    confidence: Mapped[float | None] = mapped_column(Float)
    assigned_by: Mapped[str] = mapped_column(String(128), nullable=False)


class DocumentFieldValue(TimestampMixin, Base):
    """The value of one custom metadata field on one document."""

    __tablename__ = "document_field_values"
    __table_args__ = (UniqueConstraint("document_id", "field_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    field_id: Mapped[str] = mapped_column(ForeignKey("metadata_fields.id"), index=True, nullable=False)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False)


# =========================================================================== identity and access


class User(TimestampMixin, Base):
    """A person. Belongs to tenants through memberships; never tenant-scoped itself."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)  # stored lower-case
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(TS)
    password_changed_at: Mapped[datetime | None] = mapped_column(TS)


class Membership(TimestampMixin, Base):
    """A user's role in one tenant. ``all_domains`` grants tenant-wide document access; otherwise
    access is limited to the membership's scopes and document permissions."""

    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default=Role.MEMBER)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=MembershipStatus.ACTIVE)
    all_domains: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(String(320))


class UserScope(Base):
    """A knowledge-domain grant for one membership (optionally including its subdomains)."""

    __tablename__ = "user_scopes"
    __table_args__ = (UniqueConstraint("membership_id", "domain_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    membership_id: Mapped[str] = mapped_column(ForeignKey("memberships.id", ondelete="CASCADE"), index=True, nullable=False)
    domain_id: Mapped[str] = mapped_column(ForeignKey("knowledge_domains.id", ondelete="CASCADE"), index=True, nullable=False)
    include_subdomains: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class DocumentPermission(TimestampMixin, Base):
    """A per-document override for one membership: ``allow`` or ``deny`` (deny wins)."""

    __tablename__ = "document_permissions"
    __table_args__ = (UniqueConstraint("document_id", "membership_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True, nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    membership_id: Mapped[str] = mapped_column(ForeignKey("memberships.id", ondelete="CASCADE"), index=True, nullable=False)
    effect: Mapped[str] = mapped_column(String(8), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[str | None] = mapped_column(String(320))


class AuthSession(Base):
    """A login session. Only the SHA-256 of the token is stored; the token lives in an HttpOnly cookie."""

    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(ForeignKey("tenants.id"))  # active tenant
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    user_agent: Mapped[str | None] = mapped_column(String(255))


class QueryLog(Base):
    """One question asked through /ask: what was asked, what was retrieved, timings and outcome."""

    __tablename__ = "query_logs"
    __table_args__ = (Index("ix_query_logs_tenant_user_created", "tenant_id", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    k: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # ok | error
    error_code: Mapped[str | None] = mapped_column(String(64))
    answer: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list[int] | None] = mapped_column(JSON)
    sources: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    knowledge_areas: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    trace: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    # The chat conversation this question belongs to (None: a one-off question). Not a foreign key,
    # so the column is added without rebuilding the table; deleting a conversation deletes its turns.
    conversation_id: Mapped[str | None] = mapped_column(ID, index=True)


class Conversation(TimestampMixin, Base):
    """A chat thread: one user's questions and answers in order (the turns are query_logs rows)."""

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_owner_updated", "tenant_id", "user_id", "updated_at"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)


class EvaluationStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class EvaluationRun(Base):
    """One execution of a retrieval evaluation dataset (see smartdocs_ai.evaluation).

    Records exactly what was measured: which dataset (name, version and the sha256 of its file,
    so later label edits are detectable), against which embedding model, vector index and
    retrieval configuration, and whether the dataset's labels were verified when it ran."""

    __tablename__ = "evaluation_runs"
    __table_args__ = (Index("ix_evaluation_runs_tenant_started", "tenant_id", "started_at"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    triggered_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=EvaluationStatus.RUNNING)
    error: Mapped[str | None] = mapped_column(Text)
    dataset_name: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_version: Mapped[str] = mapped_column(String(32), nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_purpose: Mapped[str] = mapped_column(String(32), nullable=False)  # smoke_test | benchmark
    labels_verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)  # corpus | live
    corpus_tenant_id: Mapped[str | None] = mapped_column(String(32))  # the tenant retrieval ran in (corpus mode)
    embedding_model: Mapped[str] = mapped_column(String(255), nullable=False)
    index_version: Mapped[str] = mapped_column(String(32), nullable=False)
    collection_name: Mapped[str] = mapped_column(String(128), nullable=False)
    retrieval_config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    query_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scored_query_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invalid_query_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # aggregate, by category, unanswerable summary
    started_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    results: Mapped[list[EvaluationQueryResult]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="EvaluationQueryResult.position",
    )

    @property
    def preliminary(self) -> bool:
        """A smoke-test dataset or unverified labels: the numbers are not a retrieval baseline."""
        return self.dataset_purpose != "benchmark" or not self.labels_verified

    @property
    def overall(self) -> dict[str, Any] | None:
        return (self.metrics or {}).get("overall")


class EvaluationQueryResult(Base):
    """One query of an evaluation run: what was expected, what was retrieved (with a text snapshot,
    so old runs stay readable after documents change) and its metrics."""

    __tablename__ = "evaluation_query_results"
    __table_args__ = (UniqueConstraint("run_id", "query_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    query_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # scored | unanswerable | invalid_labels | error
    error: Mapped[str | None] = mapped_column(Text)
    expected: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    retrieved: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    first_relevant_rank: Mapped[int | None] = mapped_column(Integer)
    top_distance: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int | None] = mapped_column(Integer)

    run: Mapped[EvaluationRun] = relationship(back_populates="results")


# --------------------------------------------------------------------------- knowledge graph (GraphRAG)
#
# Entities and relations are per tenant. Every mention and every relation carries evidence: the
# chunk (and so document, version and page) and the sentence it was extracted from. Graph reads
# only use evidence whose chunk is currently servable to the caller, so deleted, superseded or
# unreadable documents never contribute; evidence rows are removed with their chunk (cascade).


class GraphEntity(TimestampMixin, Base):
    __tablename__ = "graph_entities"
    __table_args__ = (UniqueConstraint("tenant_id", "key"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    key: Mapped[str] = mapped_column(String(255), nullable=False)  # normalized name: the resolution key
    name: Mapped[str] = mapped_column(String(255), nullable=False)  # display name (as first written)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)  # normalized alternative names


class GraphMention(Base):
    __tablename__ = "graph_mentions"
    __table_args__ = (Index("ix_graph_mentions_entity", "entity_id"), Index("ix_graph_mentions_chunk", "chunk_id"))

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    entity_id: Mapped[str] = mapped_column(ForeignKey("graph_entities.id", ondelete="CASCADE"), nullable=False)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    document_version_id: Mapped[str] = mapped_column(ID, nullable=False)
    surface: Mapped[str] = mapped_column(String(255), nullable=False)


class GraphRelation(Base):
    __tablename__ = "graph_relations"
    __table_args__ = (UniqueConstraint("tenant_id", "source_id", "target_id", "relation"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    source_id: Mapped[str] = mapped_column(ForeignKey("graph_entities.id", ondelete="CASCADE"), nullable=False)
    target_id: Mapped[str] = mapped_column(ForeignKey("graph_entities.id", ondelete="CASCADE"), nullable=False)
    relation: Mapped[str] = mapped_column(String(32), nullable=False)


class GraphRelationEvidence(Base):
    __tablename__ = "graph_relation_evidence"
    __table_args__ = (Index("ix_graph_relation_evidence_relation", "relation_id"),
                      Index("ix_graph_relation_evidence_chunk", "chunk_id"))

    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    relation_id: Mapped[str] = mapped_column(ForeignKey("graph_relations.id", ondelete="CASCADE"), nullable=False)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    document_version_id: Mapped[str] = mapped_column(ID, nullable=False)
    page: Mapped[int | None] = mapped_column(Integer)
    sentence: Mapped[str] = mapped_column(Text, nullable=False)  # the exact sentence that states the relation


class WorkerHeartbeat(Base):
    """Liveness of ingestion worker processes (shared infrastructure, not tenant data). Written by
    the worker loop at most every WORKER_HEARTBEAT_SECONDS; read by the service topology."""
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    stopped_at: Mapped[datetime | None] = mapped_column(TS)
    jobs_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(TS)
