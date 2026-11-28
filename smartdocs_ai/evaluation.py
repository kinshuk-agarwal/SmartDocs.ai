"""Retrieval evaluation: run a dataset (smartdocs_ai.eval_dataset) through the existing dense
retrieval and persist per-query and aggregate metrics (smartdocs_ai.eval_metrics).

What is measured is ``rag_pipeline.retrieve`` itself - the configured embedding model, the vector
index, tenant filtering and document authorization, unchanged - at depth 10. No answer is
generated and nothing is written to the query history: evaluation is separate from /ask.

Corpus-mode datasets bring their own documents. They are loaded into a dedicated evaluation tenant
per (workspace, dataset) - a tenant without members, so nobody can browse it - and retrieval is
restricted to exactly those documents. Live-mode datasets run in the caller's workspace with the
caller's document access, exactly like /ask.
"""
from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, replace
from statistics import fmean
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .access import DocumentAccess, Principal
from .chunking import chunking_strategy
from .config import Settings
from .db import ensure_tenant
from .db.base import utcnow
from .db.models import (
    Chunk, Document, DocumentStatus, DocumentVersion, EvaluationQueryResult, EvaluationRun, EvaluationStatus,
    IndexRecord, IndexStatus, Tenant, VersionStatus,
)
from .embedding import EmbeddingService
from .errors import AppError, NotFoundError
from .eval_dataset import (
    DatasetError, EvalQuery, LoadedDataset, dataset_directory, discover_datasets, load_dataset, normalize_text,
)
from .eval_metrics import CUTOFFS, MAX_K, aggregate, ranking_metrics
from .ingestion import IncomingFile, IngestionService
from .rag_pipeline import retrieve
from .vector_store import VectorIndex

logger = logging.getLogger(__name__)

RETRIEVAL_DEPTH = MAX_K  # every metric is computed from the top 10
SNAPSHOT_CHARS = 700  # chunk text kept per retrieved passage, so old runs stay readable


class EvaluationError(AppError):
    status_code = 409


def corpus_tenant_id(owner_tenant_id: str, dataset_name: str) -> str:
    """The hidden tenant holding a dataset's corpus for one workspace (32 characters, like IDs)."""
    return "ev" + hashlib.sha256(f"{owner_tenant_id}\x00{dataset_name}".encode()).hexdigest()[:30]


def retrieval_config(settings: Settings, index: VectorIndex) -> dict[str, Any]:
    return {
        "strategy": settings.retrieval_strategy,  # "adaptive": routed per query (see each passage's ranks)
        "depth": RETRIEVAL_DEPTH,
        "cutoffs": list(CUTOFFS),
        "collection": index.collection_name,
        "chunking_strategy": chunking_strategy(settings),
        "chunking_mode": settings.chunking_mode,
        "embeddings_provider": settings.embeddings_provider,
    }


def get_dataset(settings: Settings, name: str) -> LoadedDataset:
    directory = dataset_directory(settings.eval_datasets_dir, name)
    if not (directory / "dataset.json").is_file():
        raise NotFoundError(f"Evaluation dataset {name!r} not found", code="dataset_not_found")
    try:
        return load_dataset(directory)
    except DatasetError as exc:
        raise AppError(str(exc), status_code=422, code="dataset_invalid") from exc


def list_datasets(settings: Settings) -> list[dict[str, Any]]:
    out = []
    for name, ds, error in discover_datasets(settings.eval_datasets_dir):
        if ds is None:
            out.append({"name": name, "valid": False, "error": error})
            continue
        categories: dict[str, int] = {}
        for q in ds.spec.queries:
            categories[q.category] = categories.get(q.category, 0) + 1
        out.append({
            "name": name, "valid": True, "error": None, "version": ds.spec.version, "purpose": ds.spec.purpose,
            "description": ds.spec.description, "mode": ds.mode, "query_count": len(ds.spec.queries),
            "categories": categories, "corpus_documents": len(ds.spec.corpus or []),
            "labels_verified": ds.labels_verified, "unverified_queries": ds.unverified_count, "sha256": ds.sha256,
        })
    return out


# ----------------------------------------------------------------------------------------- corpus


