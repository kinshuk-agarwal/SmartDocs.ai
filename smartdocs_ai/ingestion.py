"""Persistent, recoverable, observable document ingestion.

Pipeline per document version, each step recorded as an ``IngestionStage`` row
and committed before the next starts (so a crash leaves an accurate trail):

    store -> parse -> chunk -> persist_chunks -> embed -> index -> verify

``store`` runs in the upload request (the file is on disk and the job is ``queued`` when the
request returns); the remaining stages run in a worker (``python -m smartdocs_ai.worker``), or in
the request itself with ``INGESTION_MODE=inline``. Workers claim a job with a conditional UPDATE
(exactly one wins) and hold a renewable lease; a job whose lease expires is picked up again and
*resumes*: the stored extraction is reused and already verified vectors are not re-embedded.
Transient failures (embedding / vector index) are retried automatically with backoff.

A version only becomes the document's served (current) version once *every*
accepted chunk has a verified vector. If a new version fails, the previously
indexed version keeps serving. Job metrics are computed from persisted rows
when the job finishes - never from attempted operations.
"""
from __future__ import annotations

import logging
import shutil
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator

from langchain_core.documents import Document as LCDocument
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db.base import utcnow
from .db.models import (
    AccessEffect,
    AuditEvent,
    AuthSession,
    Chunk,
    Document,
    DocumentExtraction,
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
from .chunking import ChunkingResult, build_chunks, chunking_strategy, document_title, extract_structure
from .classification import ClassificationService, vector_taxonomy_refs
from .embedding import EmbeddingService
from .graph import prune_orphans, sync_version_graph
from .errors import AppError, ConflictError, NotFoundError, StorageError, UploadError, VectorIndexError
from .rag_pipeline import parse_file, parser_id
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

# Failure codes worth retrying automatically: the provider or the index may recover. Everything
# else (corrupt file, no text, not permitted, ...) fails the same way again and is not retried.
TRANSIENT_ERROR_CODES = frozenset({
    "embedding_failed", "index_write_failed", "vector_index_error", "partial_index_failure",
    "internal_error", "database_error",
})
# Page metadata kept in a stored extraction (loaders also add e.g. absolute file paths).
_EXTRACTION_META_KEYS = ("page", "row", "title", "total_pages", "page_label")


def _claimable(now):
    """Jobs a worker may take: queued and due, or running with an expired lease (its worker died)."""
    J = IngestionJob
    return or_(
        and_(J.status == JobStatus.QUEUED, or_(J.next_attempt_at.is_(None), J.next_attempt_at <= now)),
        and_(J.status == JobStatus.RUNNING, J.lease_expires_at.is_not(None), J.lease_expires_at < now),
    )


def ended_session_condition(settings: Settings, now: datetime | None = None):
    """Documents whose temporary session has ended: revoked, expired, idle too long, or gone."""
    now = now or utcnow()
    idle = timedelta(minutes=settings.session_idle_minutes)
    live = select(AuthSession.id).where(
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > now, AuthSession.last_seen_at > now - idle)
    return and_(Document.temporary_session_id.is_not(None), Document.temporary_session_id.not_in(live))


def purge_temporary_documents(session: Session, settings: Settings, index: VectorIndex, *,
                              session_id: str | None = None, limit: int = 200) -> dict[str, int]:
    """Purge temporary documents: those of ``session_id`` (at logout), else those of every ended
    session (the sweep run at login, in the worker loop and by ``cli purge-temporary``).

    Each document goes through the normal delete (vectors removed and verified, chunks, parents,
    extracted text, graph evidence and stored files), then its rows are removed entirely (versions,
    classification and permissions cascade). Only documents carrying that session id are touched,
    so other users and permanent documents are never affected. A document still being processed,
    or one that fails, is left for the next sweep."""
    cond = Document.temporary_session_id == session_id if session_id else ended_session_condition(settings)
    docs = list(session.execute(select(Document.id, Document.tenant_id, Document.status, Document.filename)
                                .where(cond).limit(limit)).all())
    result = {"purged": 0, "deferred": 0, "failed": 0, "vectors_removed": 0}
    for doc_id, tenant_id, status, filename in docs:
        if status == DocumentStatus.PROCESSING:
            # A worker may be mid-pipeline on it (and about to write vectors): purge it once it settles.
            result["deferred"] += 1
            continue
        service = IngestionService(session, settings, index, None, actor="system:temporary-cleanup", tenant_id=tenant_id)
        try:
            if status != DocumentStatus.DELETED:
                result["vectors_removed"] += service.delete_document(doc_id)["vectors_removed"]
            session.execute(delete(Document).where(Document.id == doc_id))
            service._audit("document.temporary_purged", "document", doc_id, {"filename": filename})
            session.commit()
            result["purged"] += 1
        except Exception:
            session.rollback()
            result["failed"] += 1
            logger.warning("Purging temporary document %s failed; the next sweep retries it", doc_id, exc_info=True)
    return result


def claim_job(session: Session, job_id: str, worker_id: str, lease_seconds: int) -> bool:
    """Atomically claim one job. The UPDATE re-checks claimability, so when two workers race for the
    same job exactly one row update succeeds (on SQLite and PostgreSQL alike)."""
    now = utcnow()
    J = IngestionJob
    result = session.execute(
        update(J).where(J.id == job_id, _claimable(now)).values(
            status=JobStatus.RUNNING, claimed_by=worker_id, lease_expires_at=now + timedelta(seconds=lease_seconds),
            attempts=J.attempts + 1, started_at=func.coalesce(J.started_at, now), next_attempt_at=None,
        ).execution_options(synchronize_session=False)
    )
    session.commit()
    return result.rowcount == 1


class LeaseLost(Exception):
    """This process no longer holds the job's lease: another worker took the job over (our lease
    expired, e.g. the database was unreachable for a whole lease period), so stop without writing
    anything more for it."""


def renew_lease(session: Session, job_id: str, worker_id: str, lease_seconds: int) -> bool:
    """Extend the lease of a job this worker holds. False when the job is no longer ours (claimed by
    someone else, or no longer running); the UPDATE checks ownership, so a renewal can never steal a
    job back from the worker that took it over."""
    J = IngestionJob
    result = session.execute(
        update(J).where(J.id == job_id, J.claimed_by == worker_id, J.status == JobStatus.RUNNING)
        .values(lease_expires_at=utcnow() + timedelta(seconds=lease_seconds))
        .execution_options(synchronize_session=False)
    )
    session.commit()
    return result.rowcount == 1


class LeaseKeeper:
    """Keeps a claimed job's lease alive from a background thread while the job is processed.

    Renewal is time-based, every third of the lease, on its own database session, so the lease stays
    valid however long one step takes (a large PDF, a slow model call) and still expires within one
    lease period when the process dies. A failed renewal (database briefly unavailable) is retried at
    the next tick; two more ticks fit in the lease. When a renewal finds the job is no longer ours,
    ``lost`` is set and the pipeline stops at its next step (``check`` raises LeaseLost).

        with LeaseKeeper(session_factory, job.id, worker_id, lease_seconds) as lease:
            service.process_job(job, lease=lease)
    """

    def __init__(self, session_factory: Callable[[], Session], job_id: str, worker_id: str, lease_seconds: int,
                 interval: float | None = None):
        self.session_factory = session_factory
        self.job_id = job_id
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.interval = interval if interval is not None else max(0.05, lease_seconds / 3)
        self.lost = threading.Event()
        self.renewals = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"lease-{job_id[:8]}", daemon=True)

    def __enter__(self) -> "LeaseKeeper":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join(timeout=30)

    def check(self) -> None:
        if self.lost.is_set():
            raise LeaseLost(f"Job {self.job_id} is no longer held by {self.worker_id}")

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                with self.session_factory() as session:
                    renewed = renew_lease(session, self.job_id, self.worker_id, self.lease_seconds)
            except Exception:
                logger.warning("Renewing the lease of job %s failed; retrying in %.0fs", self.job_id,
                               self.interval, exc_info=True)
                continue
            if not renewed:
                if not self._stop.is_set():  # not merely the job finishing as we ticked
                    self.lost.set()
                return
            self.renewals += 1


