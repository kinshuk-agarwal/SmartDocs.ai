"""Persistent, recoverable, observable document ingestion.

Pipeline per document version, each step recorded as an ``IngestionStage`` row
and committed before the next starts (so a crash leaves an accurate trail):

    store -> parse -> chunk -> persist_chunks -> embed -> index -> verify

A version only becomes the document's served (current) version once *every*
accepted chunk has a verified vector. If a new version fails, the previously
indexed version keeps serving. Job metrics are computed from persisted rows
when the job finishes - never from attempted operations.
"""
from __future__ import annotations

import logging
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import Settings
from .db.base import utcnow
from .db.models import (
    AccessEffect,
    AuditEvent,
    Chunk,
    Document,
    DocumentPermission,
    DocumentStatus,
    DocumentVersion,
    IndexRecord,
    IndexStatus,
    IngestionJob,
    IngestionJobItem,
    IngestionStage,
    ItemOutcome,
    ItemStatus,
    JobStatus,
    JobType,
    ParentChunk,
    StageName,
    StageStatus,
    VersionStatus,
)
from .chunking import ChunkingResult, build_chunks, chunking_strategy, document_title
from .classification import ClassificationService, vector_taxonomy_refs
from .embedding import EmbeddingService
from .errors import AppError, ConflictError, NotFoundError, StorageError, UploadError, VectorIndexError
from .rag_pipeline import parse_file
from .uploads import content_hash, store_file
from .vector_store import VectorIndex

logger = logging.getLogger(__name__)

INDEX_WRITE_BATCH = 256

# Client-safe (message, code) recorded when a stage fails with an unexpected
# exception. Raw exception text can contain absolute paths, usernames or
# provider payloads, so it is logged server-side and never persisted to rows
# that the API returns (versions, job items, stages).
STAGE_FAILURES: dict[StageName, tuple[str, str]] = {
    StageName.STORE: ("Document storage operation failed", "storage_error"),
    StageName.PARSE: ("Internal error while parsing the document", "internal_error"),
    StageName.CHUNK: ("Internal error during chunking", "internal_error"),
    StageName.PERSIST_CHUNKS: ("Database error while saving chunks", "database_error"),
    StageName.EMBED: ("Internal error during embedding", "embedding_failed"),
    StageName.INDEX: ("Vector index write failed", "index_write_failed"),
    StageName.VERIFY: ("Vector index verification failed", "vector_index_error"),
}
UNEXPECTED_FAILURE = ("Internal error while processing the document", "internal_error")


@dataclass
class IncomingFile:
    original_name: str
    safe_name: str
    content: bytes


@dataclass
class StageHandle:
    """Mutable counters a stage fills in; persisted when the stage closes."""

    input_count: int | None = None
    output_count: int | None = None
    failed_count: int | None = None
    attempts: int = 1
    details: dict[str, Any] = field(default_factory=dict)
    partial: bool = False