def _version_ready(session: Session, version: DocumentVersion, settings: Settings, index: VectorIndex) -> bool:
    """Indexed with the current chunking strategy and present in the active collection."""
    if version.status != VersionStatus.INDEXED or version.chunking_strategy != chunking_strategy(settings):
        return False
    chunks = session.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_version_id == version.id))
    indexed = session.scalar(select(func.count()).select_from(IndexRecord).where(
        IndexRecord.document_version_id == version.id, IndexRecord.collection_name == index.collection_name,
        IndexRecord.status == IndexStatus.INDEXED))
    return bool(chunks) and chunks == indexed


def prepare_corpus(session: Session, settings: Settings, index: VectorIndex, embedder: EmbeddingService,
                   ds: LoadedDataset, owner_tenant_id: str) -> tuple[str, dict[str, Document]]:
    """Make the dataset's corpus present, indexed and current in its evaluation tenant; returns the
    tenant and corpus key -> document. Idempotent: unchanged, current documents are left alone;
    a changed file becomes a new version; a stale chunking strategy or collection is re-indexed.
    Indexing runs here, in this process (the corpus is small and the caller waits for the run)."""
    tenant_id = corpus_tenant_id(owner_tenant_id, ds.spec.name)
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        ensure_tenant(session, tenant_id, seed_templates=(), seed_document_types=False)
        tenant = session.get(Tenant, tenant_id)
        tenant.name = f"Evaluation corpus: {ds.spec.name} ({owner_tenant_id})"[:255]
        session.commit()
    inline = replace(settings, ingestion_mode="inline")
    service = IngestionService(session, inline, index, embedder, actor="evaluation", tenant_id=tenant_id)

    docs: dict[str, Document] = {}
    for entry, filename, content in ds.corpus_files():
        doc = session.scalar(select(Document).where(Document.tenant_id == tenant_id, Document.active_key == filename))
        version = session.get(DocumentVersion, doc.current_version_id) if doc and doc.current_version_id else None
        if version is None or version.content_hash != entry.sha256 or doc.status == DocumentStatus.FAILED:
            service.upload([IncomingFile(original_name=filename, safe_name=filename, content=content)])
        elif not _version_ready(session, version, settings, index):
            service.reindex_document(doc.id)
        session.expire_all()
        doc = session.scalar(select(Document).where(Document.tenant_id == tenant_id, Document.active_key == filename))
        version = session.get(DocumentVersion, doc.current_version_id) if doc and doc.current_version_id else None
        if version is None or version.content_hash != entry.sha256 or not _version_ready(session, version, settings, index):
            detail = (version.error if version is not None else None) or "it could not be indexed"
            raise EvaluationError(f"Corpus document {filename} is not available for evaluation: {detail}",
                                  code="corpus_not_indexed")
        docs[entry.key] = doc
    return tenant_id, docs


# ----------------------------------------------------------------------------------------- labels


@dataclass
class _ResolvedQuery:
    query: EvalQuery
    grades: dict[str, int]  # judgment key -> grade
    targets: dict[str, tuple[set[str], str]]  # judgment key -> (document ids, normalized quote)
    expected: list[dict[str, Any]]
    problems: list[str]


class _ChunkTexts:
    """Normalized texts of the current version's chunks, per document (cached for one run)."""

    def __init__(self, session: Session):
        self.session = session
        self._cache: dict[str, dict[str, str]] = {}

    def of(self, document_id: str) -> dict[str, str]:
        if document_id not in self._cache:
            rows = self.session.execute(
                select(Chunk.id, Chunk.text).join(Document, Document.id == Chunk.document_id)
                .where(Chunk.document_id == document_id, Chunk.document_version_id == Document.current_version_id)
            ).all()
            self._cache[document_id] = {cid: normalize_text(text) for cid, text in rows}
        return self._cache[document_id]


def _resolve(query: EvalQuery, documents: dict[str, set[str]], texts: _ChunkTexts) -> _ResolvedQuery:
    """Map each judgment to its document(s) and check its quote occurs in a chunk there. A label that
    cannot be found is a dataset problem, reported as such - never scored as a retrieval miss."""
    grades, targets, expected, problems = {}, {}, [], []
    for i, j in enumerate(query.relevant):
        key = query.judgment_key(i)
        doc_ids = documents.get(j.document, set())
        quote = normalize_text(j.quote)
        matching = sorted(cid for d in doc_ids for cid, text in texts.of(d).items() if quote in text)
        if not doc_ids:
            problems.append(f"document {j.document!r} is not available")
        elif not matching:
            problems.append(f"quote not found within a single chunk of {j.document!r}: {j.quote[:80]!r}")
        grades[key] = j.grade
        targets[key] = (doc_ids, quote)
        expected.append({"key": key, "document": j.document, "quote": j.quote, "grade": j.grade, "note": j.note,
                         "matching_chunk_ids": matching, "found_at_rank": None})
    return _ResolvedQuery(query, grades, targets, expected, problems)