def claim_next_job(session: Session, worker_id: str, lease_seconds: int) -> str | None:
    """Claim the oldest claimable job, or return None when there is nothing to do."""
    candidates = session.scalars(
        select(IngestionJob.id).where(_claimable(utcnow())).order_by(IngestionJob.created_at).limit(10)
    ).all()
    for job_id in candidates:
        if claim_job(session, job_id, worker_id, lease_seconds):
            return job_id
    return None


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
        temporary_session_id: str | None = None,
    ):
        """``tenant_id`` comes from the authenticated principal (the settings' default tenant is used
        only by the CLI). ``can_access`` decides whether the caller may see an existing document
        (None = unrestricted); ``membership_id`` of a scoped uploader receives an explicit allow on
        documents it creates, so uploaders keep access to what they upload.

        ``private_namespace`` (owner mode, non-admin uploader): filenames and duplicate detection are
        per uploader, so two people can upload a file with the same name or content without seeing
        or replacing each other's document. New documents record ``user_id`` as their owner.

        ``temporary_session_id``: uploads are temporary documents of that sign-in session (see
        ``purge_temporary_documents``). They live in their own filename namespace, so they never become
        a new version of a permanent document (nor the reverse)."""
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
        self.temporary_session_id = temporary_session_id
        # version id -> classification revision its vectors were written with (set at the index stage)
        self._indexed_revision: dict[str, int] = {}
        self._lease: LeaseKeeper | None = None

    # ================================================================== public API

    def upload(self, files: list[IncomingFile], job_type: JobType = JobType.UPLOAD,
               scope_domain_id: str | None = None) -> IngestionJob:
        """Store the files and queue them (one job). With ``INGESTION_MODE=inline`` the job is also
        processed before returning; otherwise a worker picks it up.

        ``scope_domain_id``: the uploader's validated primary scope (see
        ClassificationService.resolve_upload_scope), applied to documents this upload creates."""
        job = self._start_job(job_type)
        for position, incoming in enumerate(files):
            self._ingest_incoming(job, position, incoming, scope_domain_id)
        return self._run_inline(self._settle_enqueued(job))

    def reindex_document(self, document_id: str) -> IngestionJob:
        doc = self._get_live_document(document_id)
        version = self.session.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None
        if version is None:
            raise ConflictError(f"Document {document_id} has no version to re-index")
        self._audit("document.reindex_requested", "document", doc.id, {"version_id": version.id})
        job = self._start_job(JobType.REINDEX)
        self._new_item(job, 0, doc.filename, ItemOutcome.REINDEX, doc, version, status=ItemStatus.QUEUED)
        return self._run_inline(self._settle_enqueued(job))

    def process_job(self, job: IngestionJob, lease: LeaseKeeper | None = None) -> IngestionJob:
        """Worker entry point for a job this process has claimed: run every queued item through the
        pipeline, then finish the job or schedule an automatic retry of its transient failures.

        While it runs, a LeaseKeeper renews the claim in the background (``lease``, or one started
        here on this session's engine). Each stage checks it before committing and raises LeaseLost
        if another worker has taken the job over, so nothing more is written for a job we lost.

        A retry (manual, automatic or after a lost lease) *resumes*: the stored extraction is reused
        and vectors that were already written and verified are not embedded again."""
        if lease is None:
            leases = sessionmaker(bind=self.session.get_bind(), expire_on_commit=False)
            with LeaseKeeper(leases, job.id, job.claimed_by, self.settings.worker_lease_seconds) as lease:
                return self.process_job(job, lease=lease)
        self._lease = lease
        try:
            return self._process_claimed_job(job)
        finally:
            self._lease = None  # the keeper stops with this job; later work on this service has no lease

    def _process_claimed_job(self, job: IngestionJob) -> IngestionJob:
        resume = job.job_type == JobType.RETRY or job.attempts > 1
        # The job records the model that actually embeds its documents: this worker's, not the one the
        # enqueuing API process had configured.
        job.embedding_model = self.embedder.model_name
        self.session.commit()
        if job.attempts > job.max_attempts:
            # Claimed again after its worker died on every attempt (e.g. a file that crashes the
            # process): stop instead of looping forever.
            for item in job.items:
                if item.status in (ItemStatus.QUEUED, ItemStatus.RUNNING):
                    self._abandon_item(item, "Interrupted: processing stopped repeatedly before this item finished",
                                       code="worker_lost")
            self._audit("ingestion.job_interrupted", "ingestion_job", job.id, {"attempts": job.attempts})
            return self._finish_job(job, forced_status=JobStatus.INTERRUPTED)
        for item in list(job.items):
            if item.status not in (ItemStatus.QUEUED, ItemStatus.RUNNING):
                continue
            self._heartbeat()
            doc = self.session.get(Document, item.document_id) if item.document_id else None
            version = self.session.get(DocumentVersion, item.document_version_id) if item.document_version_id else None
            if (doc is None or version is None or doc.status in (DocumentStatus.DELETED, DocumentStatus.DELETING)
                    or version.status in (VersionStatus.DELETED, VersionStatus.SUPERSEDED)):
                item.status, item.error_code = ItemStatus.FAILED, "document_gone"
                item.error, item.finished_at = "The document was deleted or replaced before it was processed", utcnow()
                self.session.commit()
                continue
            item.status = ItemStatus.RUNNING
            self.session.commit()
            self._process_version(job, item, doc, version, resume=resume)
        return self._complete_or_retry(job)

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
            self._new_item(job, position, old_item.filename, ItemOutcome.RETRY, doc, version, status=ItemStatus.QUEUED)
        return self._run_inline(self._settle_enqueued(job))

    def recover_interrupted_jobs(self, include_live: bool = False) -> list[str]:
        """Mark work abandoned by a crashed/killed process as interrupted (retryable afterwards).

        By default only jobs nobody can still be working on are touched: running jobs without a
        lease or with an expired one. ``include_live=True`` (single-process inline mode at API
        startup, where nothing else can be processing) also takes queued and leased jobs.
        """
        J = IngestionJob
        stale = utcnow() - timedelta(seconds=self.settings.worker_lease_seconds)
        if include_live:
            condition = J.status.in_((JobStatus.RUNNING, JobStatus.QUEUED, JobStatus.RECEIVING))
        else:
            condition = or_(
                and_(J.status == JobStatus.RUNNING, or_(J.lease_expires_at.is_(None), J.lease_expires_at < utcnow())),
                # an upload request that died while storing files
                and_(J.status == JobStatus.RECEIVING, J.created_at < stale),
            )
        jobs = self.session.scalars(select(IngestionJob).where(condition)).all()
        for job in jobs:
            for item in job.items:
                if item.status in (ItemStatus.RUNNING, ItemStatus.QUEUED):
                    self._abandon_item(item, "Interrupted: the server stopped before this item finished")
            self._audit("ingestion.job_interrupted", "ingestion_job", job.id, None)
            self._finish_job(job, forced_status=JobStatus.INTERRUPTED)
        return [j.id for j in jobs]

    def _abandon_item(self, item: IngestionJobItem, message: str, code: str = "interrupted") -> None:
        item.status, item.error, item.error_code, item.finished_at = ItemStatus.FAILED, message, code, utcnow()
        item.current_stage = None
        if item.document_version_id:
            version = self.session.get(DocumentVersion, item.document_version_id)
            if version and version.status in (VersionStatus.PENDING, VersionStatus.PROCESSING):
                version.status = VersionStatus.FAILED
                version.error = message
                self._settle_document_after_failure(version.document, version)
        self.session.commit()

    # ================================================================== queue plumbing

    def _settle_enqueued(self, job: IngestionJob) -> IngestionJob:
        """A job with nothing left to process (all duplicates or rejected) finishes now; otherwise
        it stays queued for a worker."""
        self.session.refresh(job)
        if any(i.status == ItemStatus.QUEUED for i in job.items):
            job.status = JobStatus.QUEUED  # every file is stored: now workers may claim it
            self.session.commit()
            return job
        return self._finish_job(job)

    def _run_inline(self, job: IngestionJob) -> IngestionJob:
        """``INGESTION_MODE=inline``: process the queued job now, through the same claim/process
        path a worker uses. Automatic retries run immediately (there is nobody to wait for)."""
        if self.settings.ingestion_mode != "inline":
            return job
        while job.status == JobStatus.QUEUED:
            job.next_attempt_at = None
            self.session.commit()
            if not claim_job(self.session, job.id, "inline", self.settings.worker_lease_seconds):
                break
            self.session.refresh(job)
            try:
                job = self.process_job(job)
            except LeaseLost:
                # Only possible when a worker runs against an inline-mode API: it owns the job now.
                logger.warning("Job %s was taken over by a worker while this request processed it", job.id)
                self.session.rollback()
                self.session.refresh(job)
                break
        return job

    def _complete_or_retry(self, job: IngestionJob) -> IngestionJob:
        """Finish the job, or put its transiently failed items back in the queue (with backoff)."""
        self._heartbeat()  # only the lease holder may settle the job
        self.session.refresh(job)
        if any(i.status in (ItemStatus.QUEUED, ItemStatus.RUNNING) for i in job.items):
            # Defensive: never finish a job with unprocessed items; hand it back to the queue.
            job.status, job.claimed_by, job.lease_expires_at = JobStatus.QUEUED, None, None
            self.session.commit()
            return job
        transient = [i for i in job.items if i.status == ItemStatus.FAILED and i.error_code in TRANSIENT_ERROR_CODES]
        if not transient or job.attempts >= job.max_attempts:
            return self._finish_job(job)
        for item in transient:
            item.status, item.finished_at, item.current_stage = ItemStatus.QUEUED, None, None
            version = self.session.get(DocumentVersion, item.document_version_id) if item.document_version_id else None
            if version is not None and version.status == VersionStatus.FAILED:
                version.status = VersionStatus.PENDING
                doc = version.document
                if doc.current_version_id == version.id and doc.status == DocumentStatus.FAILED:
                    doc.status = DocumentStatus.PROCESSING
        delay = self.settings.ingestion_retry_backoff_seconds * (2 ** max(0, job.attempts - 1))
        job.status, job.claimed_by, job.lease_expires_at = JobStatus.QUEUED, None, None
        job.next_attempt_at = utcnow() + timedelta(seconds=delay)
        job.error = (f"Attempt {job.attempts} of {job.max_attempts} failed for {len(transient)} file(s); "
                     f"retrying automatically")
        self._audit("ingestion.job_retry_scheduled", "ingestion_job", job.id,
                    {"attempt": job.attempts, "items": [i.id for i in transient], "delay_seconds": delay})
        self.session.commit()
        return job

    def _sync_graph(self, version: DocumentVersion) -> dict[str, Any]:
        """Knowledge-graph evidence for the version's chunks (smartdocs_ai.graph). Best effort, in a
        savepoint: a failure is logged and recorded, and never fails or rolls back ingestion."""
        try:
            with self.session.begin_nested():
                return sync_version_graph(self.session, version)
        except Exception:
            logger.warning("Knowledge graph extraction failed for version %s", version.id, exc_info=True)
            return {"error": "knowledge graph extraction failed"}

    def _heartbeat(self) -> None:
        """Called between pipeline steps and before each stage commits: raises LeaseLost when the
        job being processed was taken over (the LeaseKeeper renews the lease in the background)."""
        if self._lease is not None:
            self._lease.check()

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
        prune_orphans(self.session, self.tenant_id)  # graph evidence went with the chunks (cascade)
        self.session.execute(delete(ParentChunk).where(ParentChunk.document_id == doc.id))
        # The stored extraction holds the full extracted text: a deleted document keeps none of it.
        self.session.execute(delete(DocumentExtraction).where(DocumentExtraction.document_id == doc.id))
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
        key = f"{self.user_id}/{filename}" if self.private_namespace else filename
        return f"tmp/{self.temporary_session_id}/{key}" if self.temporary_session_id else key

    def _ingest_incoming(self, job: IngestionJob, position: int, incoming: IncomingFile,
                         scope_domain_id: str | None = None) -> None:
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
        # Never link to another session's temporary document: it disappears when that session ends.
        dup_query = dup_query.where(or_(Document.temporary_session_id.is_(None),
                                        Document.temporary_session_id == self.temporary_session_id))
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
                owner_user_id=self.user_id, temporary_session_id=self.temporary_session_id,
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

        if scope_domain_id and outcome == ItemOutcome.CREATED:
            # Only a brand-new document takes the uploader's scope; a new version of an existing
            # document keeps its classification (it is never overwritten by an upload).
            try:
                ClassificationService(self.session, self.tenant_id, actor=self.actor).apply_upload_scope(
                    doc.id, scope_domain_id)
            except AppError as exc:  # e.g. the domain was disabled after the request was validated
                self._fail_item(item, doc, version, exc)
                return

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
        item.status = ItemStatus.QUEUED  # stored: the remaining stages run in a worker
        self.session.commit()

    # ================================================================== version pipeline

    def _process_version(self, job: IngestionJob, item: IngestionJobItem, doc: Document, version: DocumentVersion,
                         resume: bool = False) -> None:
        version.status = VersionStatus.PROCESSING
        version.error = None
        self.session.commit()
        try:
            self._run_pipeline(job, item, version, resume=resume)
            self._heartbeat()  # never promote a version for a job another worker now owns
            self._promote(doc, version)
        except LeaseLost:
            raise  # not this item's failure: the job's new owner processes it
        except Exception as exc:
            self._fail_item(item, doc, version, exc)
            return
        item.status = ItemStatus.SUCCEEDED
        item.finished_at = utcnow()
        item.current_stage = None
        self.session.commit()

    def _load_or_parse(self, version: DocumentVersion, st: "StageHandle") -> list[LCDocument]:
        """The version's pages: from its stored extraction when there is one for this parser (a
        resumed job does not parse again), else parsed now and stored with the detected structure."""
        parser = parser_id(version.file_type)
        stored = self.session.scalar(select(DocumentExtraction).where(
            DocumentExtraction.document_version_id == version.id, DocumentExtraction.parser == parser))
        if stored is not None:
            pages = [LCDocument(page_content=p["text"], metadata=dict(p.get("metadata") or {})) for p in stored.pages]
            version.page_count, version.char_count = stored.page_count, stored.char_count
            st.details = {"pages": stored.page_count or 0, "chars": stored.char_count, "segments": len(pages),
                          "parser": parser, "reused_extraction": True}
            return pages
        t0 = time.perf_counter()
        parsed = parse_file(self.settings.data_dir / version.storage_path, version.original_filename)
        structure = extract_structure(parsed.pages, settings=self.settings, file_type=version.file_type)
        self.session.add(DocumentExtraction(
            tenant_id=self.tenant_id, document_id=version.document_id, document_version_id=version.id,
            parser=parser, page_count=parsed.page_count, char_count=parsed.char_count,
            pages=[{"text": p.page_content, "metadata": {
                k: v for k, v in (p.metadata or {}).items()
                if k in _EXTRACTION_META_KEYS and isinstance(v, (str, int, float, bool))
            }} for p in parsed.pages],
            structure=structure, duration_ms=int((time.perf_counter() - t0) * 1000),
        ))
        version.page_count, version.char_count = parsed.page_count, parsed.char_count
        st.details = {"pages": parsed.page_count or 0, "chars": parsed.char_count, "segments": len(parsed.pages),
                      "parser": parser, "headings": len(structure["headings"]), "sections": structure["sections"]}
        return parsed.pages

    def _run_pipeline(self, job: IngestionJob, item: IngestionJobItem, version: DocumentVersion,
                      resume: bool = False) -> None:
        with self._stage(job, item, version, StageName.PARSE) as st:
            st.input_count = 1
            pages = self._load_or_parse(version, st)
            st.output_count = version.page_count or 0

        with self._stage(job, item, version, StageName.CHUNK) as st:
            version.title = document_title(pages, version.original_filename)
            chunked = build_chunks(
                pages, document_version_id=version.id, settings=self.settings, file_type=version.file_type,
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
            st.details["graph"] = self._sync_graph(version)

        # Resuming: vectors already written *and verified* for exactly these chunk IDs (same version,
        # chunking and text) are kept if they are still in the index; only the rest is embedded.
        keep: set[str] = set()
        if resume:
            verified = set(self.session.scalars(select(IndexRecord.chunk_id).where(
                IndexRecord.document_version_id == version.id,
                IndexRecord.collection_name == self.index.collection_name,
                IndexRecord.status == IndexStatus.INDEXED, IndexRecord.verified_at.is_not(None),
            ))) & {s.id for s in specs}
            keep = self.index.existing_ids(sorted(verified)) if verified else set()
        records = self._reset_index_records(version, [s.id for s in specs], keep=keep)
        to_embed = [s for s in specs if s.id not in keep]

        with self._stage(job, item, version, StageName.EMBED) as st:
            # Embedded text carries the document title and section (contextual embeddings); the stored
            # chunk text stays canonical.
            outcome = self.embedder.embed_texts([s.embed_text or s.text for s in to_embed], on_batch=self._heartbeat)
            st.input_count, st.output_count, st.failed_count = len(to_embed), outcome.successes, outcome.failures
            st.attempts = outcome.attempts
            st.details = {"model": self.embedder.model_name, "provider": self.embedder.provider,
                          "dimensions": outcome.dimensions, "reused_vectors": len(keep)}
            for i, spec in enumerate(to_embed):
                rec = records[spec.id]
                rec.attempts += 1
                rec.embedding_dim = outcome.dimensions
                if outcome.vectors[i] is None:
                    rec.status, rec.error = IndexStatus.FAILED, "embedding failed: provider error"
            st.partial = 0 < outcome.failures < len(to_embed)
            if to_embed and outcome.successes == 0:
                # Provider error text is logged by EmbeddingService; it is not stored or returned.
                raise PipelineFailure(
                    f"Embedding failed for all {len(to_embed)} chunks: the embedding provider returned an error",
                    code="embedding_failed",
                )

        embedded = [(s, outcome.vectors[i]) for i, s in enumerate(to_embed) if outcome.vectors[i] is not None]
        written: list[str] = []
        with self._stage(job, item, version, StageName.INDEX) as st:
            st.input_count = len(embedded)
            # Classification references as of now; _promote records this revision as indexed.
            refs = vector_taxonomy_refs(self.session, version.document)
            self._indexed_revision[version.id] = refs["classification_revision"]
            if keep:
                # Reused vectors get the current taxonomy references too (metadata only, no re-embedding).
                self.index.update_metadata(sorted(keep), refs)
                st.details = {"reused_vectors": len(keep)}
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
            if embedded and not written:
                raise PipelineFailure("Vector index write failed for all chunks", code="index_write_failed")

        with self._stage(job, item, version, StageName.VERIFY) as st:
            st.input_count = len(written) + len(keep)
            present = self.index.existing_ids(written + sorted(keep))
            now = utcnow()
            for cid in written:
                rec = records[cid]
                if cid in present:
                    rec.status, rec.verified_at, rec.error = IndexStatus.INDEXED, now, None
                else:
                    rec.status, rec.error = IndexStatus.FAILED, "vector not found in index after write"
            for cid in keep - present:  # vanished between the resume check and now
                records[cid].status, records[cid].error = IndexStatus.FAILED, "vector not found in index after write"
            st.output_count, st.failed_count = len(present), st.input_count - len(present)
            st.partial = 0 < len(present) < st.input_count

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
                section_path=p.section_path, section_level=p.section_level,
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
                section_title=s.section_title, section_path=s.section_path,
            ))
        self.session.flush()

    def _reset_index_records(self, version: DocumentVersion, chunk_ids: list[str],
                             keep: set[str] | None = None) -> dict[str, IndexRecord]:
        """Index records for ``chunk_ids`` in the active collection, reset to pending - except those in
        ``keep`` (verified vectors a resumed job reuses), which stay as they are."""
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
            if keep and cid in keep and cid in existing:
                records[cid] = existing[cid]
                continue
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
        item.current_stage = None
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
        # RECEIVING until every file is stored (see _settle_enqueued): a worker must never claim a job
        # whose items are still being added, or it would finish the job without them.
        job = IngestionJob(
            tenant_id=self.tenant_id, job_type=job_type, status=JobStatus.RECEIVING, started_at=None,
            max_attempts=self.settings.ingestion_max_attempts,
            parent_job_id=parent.id if parent else None, retry_count=(parent.retry_count + 1) if parent else 0,
            created_by_user_id=self.user_id,
            embedding_model=self.settings.embedding_model_name, index_version=self.index.index_version,
            collection_name=self.index.collection_name,
        )
        self.session.add(job)
        self.session.commit()
        return job

    def _new_item(self, job, position, filename, outcome, doc, version, status=ItemStatus.RUNNING) -> IngestionJobItem:
        item = IngestionJobItem(
            job_id=job.id, position=position, filename=filename, outcome=outcome, status=status,
            document_id=doc.id if doc else None, document_version_id=version.id if version else None,
        )
        self.session.add(item)
        self.session.commit()
        return item

    @contextmanager
    def _stage(self, job, item, version, name: StageName) -> Iterator[StageHandle]:
        handle = StageHandle()
        if item is not None:
            item.current_stage = name
        self._heartbeat()
        self.session.commit()
        started, t0 = utcnow(), time.perf_counter()
        error: str | None = None
        lease_lost = False
        try:
            yield handle
            self._heartbeat()  # commit this stage's work only while the job is still ours
        except LeaseLost:
            # Another worker owns the job now: discard this stage's changes and record nothing.
            lease_lost = True
            self.session.rollback()
            raise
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
            if not lease_lost:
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
        all_stages = list(job.stages)
        # A retried item has a stage row per attempt: counts come from its latest run of each stage
        # (so a retry does not double the totals); attempt counters still sum over every run.
        latest: dict[tuple[str | None, str], IngestionStage] = {}
        for st in all_stages:
            latest[(st.job_item_id, st.stage)] = st
        stages = list(latest.values())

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
        job.embedding_attempts = sum(s.attempts or 0 for s in all_stages if s.stage == StageName.EMBED)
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
        job.claimed_by, job.lease_expires_at, job.next_attempt_at = None, None, None
        for item in items:
            item.current_stage = None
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
