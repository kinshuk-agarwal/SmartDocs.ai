"""Parsing, chunking and question answering.

Question answering is an explicit two-step pipeline - retrieve, then generate.
Retrieval asks Chroma for nearest chunk IDs and then hydrates them from SQL,
keeping only chunks whose document is live, whose version is current and whose
vector is recorded as indexed. SQL therefore has the final say over what can be
cited, even if Chroma holds a stale vector.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from langchain_community.document_loaders import CSVLoader, PyPDFLoader, TextLoader
from langchain_core.documents import Document as LCDocument
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from .chunking import (  # noqa: F401  (re-exported: existing imports use rag_pipeline)
    CHUNK_ID_NAMESPACE,
    ChunkingResult,
    ChunkSpec,
    build_chunks,
    chunk_pages,
    chunking_strategy,
    stable_chunk_id,
    text_hash,
)
from .db.models import (
    Chunk,
    Document,
    DocumentDomain,
    DocumentStatus,
    DocumentVersion,
    IndexRecord,
    IndexStatus,
    ParentChunk,
    VersionStatus,
)
from .embedding import EmbeddingService
from .errors import EmbeddingProviderError, LLMError, UploadError, VectorIndexError
from .vector_store import VectorIndex

logger = logging.getLogger(__name__)

NO_CONTEXT_ANSWER = "I couldn't find any relevant information in the uploaded documents."

SYSTEM_PROMPT = (
    "You are SmartDocs AI. Answer the user's question using only the numbered document "
    "excerpts they provide. The excerpts are passages retrieved from the user's documents.\n"
    "- To summarize or describe a document, write a short summary of what the excerpts say about it.\n"
    "- If the excerpts do not contain the information the question asks for, say that you don't know.\n"
    "- Do not invent facts.\n"
    "- Cite your sources: end every sentence or bullet point that uses an excerpt with that "
    "excerpt's number in square brackets, e.g. [1] or [2][3]. Only cite excerpts that support the statement."
)

ANSWER_INSTRUCTION = (
    "Answer using the excerpts above. End every sentence or bullet point with the number of the "
    "excerpt it comes from in square brackets, e.g. [1]."
)

# "[1]", "[1, 3]" and "[1][3]" style citations in a model answer.
_CITATION_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def cited_ranks(answer: str, source_count: int) -> list[int]:
    """Excerpt numbers the answer actually cites, in order of first citation. Numbers that do not
    match a retrieved excerpt are ignored; this reports the model's citations, it never adds any."""
    seen: list[int] = []
    for match in _CITATION_RE.finditer(answer):
        for part in match.group(1).split(","):
            n = int(part)
            if 1 <= n <= source_count and n not in seen:
                seen.append(n)
    return seen


# --------------------------------------------------------------------------- parsing


@dataclass
class ParsedFile:
    pages: list[LCDocument]
    page_count: int | None  # PDFs only; text/markdown/CSV have no page concept
    char_count: int


def parse_file(path: Path, display_name: str) -> ParsedFile:
    ext = path.suffix.lower()
    if ext == ".pdf":
        loader = PyPDFLoader(str(path))
    elif ext == ".csv":
        loader = CSVLoader(str(path), encoding="utf-8-sig")
    else:
        loader = TextLoader(str(path), encoding="utf-8-sig")
    try:
        docs = loader.load()
    except Exception as exc:  # loaders raise a wide variety of parser errors
        logger.warning("Failed to parse %s: %s", path.name, exc)
        raise UploadError(f"Could not read {display_name}: the file appears to be corrupt", code="parse_failed") from exc
    return ParsedFile(
        pages=docs,
        page_count=len(docs) if ext == ".pdf" else None,
        char_count=sum(len(d.page_content) for d in docs),
    )


# --------------------------------------------------------------------------- chunking
# Chunking lives in smartdocs_ai.chunking; re-exported here for existing imports.


# --------------------------------------------------------------------------- answering


@dataclass
class AnswerResult:
    answer: str
    citations: list[int] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    source_documents: list[dict[str, Any]] = field(default_factory=list)
    retrieved: list["RetrievedChunk"] = field(default_factory=list)  # every authorized hit, best first