# ----------------------------------------------------------------------------------------- run


def _summary(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"n": 0, "min": None, "mean": None, "max": None}
    return {"n": len(values), "min": min(values), "mean": fmean(values), "max": max(values)}


def _aggregate_run(results: list[EvaluationQueryResult]) -> dict[str, Any]:
    scored = [r for r in results if r.status == "scored"]
    by_category: dict[str, Any] = {}
    for category in sorted({r.category for r in scored}):
        rows = [r.metrics for r in scored if r.category == category]
        by_category[category] = {"queries": len(rows), "metrics": aggregate(rows)}
    unanswerable = [r for r in results if r.status == "unanswerable"]
    return {
        "overall": aggregate([r.metrics for r in scored]),
        "by_category": by_category,
        # Dense retrieval always returns its k nearest chunks; whether the top distance separates
        # unanswerable from answerable questions shows if a distance threshold could abstain.
        "unanswerable": {
            "queries": len(unanswerable),
            "returned_results": sum(1 for r in unanswerable if r.retrieved),
            "top_distance": _summary([r.top_distance for r in unanswerable if r.top_distance is not None]),
        },
        "answerable_top_distance": _summary([r.top_distance for r in scored if r.top_distance is not None]),
        "missed_queries": sorted(r.query_id for r in scored if r.first_relevant_rank is None),
    }


def run_evaluation(
    session: Session, settings: Settings, index: VectorIndex, embedder: EmbeddingService, ds: LoadedDataset, *,
    principal: Principal | None, access: DocumentAccess | None, owner_tenant_id: str, actor: str,
    allow_unverified: bool = False,
) -> EvaluationRun:
    """Run every query of ``ds`` and persist the run. ``principal``/``access`` decide what a live-mode
    run may retrieve (None = unrestricted, e.g. the CLI). Unverified labels are refused unless
    ``allow_unverified``; such a run is recorded with ``labels_verified = False``."""
    if not ds.labels_verified and not allow_unverified:
        raise EvaluationError(
            f"Dataset {ds.spec.name} has {ds.unverified_count} quer{'y' if ds.unverified_count == 1 else 'ies'} whose "
            f"relevance labels are not verified; verify them, or run with allow_unverified for a preliminary run",
            code="labels_unverified")
    if embedder.model_name != index.embedding_model:
        raise EvaluationError("The embedding model does not match the vector index", code="model_mismatch")
    run = EvaluationRun(
        tenant_id=owner_tenant_id, triggered_by_user_id=principal.user_id if principal else None, actor=actor,
        status=EvaluationStatus.RUNNING, dataset_name=ds.spec.name, dataset_version=ds.spec.version,
        dataset_sha256=ds.sha256, dataset_purpose=ds.spec.purpose, labels_verified=ds.labels_verified, mode=ds.mode,
        embedding_model=embedder.model_name, index_version=index.index_version, collection_name=index.collection_name,
        retrieval_config=retrieval_config(settings, index), query_count=len(ds.spec.queries), started_at=utcnow(),
    )
    session.add(run)
    session.commit()
    t_run = time.perf_counter()
    try:
        _execute(session, settings, index, embedder, ds, run, access, owner_tenant_id)
    except Exception as exc:
        session.rollback()
        run = session.get(EvaluationRun, run.id)
        run.status = EvaluationStatus.FAILED
        run.error = exc.message if isinstance(exc, AppError) else "The evaluation failed unexpectedly"
        if not isinstance(exc, AppError):
            logger.exception("Evaluation run %s failed", run.id)
        run.finished_at, run.duration_ms = utcnow(), int((time.perf_counter() - t_run) * 1000)
        session.commit()
        raise
    run.status = EvaluationStatus.SUCCEEDED
    run.finished_at, run.duration_ms = utcnow(), int((time.perf_counter() - t_run) * 1000)
    session.commit()
    return run


