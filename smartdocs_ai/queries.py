"""Read-side queries for documents, jobs, metrics and index statistics."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from .db.models import (
    Chunk,
    Document,
    DocumentDomain,
    DocumentStatus,
    DocumentVersion,
    IndexRecord,
    IndexStatus,
    IngestionJob,
    JobStatus,
    ParentChunk,
)
from .errors import NotFoundError
from .vector_store import VectorIndex

if TYPE_CHECKING:
    from .access import DocumentAccess


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_documents(
    session: Session, tenant_id: str, include_deleted: bool = False, limit: int = 50, offset: int = 0,
    q: str | None = None, status: str | None = None, domain_ids: set[str] | None = None,
    document_type_id: str | None = None, classification_status: str | None = None,
    access_condition: ColumnElement[bool] | None = None,
) -> tuple[list[Document], int]:
    """One page of the tenant's documents, newest first, plus the total before pagination.

    ``q`` is a case-insensitive filename (or external ID) substring (wildcards are matched
    literally); ``status`` filters on document status. ``domain_ids`` keeps documents assigned to
    any of those domains; ``document_type_id`` and ``classification_status`` filter on the
    document's classification. Ordering is (created_at DESC, id DESC): ``id`` is unique, so rows
    with equal timestamps keep a fixed order and never move between pages.
    """
    conditions = [Document.tenant_id == tenant_id]
    if access_condition is not None:
        conditions.append(access_condition)  # authorization: totals count only readable documents
    if status:
        conditions.append(Document.status == status)
    elif not include_deleted:
        conditions.append(Document.status != DocumentStatus.DELETED)
    if q:
        pattern = f"%{_like_escape(q.lower())}%"
        conditions.append(or_(
            func.lower(Document.filename).like(pattern, escape="\\"),
            func.lower(Document.external_id).like(pattern, escape="\\"),
        ))
    if domain_ids is not None:
        conditions.append(Document.id.in_(
            select(DocumentDomain.document_id).where(DocumentDomain.domain_id.in_(domain_ids))
        ))
    if document_type_id:
        conditions.append(Document.document_type_id == document_type_id)
    if classification_status:
        conditions.append(Document.classification_status == classification_status)
    total = session.scalar(select(func.count()).select_from(Document).where(*conditions))
    page = session.scalars(
        select(Document).where(*conditions)
        .order_by(Document.created_at.desc(), Document.id.desc())
        .limit(limit).offset(offset)
    )
    return list(page), int(total or 0)


def get_document(session: Session, tenant_id: str, document_id: str) -> Document:
    doc = session.get(Document, document_id)
    if doc is None or doc.tenant_id != tenant_id:
        raise NotFoundError(f"Document {document_id} not found")
    return doc


def live_document_ids(session: Session, tenant_id: str, document_ids: list[str]) -> set[str]:
    """The subset of ``document_ids`` that exist in this tenant and are not deleted."""
    if not document_ids:
        return set()
    return set(session.scalars(
        select(Document.id).where(
            Document.id.in_(document_ids),
            Document.tenant_id == tenant_id,
            Document.status != DocumentStatus.DELETED,
        )
    ))


def chunk_counts(session: Session, document_ids: list[str], collection: str) -> dict[str, dict[str, int]]:
    """Per document: SQL chunk rows and indexed (verified) vectors for its *current* version."""
    if not document_ids:
        return {}
    chunk_rows = session.execute(
        select(Chunk.document_id, func.count())
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.document_id.in_(document_ids), Chunk.document_version_id == Document.current_version_id)
        .group_by(Chunk.document_id)
    ).all()
    indexed_rows = session.execute(
        select(IndexRecord.document_id, func.count())
        .join(Document, Document.id == IndexRecord.document_id)
        .where(
            IndexRecord.document_id.in_(document_ids),
            IndexRecord.document_version_id == Document.current_version_id,
            IndexRecord.collection_name == collection,
            IndexRecord.status == IndexStatus.INDEXED,
        )
        .group_by(IndexRecord.document_id)
    ).all()
    out = {d: {"chunk_count": 0, "indexed_chunk_count": 0} for d in document_ids}
    for d, n in chunk_rows:
        out[d]["chunk_count"] = n
    for d, n in indexed_rows:
        out[d]["indexed_chunk_count"] = n
    return out


def _resolve_version(session: Session, doc: Document, version_id: str | None) -> DocumentVersion | None:
    if version_id:
        version = session.get(DocumentVersion, version_id)
        if version is None or version.document_id != doc.id:
            raise NotFoundError(f"Version {version_id} not found for document {doc.id}")
        return version
    return session.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None


def list_chunks(
    session: Session, tenant_id: str, document_id: str, version_id: str | None = None,
    limit: int = 50, offset: int = 0, parent_id: str | None = None, access: "DocumentAccess | None" = None,
) -> tuple[Document, DocumentVersion | None, list[Chunk], int]:
    """One page of chunks for a document version (default: the current version), in document order.
    ``parent_id`` restricts the page to the children of one parent chunk. With ``access`` the
    document must be readable by that principal (else the same 404 as a missing document)."""
    doc = access.get_document(document_id) if access else get_document(session, tenant_id, document_id)
    version = _resolve_version(session, doc, version_id)
    if version is None:
        return doc, None, [], 0
    conditions = [Chunk.document_version_id == version.id, Chunk.tenant_id == tenant_id]
    if parent_id:
        conditions.append(Chunk.parent_chunk_id == parent_id)
    total = session.scalar(select(func.count()).select_from(Chunk).where(*conditions))
    page = session.scalars(select(Chunk).where(*conditions).order_by(Chunk.chunk_index).limit(limit).offset(offset))
    return doc, version, list(page), int(total or 0)


def list_parents(
    session: Session, tenant_id: str, document_id: str, version_id: str | None = None,
    limit: int = 50, offset: int = 0, access: "DocumentAccess | None" = None,
) -> tuple[Document, DocumentVersion | None, list[ParentChunk], int]:
    """One page of parent (section) chunks for a document version, in document order."""
    doc = access.get_document(document_id) if access else get_document(session, tenant_id, document_id)
    version = _resolve_version(session, doc, version_id)
    if version is None:
        return doc, None, [], 0
    conditions = [ParentChunk.document_version_id == version.id, ParentChunk.tenant_id == tenant_id]
    total = session.scalar(select(func.count()).select_from(ParentChunk).where(*conditions))
    page = session.scalars(
        select(ParentChunk).where(*conditions).order_by(ParentChunk.parent_index).limit(limit).offset(offset)
    )
    return doc, version, list(page), int(total or 0)


def parent_counts(session: Session, version_ids: list[str]) -> dict[str, int]:
    if not version_ids:
        return {}
    return dict(session.execute(
        select(ParentChunk.document_version_id, func.count())
        .where(ParentChunk.document_version_id.in_(version_ids)).group_by(ParentChunk.document_version_id)
    ).all())


def stale_metadata_documents(session: Session, tenant_id: str) -> int:
    return int(session.scalar(
        select(func.count()).select_from(Document).where(
            Document.tenant_id == tenant_id, Document.status == DocumentStatus.INDEXED,
            Document.indexed_classification_revision != Document.classification_revision,
        )
    ) or 0)


def tenant_vector_count(index: VectorIndex, tenant_id: str) -> int:
    """Vectors in the active collection that belong to ``tenant_id``."""
    return len(index.ids_where({"tenant_id": tenant_id}))


def served_chunk_ids(session: Session, tenant_id: str, collection: str,
                     access_condition: ColumnElement[bool] | None = None) -> set[str]:
    """Chunk IDs that retrieval may return: live document, current indexed version, verified vector."""
    return set(session.scalars(
        select(IndexRecord.chunk_id)
        .join(Document, Document.id == IndexRecord.document_id)
        .where(
            IndexRecord.tenant_id == tenant_id,
            IndexRecord.collection_name == collection,
            IndexRecord.status == IndexStatus.INDEXED,
            IndexRecord.document_version_id == Document.current_version_id,
            Document.status == DocumentStatus.INDEXED,
            *([access_condition] if access_condition is not None else []),
        )
    ))


def list_jobs(
    session: Session, tenant_id: str, limit: int = 50, offset: int = 0, status: str | None = None,
    visibility: ColumnElement[bool] | None = None,
) -> tuple[list[IngestionJob], int]:
    """One page of the tenant's jobs, newest first (ties broken by id), plus the total before pagination."""
    conditions = [IngestionJob.tenant_id == tenant_id]
    if visibility is not None:
        conditions.append(visibility)
    if status:
        conditions.append(IngestionJob.status == status)
    total = session.scalar(select(func.count()).select_from(IngestionJob).where(*conditions))
    page = session.scalars(
        select(IngestionJob).where(*conditions)
        .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
        .limit(limit).offset(offset)
    )
    return list(page), int(total or 0)