@dataclass
class RetrievedChunk:
    chunk: Chunk
    document: Document
    version: DocumentVersion
    index_record: IndexRecord
    distance: float
    domain_ids: list[str] = field(default_factory=list)  # from SQL at query time, never from Chroma

    def metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "source": self.document.filename,
            "original_filename": self.version.original_filename,
            "file_type": self.document.file_type,
            "document_id": self.document.id,
            "document_version_id": self.version.id,
            "version_number": self.version.version_number,
            "chunk_id": self.chunk.id,
            "chunk_index": self.chunk.chunk_index,
            "chunk_level": self.chunk.chunk_level,
            "parent_chunk_id": self.chunk.parent_chunk_id,
            "section_title": self.chunk.section_title,
            "start_index": self.chunk.start_index,
            "end_index": self.chunk.end_index,
            "page": self.chunk.page,
            "page_end": self.chunk.page_end if self.chunk.page_end != self.chunk.page else None,
            "total_pages": self.version.page_count,
            "row": self.chunk.row,
            "tenant_id": self.chunk.tenant_id,
            "index_version": self.index_record.index_version,
            "embedding_model": self.index_record.embedding_model,
            "document_type_id": self.document.document_type_id,
            "external_id": self.document.external_id,
            "domain_ids": self.domain_ids or None,
        }
        return {k: v for k, v in meta.items() if v is not None}