def _execute(session: Session, settings: Settings, index: VectorIndex, embedder: EmbeddingService,
             ds: LoadedDataset, run: EvaluationRun, access: DocumentAccess | None, owner_tenant_id: str) -> None:
    if ds.mode == "corpus":
        tenant_id, corpus = prepare_corpus(session, settings, index, embedder, ds, owner_tenant_id)
        run.corpus_tenant_id = tenant_id
        documents = {key: {doc.id} for key, doc in corpus.items()}
        scope: list[str] | None = sorted(doc.id for doc in corpus.values())
        condition = None
        key_of = {doc.id: key for key, doc in corpus.items()}
    else:
        tenant_id = owner_tenant_id
        restricted = access is not None and not access.unrestricted
        names = {j.document for q in ds.spec.queries for j in q.relevant}
        rows = session.execute(select(Document.id, Document.filename).where(
            Document.tenant_id == tenant_id, Document.filename.in_(names), Document.status != DocumentStatus.DELETED,
            *([access.condition()] if restricted else []),
        )).all()
        documents = {}
        for doc_id, filename in rows:
            documents.setdefault(filename, set()).add(doc_id)
        scope = sorted(access.all_accessible_ids() or set()) if restricted else None
        condition = access.condition() if restricted else None
        key_of = {}

    texts = _ChunkTexts(session)
    results: list[EvaluationQueryResult] = []
    for position, query in enumerate(ds.spec.queries):
        resolved = _resolve(query, documents, texts)
        t0 = time.perf_counter()
        trace: dict[str, Any] = {}
        hits = retrieve(session, index, embedder, query.query, RETRIEVAL_DEPTH, tenant_id, scope, condition,
                        trace, strategy=settings.retrieval_strategy)
        latency = int((time.perf_counter() - t0) * 1000)

        retrieved, ranked_keys = [], []
        for rank, hit in enumerate(hits, start=1):
            text = normalize_text(hit.chunk.text)
            keys = {k for k, (doc_ids, quote) in resolved.targets.items() if hit.document.id in doc_ids and quote in text}
            ranked_keys.append(keys)
            for e in resolved.expected:
                if e["key"] in keys and e["found_at_rank"] is None:
                    e["found_at_rank"] = rank
            retrieved.append({
                "rank": rank, "chunk_id": hit.chunk.id, "document_id": hit.document.id,
                "document": key_of.get(hit.document.id, hit.document.filename), "filename": hit.document.filename,
                "page": hit.chunk.page, "section_title": hit.chunk.section_title, "distance": hit.distance,
                "grade": max((resolved.grades[k] for k in keys), default=0), "judgments": sorted(keys),
                "text": hit.chunk.text[:SNAPSHOT_CHARS], "truncated": len(hit.chunk.text) > SNAPSHOT_CHARS,
                "retrieval": {**hit.retrieval, "route_reason": trace.get("route", {}).get("reason")},
            })

        if resolved.problems:
            status, metrics, first = "invalid_labels", {}, None
        else:
            m = ranking_metrics(ranked_keys, resolved.grades)
            status = "unanswerable" if not resolved.grades else "scored"
            metrics, first = m.as_dict(), m.first_relevant_rank
        result = EvaluationQueryResult(
            run_id=run.id, tenant_id=owner_tenant_id, position=position, query_id=query.id, category=query.category,
            query=query.query, status=status, error="; ".join(resolved.problems) or None, expected=resolved.expected,
            retrieved=retrieved, metrics=metrics, first_relevant_rank=first,
            top_distance=hits[0].distance if hits else None, latency_ms=latency,
        )
        session.add(result)
        results.append(result)

    run.scored_query_count = sum(r.status == "scored" for r in results)
    run.invalid_query_count = sum(r.status == "invalid_labels" for r in results)
    run.metrics = _aggregate_run(results)
    session.flush()


# ----------------------------------------------------------------------------------------- reads


def list_runs(session: Session, tenant_id: str, limit: int, offset: int) -> tuple[list[EvaluationRun], int]:
    where = EvaluationRun.tenant_id == tenant_id
    total = session.scalar(select(func.count()).select_from(EvaluationRun).where(where)) or 0
    runs = session.scalars(select(EvaluationRun).where(where).order_by(EvaluationRun.started_at.desc())
                           .limit(limit).offset(offset)).all()
    return list(runs), total


def get_run(session: Session, tenant_id: str, run_id: str) -> EvaluationRun:
    run = session.get(EvaluationRun, run_id)
    if run is None or run.tenant_id != tenant_id:
        raise NotFoundError("Evaluation run not found", code="evaluation_not_found")
    return run


__all__ = ["EvaluationError", "corpus_tenant_id", "get_dataset", "get_run", "list_datasets",
           "list_runs", "prepare_corpus", "retrieval_config", "run_evaluation"]