class PipelineFailure(Exception):
    """A version could not be fully indexed; carries a machine-readable code."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


class IngestionService:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        index: VectorIndex | None,
        embedder: EmbeddingService | None,
        actor: str = "local",
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        membership_id: str | None = None,
        can_access: Callable[[Document], bool] | None = None,
        private_namespace: bool = False,
    ):
        """``tenant_id`` comes from the authenticated principal (the settings' default tenant is used
        only by the CLI). ``can_access`` decides whether the caller may see an existing document
        (None = unrestricted); ``membership_id`` of a scoped uploader receives an explicit allow on
        documents it creates, so uploaders keep access to what they upload.

        ``private_namespace`` (owner mode, non-admin uploader): filenames and duplicate detection are
        per uploader, so two people can upload a file with the same name or content without seeing
        or replacing each other's document. New documents record ``user_id`` as their owner."""
        self.session = session
        self.settings = settings
        self.index = index
        self.embedder = embedder
        self.actor = actor
        self.tenant_id = tenant_id or settings.tenant_id
        self.user_id = user_id
        self.membership_id = membership_id
        self.can_access = can_access
        self.private_namespace = private_namespace and user_id is not None
        # version id -> classification revision its vectors were written with (set at the index stage)
        self._indexed_revision: dict[str, int] = {}

    # ================================================================== public API

    def upload(self, files: list[IncomingFile], job_type: JobType = JobType.UPLOAD) -> IngestionJob:
        job = self._start_job(job_type)
        for position, incoming in enumerate(files):
            self._ingest_incoming(job, position, incoming)
        return self._finish_job(job)

    def reindex_document(self, document_id: str) -> IngestionJob:
        doc = self._get_live_document(document_id)
        version = self.session.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None
        if version is None:
            raise ConflictError(f"Document {document_id} has no version to re-index")
        self._audit("document.reindex_requested", "document", doc.id, {"version_id": version.id})
        job = self._start_job(JobType.REINDEX)
        item = self._new_item(job, 0, doc.filename, ItemOutcome.REINDEX, doc, version)
        self._process_version(job, item, doc, version)
        return self._finish_job(job)

    def retry_job(self, job_id: str) -> IngestionJob:
        parent = self.session.get(IngestionJob, job_id)
        if parent is None or parent.tenant_id != self.tenant_id:
            raise NotFoundError(f"Ingestion job {job_id} not found")
        if parent.status not in (JobStatus.FAILED, JobStatus.PARTIALLY_FAILED, JobStatus.INTERRUPTED):
            raise ConflictError(f"Job {job_id} is {parent.status}; only failed or interrupted jobs can be retried")

        retryable: list[tuple[IngestionJobItem, Document, DocumentVersion]] = []
        skipped: list[str] = []
        for item in parent.items:
            if item.status != ItemStatus.FAILED:
                continue
            version = self.session.get(DocumentVersion, item.document_version_id) if item.document_version_id else None
            doc = self.session.get(Document, item.document_id) if item.document_id else None
            if (
                version is None or doc is None or doc.status == DocumentStatus.DELETED
                or version.status in (VersionStatus.INDEXED, VersionStatus.SUPERSEDED, VersionStatus.DELETED)
                or not (self.settings.data_dir / version.storage_path).is_file()
            ):
                skipped.append(item.filename)
                continue
            retryable.append((item, doc, version))
        if not retryable:
            raise ConflictError(f"Job {job_id} has no retryable items", skipped=skipped)

        job = self._start_job(JobType.RETRY, parent=parent)
        if skipped:
            job.error = f"Not retryable (no stored version or already resolved): {', '.join(skipped)}"
        self._audit("ingestion.job_retried", "ingestion_job", parent.id, {"retry_job_id": job.id})
        for position, (old_item, doc, version) in enumerate(retryable):
            item = self._new_item(job, position, old_item.filename, ItemOutcome.RETRY, doc, version)
            self._process_version(job, item, doc, version)
        return self._finish_job(job)

    def recover_interrupted_jobs(self) -> list[str]:
        """Mark work left 'running' by a crashed/killed process as interrupted.

        Assumes a single API process (the current local deployment model).
        Interrupted jobs can then be retried with :meth:`retry_job`.
        """
        jobs = self.session.scalars(select(IngestionJob).where(IngestionJob.status == JobStatus.RUNNING)).all()
        for job in jobs:
            for item in job.items:
                if item.status == ItemStatus.RUNNING:
                    item.status = ItemStatus.FAILED
                    item.error = "Interrupted: the server stopped before this item finished"
                    item.finished_at = utcnow()
                    if item.document_version_id:
                        version = self.session.get(DocumentVersion, item.document_version_id)
                        if version and version.status in (VersionStatus.PENDING, VersionStatus.PROCESSING):
                            version.status = VersionStatus.FAILED
                            version.error = item.error
                            self._settle_document_after_failure(version.document, version)
            self._audit("ingestion.job_interrupted", "ingestion_job", job.id, None)
            self._finish_job(job, forced_status=JobStatus.INTERRUPTED)
        return [j.id for j in jobs]

    def delete_document(self, document_id: str) -> dict[str, Any]:
        doc = self.session.get(Document, document_id)
        if doc is None or doc.tenant_id != self.tenant_id or doc.status == DocumentStatus.DELETED:
            raise NotFoundError(f"Document {document_id} not found")

        chunk_ids = list(self.session.scalars(select(Chunk.id).where(Chunk.document_id == doc.id)))
        doc.status = DocumentStatus.DELETING
        self.session.commit()

        # 1. Remove vectors (by SQL-known IDs and by metadata, to also catch strays) and verify.
        #    vectors_removed counts what was actually present, not what we asked to delete.
        try:
            present_before = self.index.existing_ids(chunk_ids) | self.index.ids_where({"document_id": doc.id})
            self.index.delete_ids(chunk_ids)
            self.index.delete_where({"document_id": doc.id})
            remaining = self.index.ids_where({"document_id": doc.id})
        except Exception as exc:
            logger.exception("Vector delete failed for document %s", doc.id)
            raise VectorIndexError(
                f"Vector index operation failed while deleting document {doc.id}; the document was left in "
                f"'deleting' state, retry the delete", document_id=doc.id,
            ) from exc
        if remaining:
            raise VectorIndexError(
                f"{len(remaining)} vectors for document {doc.id} still present after delete; document left in "
                f"'deleting' state, retry the delete", document_id=doc.id,
            )

        # 2. Remove chunk rows (index_records cascade) and parent chunks; keep document/version rows as
        #    tombstones. Classification references are released (and recorded in the audit log) so the
        #    domains, document type and metadata fields they used can be changed or deleted.
        chunks_removed = self.session.execute(delete(Chunk).where(Chunk.document_id == doc.id)).rowcount
        self.session.execute(delete(ParentChunk).where(ParentChunk.document_id == doc.id))
        ClassificationService(self.session, self.tenant_id, actor=self.actor).clear_for_deleted(doc)
        for version in doc.versions:
            version.status = VersionStatus.DELETED
        doc.status = DocumentStatus.DELETED
        doc.active_key = None
        doc.deleted_at = utcnow()

        # 3. Remove stored files.
        doc_dir = (self.settings.data_dir / self.tenant_id / doc.id).resolve()
        files_removed = 0
        if doc_dir.is_dir() and self.settings.data_dir.resolve() in doc_dir.parents:
            try:
                files_removed = sum(1 for p in doc_dir.rglob("*") if p.is_file())
                shutil.rmtree(doc_dir)
            except OSError as exc:
                # Nothing above is committed yet: the document stays 'deleting' (vectors are already
                # gone and verified), so the delete can simply be retried.
                logger.exception("Removing stored files failed for document %s", doc.id)
                self.session.rollback()
                raise StorageError(
                    f"Document storage operation failed while deleting document {doc.id}; the document was "
                    f"left in 'deleting' state, retry the delete", document_id=doc.id,
                ) from exc

        summary = {
            "document_id": doc.id,
            "vectors_removed": len(present_before),
            "chunks_removed": chunks_removed,
            "files_removed": files_removed,
        }
        self._audit("document.deleted", "document", doc.id, summary)
        self.session.commit()
        return summary

    # ================================================================== upload path

    def _active_key(self, filename: str) -> str:
        """The live-document key: the filename, or ``<user id>/<filename>`` in a private namespace."""
        return f"{self.user_id}/{filename}" if self.private_namespace else filename

    def _ingest_incoming(self, job: IngestionJob, position: int, incoming: IncomingFile) -> None:
        digest = content_hash(incoming.content)
        dup_query = (
            select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .where(
                Document.tenant_id == self.tenant_id,
                Document.status == DocumentStatus.INDEXED,
                DocumentVersion.content_hash == digest,
                DocumentVersion.status == VersionStatus.INDEXED,
            )
        )
        if self.private_namespace:
            dup_query = dup_query.where(Document.owner_user_id == self.user_id)
        dup = self.session.execute(dup_query.limit(1)).first()
        if dup is not None:
            doc, version = dup
            if self.can_access is not None and not self.can_access(doc):
                # Identical content exists in a document this caller may not see: report the
                # duplicate without linking to it.
                doc, version = None, None
            item = self._new_item(job, position, incoming.safe_name, ItemOutcome.DUPLICATE, doc, version)
            item.status = ItemStatus.DUPLICATE
            item.finished_at = utcnow()
            self._audit("document.duplicate_detected", "document", dup[0].id,
                        {"filename": incoming.safe_name, "content_hash": digest, "job_id": job.id})
            self.session.commit()
            return

        doc = self.session.scalars(
            select(Document).where(Document.tenant_id == self.tenant_id,
                                   Document.active_key == self._active_key(incoming.safe_name))
        ).first()
        if doc is not None and self.can_access is not None and not self.can_access(doc):
            item = self._new_item(job, position, incoming.safe_name, ItemOutcome.NEW_VERSION, None, None)
            item.status, item.error_code = ItemStatus.FAILED, "not_permitted"
            item.error = "A document with this filename exists that you are not allowed to update"
            item.finished_at = utcnow()
            self.session.commit()
            return
        outcome = ItemOutcome.NEW_VERSION if doc else ItemOutcome.CREATED
        if doc is None:
            doc = Document(
                tenant_id=self.tenant_id, filename=incoming.safe_name, active_key=self._active_key(incoming.safe_name),
                file_type=Path(incoming.safe_name).suffix.lstrip(".").lower(), status=DocumentStatus.PROCESSING,
                owner_user_id=self.user_id,
            )
            self.session.add(doc)
            self.session.flush()
            if self.membership_id and self.can_access is not None:
                self.session.add(DocumentPermission(
                    tenant_id=self.tenant_id, document_id=doc.id, membership_id=self.membership_id,
                    effect=AccessEffect.ALLOW, note="uploader", created_by=self.actor,
                ))
        doc.latest_version_number += 1
        version = DocumentVersion(
            document_id=doc.id, tenant_id=self.tenant_id, version_number=doc.latest_version_number,
            content_hash=digest, size_bytes=len(incoming.content), original_filename=incoming.original_name,
            storage_path="", file_type=doc.file_type, status=VersionStatus.PENDING,
        )
        self.session.add(version)
        self.session.flush()
        if doc.current_version_id is None:
            doc.current_version_id = version.id
        item = self._new_item(job, position, incoming.safe_name, outcome, doc, version)
        self._audit(
            "document.created" if outcome == ItemOutcome.CREATED else "document.version_created",
            "document", doc.id, {"version_id": version.id, "version_number": version.version_number, "job_id": job.id},
        )
        self.session.commit()

        try:
            with self._stage(job, item, version, StageName.STORE) as st:
                st.input_count = len(incoming.content)
                target_dir = self.settings.data_dir / self.tenant_id / doc.id / f"v{version.version_number}"
                path = store_file(target_dir, incoming.safe_name, incoming.content)
                version.storage_path = path.relative_to(self.settings.data_dir.resolve()).as_posix()
                st.output_count = 1
        except Exception as exc:
            self._fail_item(item, doc, version, exc)
            return
        self._process_version(job, item, doc, version)

    # ================================================================== version pipeline

    def _process_version(self, job: IngestionJob, item: IngestionJobItem, doc: Document, version: DocumentVersion) -> None:
        version.status = VersionStatus.PROCESSING
        version.error = None
        self.session.commit()
        try:
            self._run_pipeline(job, item, version)
            self._promote(doc, version)
        except Exception as exc:
            self._fail_item(item, doc, version, exc)
            return
        item.status = ItemStatus.SUCCEEDED
        item.finished_at = utcnow()
        self.session.commit()

    def _run_pipeline(self, job: IngestionJob, item: IngestionJobItem, version: DocumentVersion) -> None:
        path = self.settings.data_dir / version.storage_path

        with self._stage(job, item, version, StageName.PARSE) as st:
            st.input_count = 1
            parsed = parse_file(path, version.original_filename)
            version.page_count = parsed.page_count
            version.char_count = parsed.char_count
            st.output_count = parsed.page_count or 0
            st.details = {"pages": parsed.page_count or 0, "chars": parsed.char_count, "segments": len(parsed.pages)}

        with self._stage(job, item, version, StageName.CHUNK) as st:
            version.title = document_title(parsed.pages, version.original_filename)
            chunked = build_chunks(
                parsed.pages, document_version_id=version.id, settings=self.settings, file_type=version.file_type,
                title=version.title,
            )
            st.input_count, st.output_count, st.failed_count = chunked.generated, len(chunked.accepted), chunked.rejected
            version.chunking_strategy = chunking_strategy(self.settings)
            version.chunk_count = len(chunked.accepted)  # embedded chunks (children, or flat chunks)
            st.details = {"mode": self.settings.chunking_mode, "parents": len(chunked.parents),
                          "children": len(chunked.accepted) if chunked.parents else 0}
            if not chunked.accepted:
                raise UploadError(f"No extractable text found in {version.original_filename}", code="no_text")

        specs = chunked.accepted
        with self._stage(job, item, version, StageName.PERSIST_CHUNKS) as st:
            st.input_count = len(specs)
            self._persist_chunks(version, chunked)
            st.output_count = self.session.scalar(
                select(func.count()).select_from(Chunk).where(Chunk.document_version_id == version.id)
            )
            st.details = {"parents": self.session.scalar(
                select(func.count()).select_from(ParentChunk).where(ParentChunk.document_version_id == version.id)
            )}

        records = self._reset_index_records(version, [s.id for s in specs])

        with self._stage(job, item, version, StageName.EMBED) as st:
            # Embedded text carries the document title and section (contextual embeddings); the stored
            # chunk text stays canonical.
            outcome = self.embedder.embed_texts([s.embed_text or s.text for s in specs])
            st.input_count, st.output_count, st.failed_count = len(specs), outcome.successes, outcome.failures
            st.attempts = outcome.attempts
            st.details = {"model": self.embedder.model_name, "provider": self.embedder.provider,
                          "dimensions": outcome.dimensions}
            for i, spec in enumerate(specs):
                rec = records[spec.id]
                rec.attempts += 1
                rec.embedding_dim = outcome.dimensions
                if outcome.vectors[i] is None:
                    rec.status, rec.error = IndexStatus.FAILED, "embedding failed: provider error"
            st.partial = 0 < outcome.failures < len(specs)
            if outcome.successes == 0:
                # Provider error text is logged by EmbeddingService; it is not stored or returned.
                raise PipelineFailure(
                    f"Embedding failed for all {len(specs)} chunks: the embedding provider returned an error",
                    code="embedding_failed",
                )

        embedded = [(s, outcome.vectors[i]) for i, s in enumerate(specs) if outcome.vectors[i] is not None]
        written: list[str] = []
        with self._stage(job, item, version, StageName.INDEX) as st:
            st.input_count = len(embedded)
            # Classification references as of now; _promote records this revision as indexed.
            refs = vector_taxonomy_refs(self.session, version.document)
            self._indexed_revision[version.id] = refs["classification_revision"]
            for start in range(0, len(embedded), INDEX_WRITE_BATCH):
                batch = embedded[start : start + INDEX_WRITE_BATCH]
                try:
                    self.index.upsert(
                        ids=[s.id for s, _ in batch], embeddings=[v for _, v in batch],
                        documents=[s.text for s, _ in batch],
                        metadatas=[self._vector_metadata(version, s, len(v), refs) for s, v in batch],
                    )
                    now = utcnow()
                    for s, _ in batch:
                        records[s.id].indexed_at = now
                        written.append(s.id)
                except Exception:
                    logger.warning("Vector write failed for %d chunks of version %s", len(batch), version.id,
                                   exc_info=True)
                    for s, _ in batch:
                        records[s.id].status, records[s.id].error = IndexStatus.FAILED, "vector write failed"
            st.output_count, st.failed_count = len(written), len(embedded) - len(written)
            st.partial = 0 < len(written) < len(embedded)
            if not written:
                raise PipelineFailure("Vector index write failed for all chunks", code="index_write_failed")

        with self._stage(job, item, version, StageName.VERIFY) as st:
            st.input_count = len(written)
            present = self.index.existing_ids(written)
            now = utcnow()
            for cid in written:
                rec = records[cid]
                if cid in present:
                    rec.status, rec.verified_at, rec.error = IndexStatus.INDEXED, now, None
                else:
                    rec.status, rec.error = IndexStatus.FAILED, "vector not found in index after write"
            st.output_count, st.failed_count = len(present), len(written) - len(present)
            st.partial = 0 < len(present) < len(written)

        failed = len(specs) - len(present)
        if failed:
            raise PipelineFailure(f"{failed} of {len(specs)} chunks could not be indexed", code="partial_index_failure")

    def _persist_chunks(self, version: DocumentVersion, chunked: ChunkingResult) -> None:
        """Make SQL hold exactly this chunking of the version (parents and embedded chunks).

        IDs are deterministic, so a reindex with unchanged parameters keeps every row and vector; a
        changed strategy (e.g. flat -> parent_child) replaces them, removing the old vectors first.
        """
        specs = chunked.accepted
        existing = {c.id: c for c in self.session.scalars(select(Chunk).where(Chunk.document_version_id == version.id))}
        wanted = {s.id for s in specs}
        stale = [cid for cid in existing if cid not in wanted]
        if stale:
            # Re-chunking produced different chunks: drop the old vectors and rows first.
            self.index.delete_ids(stale)
            self.session.execute(delete(Chunk).where(Chunk.id.in_(stale)))
            self.session.flush()
        existing_parents = set(self.session.scalars(
            select(ParentChunk.id).where(ParentChunk.document_version_id == version.id)
        ))
        wanted_parents = {p.id for p in chunked.parents}
        stale_parents = existing_parents - wanted_parents
        if stale_parents:
            self.session.execute(delete(ParentChunk).where(ParentChunk.id.in_(stale_parents)))
            self.session.flush()
        for p in chunked.parents:
            if p.id in existing_parents:
                continue
            self.session.add(ParentChunk(
                id=p.id, tenant_id=self.tenant_id, document_id=version.document_id, document_version_id=version.id,
                parent_index=p.parent_index, text=p.text, text_hash=p.text_hash, char_count=len(p.text),
                token_count=p.token_count, start_index=p.start_index, end_index=p.end_index,
                page_start=p.page_start, page_end=p.page_end, row_start=p.row_start, row_end=p.row_end,
                section_title=p.section_title, child_count=p.child_count,
            ))
        for s in specs:
            if s.id in existing:
                continue  # identical ID implies identical version, strategy, position and text
            self.session.add(Chunk(
                id=s.id, tenant_id=self.tenant_id, document_id=version.document_id,
                document_version_id=version.id, chunk_index=s.chunk_index, text=s.text, text_hash=s.text_hash,
                char_count=len(s.text), start_index=s.start_index, page=s.page, row=s.row,
                chunk_level=s.level, parent_chunk_id=s.parent_id, position_in_parent=s.position_in_parent,
                end_index=s.end_index, page_end=s.page_end, token_count=s.token_count,
                section_title=s.section_title,
            ))
        self.session.flush()

    def _reset_index_records(self, version: DocumentVersion, chunk_ids: list[str]) -> dict[str, IndexRecord]:
        existing = {
            r.chunk_id: r for r in self.session.scalars(
                select(IndexRecord).where(
                    IndexRecord.document_version_id == version.id,
                    IndexRecord.collection_name == self.index.collection_name,
                )
            )
        }
        records: dict[str, IndexRecord] = {}
        for cid in chunk_ids:
            rec = existing.get(cid) or IndexRecord(
                chunk_id=cid, tenant_id=self.tenant_id, document_id=version.document_id,
                document_version_id=version.id, collection_name=self.index.collection_name, attempts=0,
                index_version=self.index.index_version, embedding_provider=self.embedder.provider,
                embedding_model=self.embedder.model_name,
            )
            rec.status, rec.error, rec.verified_at = IndexStatus.PENDING, None, None
            rec.embedding_model, rec.embedding_provider = self.embedder.model_name, self.embedder.provider
            self.session.add(rec)
            records[cid] = rec
        self.session.flush()
        return records

    def _vector_metadata(self, version: DocumentVersion, spec, dim: int, refs: dict[str, Any]) -> dict[str, Any]:
        meta = {
            "tenant_id": self.tenant_id,
            "document_id": version.document_id,
            "document_version_id": version.id,
            "chunk_id": spec.id,
            "chunk_index": spec.chunk_index,
            "chunk_level": spec.level,
            "parent_chunk_id": spec.parent_id,
            "source": version.document.filename,
            "page": spec.page,
            "row": spec.row,
            "index_version": self.index.index_version,
            "embedding_model": self.embedder.model_name,
            "embedding_dim": dim,
        }
        meta = {k: v for k, v in meta.items() if v is not None}
        # Taxonomy references are written even when None: Chroma merges metadata on upsert and a
        # None value removes a stale key (e.g. a domain removed since the last indexing).
        meta.update(refs)
        return meta

    def _promote(self, doc: Document, version: DocumentVersion) -> None:
        """Make a fully indexed version the served one and retire the previous one."""
        previous_id = doc.current_version_id if doc.current_version_id != version.id else None
        version.status = VersionStatus.INDEXED
        version.indexed_at = utcnow()
        doc.current_version_id = version.id
        doc.status = DocumentStatus.INDEXED
        if version.id in self._indexed_revision:
            doc.indexed_classification_revision = self._indexed_revision[version.id]
        if previous_id:
            previous = self.session.get(DocumentVersion, previous_id)
            self.index.delete_where({"document_version_id": previous_id})
            for rec in self.session.scalars(select(IndexRecord).where(IndexRecord.document_version_id == previous_id)):
                rec.status = IndexStatus.REMOVED
            if previous is not None:
                previous.status = VersionStatus.SUPERSEDED
        self.session.commit()

    def _fail_item(self, item: IngestionJobItem, doc: Document, version: DocumentVersion, exc: Exception) -> None:
        self.session.rollback()
        if isinstance(exc, AppError):
            message, code = exc.message, exc.code
        elif isinstance(exc, PipelineFailure):  # messages we wrote, or already sanitised by _stage
            message, code = str(exc), exc.code
        else:  # failure outside a stage (e.g. promotion): never persist raw exception text
            logger.error("Unexpected ingestion failure for item %s (%s)", item.id, item.filename, exc_info=exc)
            message, code = UNEXPECTED_FAILURE
        version.status = VersionStatus.FAILED
        version.error = message
        item.status = ItemStatus.FAILED
        item.error = message
        item.error_code = code
        item.finished_at = utcnow()
        self._settle_document_after_failure(doc, version)
        self.session.commit()

    def _settle_document_after_failure(self, doc: Document, version: DocumentVersion) -> None:
        current = self.session.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None
        if current is None or current.id == version.id or current.status != VersionStatus.INDEXED:
            # Nothing is being served: point at the latest attempt so reindex/retry targets it.
            doc.current_version_id = version.id
            doc.status = DocumentStatus.FAILED
        # else: an earlier indexed version keeps serving; the failed version is visible in history.

    # ================================================================== jobs, stages, audit

    def _start_job(self, job_type: JobType, parent: IngestionJob | None = None) -> IngestionJob:
        job = IngestionJob(
            tenant_id=self.tenant_id, job_type=job_type, status=JobStatus.RUNNING, started_at=utcnow(),
            parent_job_id=parent.id if parent else None, retry_count=(parent.retry_count + 1) if parent else 0,
            created_by_user_id=self.user_id,
            embedding_model=self.embedder.model_name, index_version=self.index.index_version,
            collection_name=self.index.collection_name,
        )
        self.session.add(job)
        self.session.commit()
        return job

    def _new_item(self, job, position, filename, outcome, doc, version) -> IngestionJobItem:
        item = IngestionJobItem(
            job_id=job.id, position=position, filename=filename, outcome=outcome, status=ItemStatus.RUNNING,
            document_id=doc.id if doc else None, document_version_id=version.id if version else None,
        )
        self.session.add(item)
        self.session.commit()
        return item

    @contextmanager
    def _stage(self, job, item, version, name: StageName) -> Iterator[StageHandle]:
        handle = StageHandle()
        started, t0 = utcnow(), time.perf_counter()
        error: str | None = None
        try:
            yield handle
        except PipelineFailure as exc:
            # Raised deliberately after per-chunk failures were recorded: keep those changes.
            error = str(exc)
            raise
        except AppError as exc:
            # Our own errors carry client-safe messages and stable codes (e.g. parse_failed, no_text).
            error = exc.message
            self.session.rollback()  # discard half-applied stage changes; the stage record below is kept
            raise
        except Exception as exc:
            # Unexpected failure: full detail to the server log, a fixed safe message to the records.
            logger.error("Ingestion stage %s failed (job %s, item %s)", name, job.id, item.id, exc_info=exc)
            error, code = STAGE_FAILURES.get(name, UNEXPECTED_FAILURE)
            self.session.rollback()
            raise PipelineFailure(error, code=code) from exc
        finally:
            status = StageStatus.FAILED if error else (StageStatus.PARTIAL if handle.partial else StageStatus.SUCCEEDED)
            self.session.add(IngestionStage(
                job_id=job.id, job_item_id=item.id, document_version_id=version.id if version else None,
                stage=name, status=status, attempts=handle.attempts, input_count=handle.input_count,
                output_count=handle.output_count, failed_count=handle.failed_count, started_at=started,
                finished_at=utcnow(), duration_ms=int((time.perf_counter() - t0) * 1000), error=error,
                details=handle.details or None,
            ))
            self.session.commit()

    def _finish_job(self, job: IngestionJob, forced_status: JobStatus | None = None) -> IngestionJob:
        self.session.refresh(job)
        items = list(job.items)
        stages = list(job.stages)

        def total(stage: StageName, attr: str, only_ok: bool = False) -> int:
            return sum(
                getattr(s, attr) or 0 for s in stages
                if s.stage == stage and (not only_ok or s.status != StageStatus.FAILED)
            )

        version_ids = {i.document_version_id for i in items if i.document_version_id and i.status != ItemStatus.DUPLICATE}
        job.documents_received = len(items)
        job.documents_processed = sum(i.status == ItemStatus.SUCCEEDED for i in items)
        job.documents_duplicate = sum(i.status == ItemStatus.DUPLICATE for i in items)
        job.documents_failed = sum(i.status == ItemStatus.FAILED for i in items)
        job.pages_processed = total(StageName.PARSE, "output_count", only_ok=True)
        job.text_chars_extracted = sum(
            (s.details or {}).get("chars", 0) for s in stages if s.stage == StageName.PARSE and s.status != StageStatus.FAILED
        )
        job.chunks_generated = total(StageName.CHUNK, "input_count", only_ok=True)
        job.chunks_accepted = total(StageName.CHUNK, "output_count", only_ok=True)
        job.chunks_rejected = total(StageName.CHUNK, "failed_count", only_ok=True)
        job.embedding_attempts = total(StageName.EMBED, "attempts")
        job.embedding_successes = total(StageName.EMBED, "output_count")
        job.embedding_failures = total(StageName.EMBED, "failed_count")
        job.vectors_written = total(StageName.INDEX, "output_count")
        if version_ids:
            job.chunks_persisted = self.session.scalar(
                select(func.count()).select_from(Chunk).where(Chunk.document_version_id.in_(version_ids))
            )
            job.vectors_verified = self.session.scalar(
                select(func.count()).select_from(IndexRecord).where(
                    IndexRecord.document_version_id.in_(version_ids),
                    IndexRecord.collection_name == job.collection_name,
                    IndexRecord.status == IndexStatus.INDEXED,
                    IndexRecord.verified_at.is_not(None),
                )
            )
        dims = [(s.details or {}).get("dimensions") for s in stages if s.stage == StageName.EMBED]
        job.embedding_dimensions = next((d for d in dims if d), None)

        if forced_status:
            job.status = forced_status
        elif job.documents_failed == 0:
            job.status = JobStatus.SUCCEEDED
        elif job.documents_processed + job.documents_duplicate > 0:
            job.status = JobStatus.PARTIALLY_FAILED
        else:
            job.status = JobStatus.FAILED
        job.finished_at = utcnow()
        if job.started_at:
            job.duration_ms = int((_aware(job.finished_at) - _aware(job.started_at)).total_seconds() * 1000)
        self.session.commit()
        return job

    def _audit(self, action: str, entity_type: str, entity_id: str, details: dict | None) -> None:
        self.session.add(AuditEvent(
            tenant_id=self.tenant_id, actor=self.actor, action=action,
            entity_type=entity_type, entity_id=entity_id, details=details,
        ))

    def _get_live_document(self, document_id: str) -> Document:
        doc = self.session.get(Document, document_id)
        if doc is None or doc.tenant_id != self.tenant_id or doc.status == DocumentStatus.DELETED:
            raise NotFoundError(f"Document {document_id} not found")
        return doc


def _aware(dt):
    """SQLite returns naive datetimes even for timezone-aware columns."""
    from datetime import timezone

    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
