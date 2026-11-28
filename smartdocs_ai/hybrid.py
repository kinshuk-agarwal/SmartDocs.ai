"""Adaptive hybrid retrieval: a rule-based query router, an in-process BM25 index and reciprocal
rank fusion. No model calls, no external search service.

- ``route_query`` decides per query: ``keyword`` (BM25) for exact terms, identifiers and codes;
  ``semantic`` (dense) for conceptual natural-language questions; ``hybrid`` (both, fused with RRF)
  for questions that mix the two, complex questions, and whenever the signals are inconclusive.
- ``Bm25Cache`` keeps one BM25 index per (tenant, collection) built from the chunks retrieval may
  serve. It holds only plain IDs and term statistics (never ORM objects) and is rebuilt when a
  cheap SQL signature of the served chunks changes (uploads, re-indexing, deletions).
- Authorization is not decided here: candidates are pre-filtered to the caller's document scope
  and then hydrated by ``rag_pipeline.retrieve`` under the same SQL conditions as dense hits.
"""
from __future__ import annotations

import math
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.models import Chunk, Document, DocumentStatus, IndexRecord, IndexStatus

Strategy = Literal["keyword", "semantic", "hybrid"]
STRATEGIES = ("adaptive", "semantic", "keyword", "hybrid")  # RETRIEVAL_STRATEGY values

RRF_K = 60  # the usual constant from Cormack et al. (2009)
BM25_K1, BM25_B = 1.2, 0.75

STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because been before being below between both
but by can could did do does doing down during each few for from further had has have having he her here hers
him his how i if in into is it its itself just me more most my no nor not now of off on once only or other our
ours out over own same she should so some such than that the their theirs them then there these they this those
through to too under until up very was we were what when where which while who whom why will with would you your
yours tell me please give show explain describe
""".split())

# Words that make a query a natural-language question or request.
QUESTION_WORDS = frozenset("""
what why how when where which who whom whose explain describe compare summarize summarise difference differences
should could would can does do is are was were tell list overview meaning mean purpose
""".split())
COMPLEX_MARKERS = re.compile(r"\b(compare|comparison|versus|vs\.?|difference between|differences between|"
                             r"pros and cons|trade-?offs?|relationship between|both|"
                             # two questions in one: "how long ..., and in which region ..."
                             r"(?:and|or|but)\s+(?:\w+\s+)?(?:which|what|where|when|who|why|how))\b", re.I)

_TERM = re.compile(r"[^\W_]+(?:[-_./:][^\W_]+)*")
_SPLIT = re.compile(r"[-_./:]")
_QUOTED = re.compile(r"\"([^\"]{2,})\"|“([^”]{2,})”")
_FILE = re.compile(r"\b[\w-]+\.(?:pdf|md|txt|csv|docx?|xlsx?|json|ya?ml|py|ts|js)\b", re.I)


def tokenize(text: str) -> list[str]:
    """BM25 terms: case-folded word pieces without stopwords, plus each compound identifier whole
    (``ADR-014`` -> ``adr``, ``014``, ``adr-014``) so exact identifiers outrank partial matches."""
    out: list[str] = []
    for match in _TERM.finditer(text.casefold()):
        whole = match.group()
        parts = [p for p in _SPLIT.split(whole) if p]
        out.extend(p for p in parts if p not in STOPWORDS)
        if len(parts) > 1:
            out.append(whole)
    return out


# ------------------------------------------------------------------------------------- routing


def _is_identifier(raw: str) -> bool:
    """Codes and technical terms: AD102, SEV1, sha256, ADR-014, 800-184, v2.1, max_top_k, getUser, NIST."""
    letters = any(c.isalpha() for c in raw)
    digits = any(c.isdigit() for c in raw)
    if letters and digits:
        return True
    if re.search(r"[-_./:]", raw) and (digits or raw.isupper() or "_" in raw):
        return True
    if len(raw) >= 2 and raw.isupper() and raw.isalpha():
        return True
    return bool(re.search(r"[a-z][A-Z]", raw))  # camelCase


@dataclass(frozen=True)
class RouteDecision:
    strategy: Strategy
    reason: str
    signals: dict[str, Any] = field(default_factory=dict)


def route_query(query: str) -> RouteDecision:
    """Pick a retrieval strategy from the query's surface features. Deterministic and cheap."""
    text = query.strip()
    raw_terms = [m.group() for m in _TERM.finditer(text)]
    identifiers = sorted({t for t in raw_terms if _is_identifier(t)} | {m.group() for m in _FILE.finditer(text)})
    quoted = [a or b for a, b in _QUOTED.findall(text)]
    words = [t.casefold() for t in raw_terms]
    content = [w for w in words if w not in STOPWORDS and w not in QUESTION_WORDS]
    question = text.endswith("?") or bool(words and words[0] in QUESTION_WORDS) or \
        any(w in QUESTION_WORDS - {"is", "are", "was", "were", "do", "does", "can", "should", "could", "would"} for w in words)
    complex_ = bool(COMPLEX_MARKERS.search(text)) or text.count("?") > 1 or len(content) >= 14
    signals = {"identifiers": identifiers, "quoted": quoted, "question": question, "complex": complex_,
               "content_terms": len(content)}

    def decide(strategy: Strategy, reason: str) -> RouteDecision:
        return RouteDecision(strategy, reason, signals)

    exact = bool(identifiers or quoted)
    if exact and not question and len(content) <= 3:
        return decide("keyword", "exact terms or identifiers only")
    if quoted and _QUOTED.sub("", text).strip(" ?.!,") == "":
        return decide("keyword", "a quoted phrase only")
    if exact:
        return decide("hybrid", "identifiers or exact terms inside a natural-language question")
    if complex_:
        return decide("hybrid", "complex or comparative question")
    if question and len(content) >= 2:
        return decide("semantic", "conceptual natural-language question")
    function_words = sum(1 for w in words if w in STOPWORDS)
    if len(content) >= 6 and function_words >= 2:  # reads like a sentence, not a keyword list
        return decide("semantic", "descriptive natural-language query")
    return decide("hybrid", "inconclusive signals (plain keywords, no question)")