def retrieve(
    session: Session, index: VectorIndex, embedder: EmbeddingService, query: str, k: int, tenant_id: str,
    document_ids: Sequence[str] | None = None, access_condition: ColumnElement[bool] | None = None,
    trace: dict[str, Any] | None = None,
) -> list[RetrievedChunk]:
    """Nearest child chunks the caller may read.

    Authorization is applied twice: ``document_ids`` (the caller's readable documents, or a narrower
    scope) pre-filters the vector search, and ``access_condition`` is enforced again when hits are
    hydrated from SQL, so a stale or mis-filtered vector can never surface a forbidden chunk.
    An empty ``document_ids`` means "nothing is readable" and returns no hits without searching.
    """
    trace = trace if trace is not None else {}
    if document_ids is not None and len(document_ids) == 0:
        trace.update(retrieved=0, authorized=0)
        return []
    t0 = time.perf_counter()
    try:
        query_vector = embedder.embed_query(query)
    except Exception as exc:
        logger.exception("Query embedding failed")
        raise EmbeddingProviderError("Embedding provider error: the query could not be embedded") from exc
    t1 = time.perf_counter()
    try:
        hits = index.query(query_vector, k=k, tenant_id=tenant_id, document_ids=document_ids)
    except Exception as exc:
        logger.exception("Vector index query failed")
        raise VectorIndexError("Vector index query failed") from exc
    t2 = time.perf_counter()
    trace.update(embed_ms=_ms(t0, t1), search_ms=_ms(t1, t2), retrieved=len(hits))
    if not hits:
        trace["authorized"] = 0
        return []
    conditions = [
        Chunk.id.in_([h.chunk_id for h in hits]),
        Chunk.tenant_id == tenant_id,
        Document.tenant_id == tenant_id,
        Document.status != DocumentStatus.DELETED,
        Document.current_version_id == Chunk.document_version_id,
        DocumentVersion.status == VersionStatus.INDEXED,
        IndexRecord.collection_name == index.collection_name,
        IndexRecord.status == IndexStatus.INDEXED,
    ]
    if access_condition is not None:
        conditions.append(access_condition)
    rows = session.execute(
        select(Chunk, Document, DocumentVersion, IndexRecord)
        .join(Document, Document.id == Chunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
        .join(IndexRecord, IndexRecord.chunk_id == Chunk.id)
        .where(*conditions)
    ).all()
    by_id = {r[0].id: r for r in rows}
    dropped = [h.chunk_id for h in hits if h.chunk_id not in by_id]
    if dropped:
        logger.info("Ignoring %d vector hits that are stale or not readable by the caller", len(dropped))
    domains: dict[str, list[str]] = {}
    for doc_id, domain_id in session.execute(
        select(DocumentDomain.document_id, DocumentDomain.domain_id)
        .where(DocumentDomain.document_id.in_({r[1].id for r in rows}))
        .order_by(DocumentDomain.document_id, DocumentDomain.role, DocumentDomain.created_at)
    ):
        domains.setdefault(doc_id, []).append(domain_id)
    trace.update(authorized=len(by_id), hydrate_ms=_ms(t2, time.perf_counter()))
    return [
        RetrievedChunk(*by_id[h.chunk_id], distance=h.distance, domain_ids=domains.get(by_id[h.chunk_id][1].id, []))
        for h in hits if h.chunk_id in by_id
    ]


def _ms(a: float, b: float) -> int:
    return int((b - a) * 1000)


# --------------------------------------------------------------------------- answer context


@dataclass
class Excerpt:
    """One numbered block of context given to the model: a retrieved passage, expanded to its
    section (``parent``), to neighbouring passages (``window``) or kept as is (``child``)."""

    text: str
    context: str
    chunks: list[RetrievedChunk]

    @property
    def best(self) -> RetrievedChunk:
        return self.chunks[0]


def build_excerpts(
    session: Session, chunks: list[RetrievedChunk], mode: str = "parent", max_parent_tokens: int = 1000,
) -> list[Excerpt]:
    """Small-to-big expansion. Passages that share a parent become one excerpt. A parent is used
    whole when it is at most ``max_parent_tokens`` tokens, otherwise the matched passages plus
    their immediate neighbours. Expansion never leaves the retrieved passage's own (already
    authorized) document version."""
    excerpts: list[Excerpt] = []
    by_parent: dict[str, Excerpt] = {}
    for rc in chunks:
        pid = rc.chunk.parent_chunk_id
        if mode != "parent" or not pid:
            excerpts.append(Excerpt(rc.chunk.text, "child", [rc]))
            continue
        if pid in by_parent:
            by_parent[pid].chunks.append(rc)
            continue
        parent = session.get(ParentChunk, pid)
        if (parent is None or parent.document_version_id != rc.chunk.document_version_id
                or parent.tenant_id != rc.chunk.tenant_id):
            excerpts.append(Excerpt(rc.chunk.text, "child", [rc]))
            continue
        excerpt = Excerpt(parent.text, "parent", [rc]) if parent.token_count <= max_parent_tokens \
            else Excerpt("", "window", [rc])
        by_parent[pid] = excerpt
        excerpts.append(excerpt)
    for excerpt in excerpts:
        if excerpt.context == "window":
            excerpt.text = _window_text(session, excerpt.chunks)
    return excerpts


def _window_text(session: Session, matched: list[RetrievedChunk]) -> str:
    """Matched passages and their direct neighbours within the same parent, in document order."""
    first = matched[0].chunk
    positions: set[int] = set()
    for rc in matched:
        p = rc.chunk.position_in_parent or 0
        positions.update({p - 1, p, p + 1})
    rows = list(session.scalars(
        select(Chunk).where(
            Chunk.parent_chunk_id == first.parent_chunk_id,
            Chunk.document_version_id == first.document_version_id,
            Chunk.position_in_parent.in_(sorted(positions)),
        ).order_by(Chunk.position_in_parent)
    ))
    return "\n\n".join(c.text for c in rows) or first.text


def _format_context(excerpts: list[Excerpt]) -> str:
    blocks = []
    for rank, ex in enumerate(excerpts, start=1):
        rc = ex.best
        location = rc.document.filename
        if rc.chunk.section_title:
            location += f", section \"{rc.chunk.section_title}\""
        if rc.chunk.page is not None:
            location += f", page {rc.chunk.page}"
        if rc.chunk.row is not None:
            location += f", row {rc.chunk.row}"
        blocks.append(f"[{rank}] (source: {location})\n{ex.text}")
    return "\n\n".join(blocks)


def _source(rank: int, ex: Excerpt) -> dict[str, Any]:
    meta = ex.best.metadata()
    meta["context"] = ex.context
    meta["matched_chunk_ids"] = [rc.chunk.id for rc in ex.chunks]
    return {"rank": rank, "content": ex.text, "distance": round(min(rc.distance for rc in ex.chunks), 6),
            "metadata": meta}


def answer_question(
    *,
    session: Session,
    index: VectorIndex,
    embedder: EmbeddingService,
    llm: BaseChatModel,
    query: str,
    k: int,
    tenant_id: str,
    document_ids: Sequence[str] | None = None,
    access_condition: ColumnElement[bool] | None = None,
    answer_context: str = "parent",
    parent_context_max_tokens: int = 1000,
    trace: dict[str, Any] | None = None,
) -> AnswerResult:
    trace = trace if trace is not None else {}
    chunks = retrieve(session, index, embedder, query, k, tenant_id, document_ids, access_condition, trace)
    if not chunks:
        trace["excerpts"] = 0
        return AnswerResult(answer=NO_CONTEXT_ANSWER)
    t0 = time.perf_counter()
    excerpts = build_excerpts(session, chunks, answer_context, parent_context_max_tokens)
    trace.update(expand_ms=_ms(t0, time.perf_counter()), excerpts=len(excerpts), answer_context=answer_context)

    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=f"Document excerpts:\n\n{_format_context(excerpts)}\n\nQuestion: {query}\n\n{ANSWER_INSTRUCTION}"),
    ]
    t1 = time.perf_counter()
    try:
        response = llm.invoke(messages)
    except Exception as exc:
        logger.exception("LLM invocation failed")
        raise LLMError("LLM provider error: the language model failed to generate an answer") from exc
    trace["generate_ms"] = _ms(t1, time.perf_counter())

    content = response.content if isinstance(response.content, str) else str(response.content)
    answer = content.strip()
    return AnswerResult(
        answer=answer,
        citations=cited_ranks(answer, len(excerpts)),
        sources=[ex.best.document.filename for ex in excerpts],
        source_documents=[_source(rank, ex) for rank, ex in enumerate(excerpts, start=1)],
        retrieved=chunks,
    )