def get_job(session: Session, tenant_id: str, job_id: str,
            visibility: ColumnElement[bool] | None = None) -> IngestionJob:
    job = session.get(IngestionJob, job_id)
    if job is None or job.tenant_id != tenant_id:
        raise NotFoundError(f"Ingestion job {job_id} not found")
    if visibility is not None and not session.scalar(
        select(IngestionJob.id).where(IngestionJob.id == job_id, visibility)
    ):
        raise NotFoundError(f"Ingestion job {job_id} not found")
    return job


METRIC_FIELDS = (
    "documents_received", "documents_processed", "documents_duplicate", "documents_failed",
    "pages_processed", "text_chars_extracted", "chunks_generated", "chunks_accepted", "chunks_rejected",
    "chunks_persisted", "embedding_attempts", "embedding_successes", "embedding_failures",
    "vectors_written", "vectors_verified",
)


def pipeline_metrics(session: Session, tenant_id: str,
                     visibility: ColumnElement[bool] | None = None) -> dict[str, Any]:
    """Totals across the finished jobs the caller may see (each job's metrics were computed from
    persisted rows). ``visibility`` is the same job filter the job list uses, so the totals always
    add up to exactly the jobs that list shows; ``None`` means every job of the tenant."""
    J = IngestionJob
    scope = [J.tenant_id == tenant_id, *([visibility] if visibility is not None else [])]
    finished = J.status != JobStatus.RUNNING
    row = session.execute(
        select(
            func.count(),
            *(func.coalesce(func.sum(getattr(J, f)), 0) for f in METRIC_FIELDS),
            func.coalesce(func.sum(J.duration_ms), 0),
            func.avg(J.duration_ms),
            func.coalesce(func.sum(J.retry_count), 0),
        ).where(*scope, finished)
    ).one()
    by_status = dict(session.execute(
        select(J.status, func.count()).where(*scope).group_by(J.status)
    ).all())
    by_type = dict(session.execute(
        select(J.job_type, func.count()).where(*scope).group_by(J.job_type)
    ).all())
    models = session.execute(
        select(J.embedding_model, J.embedding_dimensions, func.count())
        .where(*scope, J.embedding_dimensions.is_not(None))
        .group_by(J.embedding_model, J.embedding_dimensions)
    ).all()
    totals = dict(zip(METRIC_FIELDS, (int(v) for v in row[1:1 + len(METRIC_FIELDS)])))
    return {
        "jobs_total": int(row[0]),
        "jobs_by_status": by_status,
        "jobs_by_type": by_type,
        "totals": totals,
        "total_duration_ms": int(row[-3]),
        "avg_job_duration_ms": float(row[-2]) if row[-2] is not None else None,
        "retries_total": int(row[-1]),
        "embedding_models": [{"model": m, "dimensions": d, "jobs": n} for m, d, n in models],
    }