# ------------------------------------------------------------------------------------- BM25


class Bm25Index:
    """Okapi BM25 over a fixed set of chunks (chunk ID, document ID, text)."""

    def __init__(self, rows: Iterable[tuple[str, str, str]]):
        self.chunk_ids: list[str] = []
        self.document_ids: list[str] = []
        self.lengths: list[int] = []
        self.postings: dict[str, list[tuple[int, int]]] = {}
        for i, (chunk_id, document_id, text) in enumerate(rows):
            terms = Counter(tokenize(text))
            self.chunk_ids.append(chunk_id)
            self.document_ids.append(document_id)
            self.lengths.append(sum(terms.values()))
            for term, tf in terms.items():
                self.postings.setdefault(term, []).append((i, tf))
        n = len(self.chunk_ids)
        self.avg_length = (sum(self.lengths) / n) if n else 0.0
        # BM25+-style non-negative IDF (Lucene's variant): log(1 + (N - df + 0.5) / (df + 0.5)).
        self.idf = {t: math.log(1 + (n - len(p) + 0.5) / (len(p) + 0.5)) for t, p in self.postings.items()}

    def __len__(self) -> int:
        return len(self.chunk_ids)

    def search(self, query: str, k: int, document_ids: Sequence[str] | None = None) -> list[tuple[str, float]]:
        """Top ``k`` (chunk ID, score) with score > 0, restricted to ``document_ids`` when given."""
        allowed = set(document_ids) if document_ids is not None else None
        scores: dict[int, float] = {}
        for term in set(tokenize(query)):
            idf = self.idf.get(term)
            if idf is None:
                continue
            for i, tf in self.postings[term]:
                if allowed is not None and self.document_ids[i] not in allowed:
                    continue
                norm = BM25_K1 * (1 - BM25_B + BM25_B * self.lengths[i] / (self.avg_length or 1))
                scores[i] = scores.get(i, 0.0) + idf * tf * (BM25_K1 + 1) / (tf + norm)
        best = sorted(scores.items(), key=lambda kv: (-kv[1], self.chunk_ids[kv[0]]))[:k]
        return [(self.chunk_ids[i], s) for i, s in best if s > 0]


def _served(tenant_id: str, collection: str):
    """The chunks retrieval may serve (same rule as queries.served_chunk_ids)."""
    return (
        IndexRecord.tenant_id == tenant_id,
        IndexRecord.collection_name == collection,
        IndexRecord.status == IndexStatus.INDEXED,
        IndexRecord.document_version_id == Document.current_version_id,
        Document.status == DocumentStatus.INDEXED,
    )


class Bm25Cache:
    """One BM25 index per (tenant, collection), rebuilt when the served chunks change."""

    def __init__(self, max_entries: int = 16):
        self._entries: OrderedDict[tuple[str, str], tuple[tuple, Bm25Index]] = OrderedDict()
        self._lock = threading.Lock()
        self.max_entries = max_entries
        self.builds = 0

    @staticmethod
    def signature(session: Session, tenant_id: str, collection: str) -> tuple:
        row = session.execute(
            select(func.count(IndexRecord.chunk_id), func.max(IndexRecord.indexed_at), func.max(Document.updated_at))
            .join(Document, Document.id == IndexRecord.document_id)
            .where(*_served(tenant_id, collection))
        ).one()
        return tuple(str(v) for v in row)

    def get(self, session: Session, tenant_id: str, collection: str) -> Bm25Index:
        key = (tenant_id, collection)
        sig = self.signature(session, tenant_id, collection)
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] == sig:
                self._entries.move_to_end(key)
                return entry[1]
        rows = session.execute(
            select(Chunk.id, Chunk.document_id, Chunk.text, Chunk.section_title, Document.filename)
            .join(IndexRecord, IndexRecord.chunk_id == Chunk.id)
            .join(Document, Document.id == Chunk.document_id)
            .where(*_served(tenant_id, collection))
            .order_by(Chunk.id)
        ).all()
        # Section titles and file names carry identifiers (e.g. "Policy POL-DR-07") worth matching.
        index = Bm25Index((cid, did, f"{title or ''}\n{text}\n{filename}") for cid, did, text, title, filename in rows)
        with self._lock:
            self._entries[key] = (sig, index)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
            self.builds += 1
        return index

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


BM25_CACHE = Bm25Cache()


# ------------------------------------------------------------------------------------- fusion


def rrf_fuse(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Reciprocal rank fusion: score(d) = sum over rankings of 1 / (k + rank). Ties keep the order
    of first appearance (the first ranking's order wins)."""
    scores: dict[str, float] = {}
    order: dict[str, int] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            order.setdefault(item, len(order))
    return sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))