def index_stats(
    session: Session, tenant_id: str, index: VectorIndex, verify: bool = False, include_global: bool = False
) -> dict[str, Any]:
    """SQL vs Chroma statistics for one tenant.

    Everything is tenant-scoped. ``include_global`` adds the collection-wide
    vector count across all tenants; it is for operator tooling (the CLI) only
    and is never set by the API.
    """
    status_counts = dict(session.execute(
        select(IndexRecord.status, func.count())
        .where(IndexRecord.tenant_id == tenant_id, IndexRecord.collection_name == index.collection_name)
        .group_by(IndexRecord.status)
    ).all())
    docs = dict(session.execute(
        select(Document.status, func.count()).where(Document.tenant_id == tenant_id).group_by(Document.status)
    ).all())
    chunk_total = session.scalar(select(func.count()).select_from(Chunk).where(Chunk.tenant_id == tenant_id))
    served = session.scalar(
        select(func.count()).select_from(IndexRecord)
        .join(Document, Document.id == IndexRecord.document_id)
        .where(
            IndexRecord.tenant_id == tenant_id,
            IndexRecord.collection_name == index.collection_name,
            IndexRecord.status == IndexStatus.INDEXED,
            IndexRecord.document_version_id == Document.current_version_id,
            Document.status == DocumentStatus.INDEXED,
        )
    )
    dims = session.execute(
        select(IndexRecord.embedding_model, IndexRecord.embedding_dim, func.count())
        .where(
            IndexRecord.tenant_id == tenant_id,
            IndexRecord.collection_name == index.collection_name,
            IndexRecord.status == IndexStatus.INDEXED,
        )
        .group_by(IndexRecord.embedding_model, IndexRecord.embedding_dim)
    ).all()

    sql_indexed = int(status_counts.get(IndexStatus.INDEXED, 0))
    chroma_tenant = tenant_vector_count(index, tenant_id)
    result: dict[str, Any] = {
        "collection": index.collection_name,
        "index_version": index.index_version,
        "embedding_model": index.embedding_model,
        "embedding_models": [{"model": m, "dimensions": d, "vectors": n} for m, d, n in dims],
        "documents_by_status": docs,
        "sql_chunks": int(chunk_total or 0),
        "sql_index_records_by_status": status_counts,
        "sql_indexed_vectors": sql_indexed,
        "served_vectors": int(served or 0),
        "chroma_vectors": chroma_tenant,
        "consistent": sql_indexed == chroma_tenant,
        "documents_metadata_stale": stale_metadata_documents(session, tenant_id),
    }
    if include_global:
        result["chroma_vectors_all_tenants"] = index.count()
    if verify:
        sql_ids = set(session.scalars(
            select(IndexRecord.chunk_id).where(
                IndexRecord.tenant_id == tenant_id,
                IndexRecord.collection_name == index.collection_name,
                IndexRecord.status == IndexStatus.INDEXED,
            )
        ))
        chroma_ids = index.ids_where({"tenant_id": tenant_id})
        missing, orphaned = sorted(sql_ids - chroma_ids), sorted(chroma_ids - sql_ids)
        result.update(
            missing_in_chroma=missing[:100], missing_in_chroma_count=len(missing),
            orphaned_in_chroma=orphaned[:100], orphaned_in_chroma_count=len(orphaned),
            consistent=not missing and not orphaned,
        )
    return result
