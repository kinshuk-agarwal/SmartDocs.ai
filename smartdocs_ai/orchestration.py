"""Query orchestration: understand what kind of question was asked, then plan retrieval and the
answer for it. Deterministic (regular expressions and lexical rules); no model decides the intent.

Intents and their plans (all retrieval goes through ``rag_pipeline.retrieve`` /
``document_overview``, so tenant isolation and document authorization are unchanged):

- ``factual``: adaptive retrieval (Phase 4), concise answer.
- ``identifier``: adaptive retrieval with a deeper pool, passages containing the exact
  identifier first; refused when no accessible passage contains it.
- ``summary``: passages spread over the whole target document (one per section), expanded to
  section context; a topic summary ("summarize the retention schedule") retrieves more broadly.
- ``comparison`` / ``relationship``: the question and each side of it as sub-queries, fused
  with RRF and spread across documents, so every relevant document contributes evidence.
- ``ambiguous``: no retrieval; the answer asks for clarification, with options when possible.

Before the model is called, a deterministic evidence check refuses questions the retrieved
passages do not cover ("sufficient evidence was not found") instead of letting the model guess.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from .config import Settings
from .guard import REFUSALS, screen_query
from .conversation import (
    ALL_DOCS_RE, DOCS_RE, PRONOUN_RE, FollowUp, Turn, history_messages, resolve_follow_up, split_question, strip_format,
)
from .db.models import Document, DocumentStatus
from .embedding import EmbeddingService
from .errors import EmbeddingProviderError
from .hybrid import QUESTION_WORDS, STOPWORDS, route_query, rrf_fuse, tokenize
from .graph import GraphResult, graph_search, link_entities
from .db.models import GraphEntity
from .rag_pipeline import (
    ANSWER_INSTRUCTION, NO_CONTEXT_ANSWER, AnswerResult, RetrievedChunk, document_overview, generate_answer,
    hydrate_chunks, retrieve, servable_conditions,
)
from .vector_store import VectorIndex

Intent = Literal["factual", "identifier", "summary", "comparison", "relationship", "ambiguous", "blocked"]

INSUFFICIENT_EVIDENCE_ANSWER = (
    "I couldn't find sufficient evidence in the documents you can access to answer this question."
)
MAX_SUMMARY_DOCUMENTS = 4
MAX_ALL_DOCUMENTS = 8  # "summarize all the documents": the most recently updated ones, at most this many
MAX_CLARIFICATION_OPTIONS = 6

SUMMARY_RE = re.compile(
    r"\b(summari[sz]e|summary|summaries|overview|tl;?dr|gist|key (?:points|takeaways|findings)|"
    r"main (?:points|ideas|takeaways|findings))\b", re.I)
ABOUT_RE = re.compile(
    r"^\s*what(?:'s|\s+is|\s+are)\s+(?:this|that|the|these|those)\s+(?:document|file|paper|report|pdf|doc)s?\s+about\s*\??\s*$",
    re.I)
COMPARE_RE = re.compile(
    r"\b(compare|compared|comparison|comparing|versus|vs\.?|differ|differs|difference|differences|contrast|"
    r"distinguish|similarit(?:y|ies)|in common)\b", re.I)
RELATION_RE = re.compile(
    r"\b(relat(?:e|es|ed|ion|ions|ionship|ionships)\b(?:\s+(?:to|between|with))?|connect(?:s|ed|ion|ions)?|"
    r"link(?:s|ed)?\s+(?:to|between|with)|depend(?:s|ency|encies)?\s+on|impact(?:s|ed)?|affect(?:s|ed)?|"
    r"influenc(?:e|es|ed)|interact(?:s|ion|ions)?|lead(?:s)?\s+to|result(?:s)?\s+in)\b", re.I)
SIDE_PATTERNS = [re.compile(p, re.I) for p in (
    r"(?:difference|differences|similarities|relationship|relation|connection|link|links)\s+between\s+(?P<a>.+?)\s+and\s+(?P<b>.+)",
    r"(?:compare|comparing|contrast)\s+(?P<a>.+?)\s+(?:and|with|to|against|vs\.?|versus)\s+(?P<b>.+)",
    r"how\s+(?:does|do|did|is|are|can|could|would|might)\s+(?P<a>.+?)\s+(?:differ\s+from|compare\s+(?:to|with)|"
    r"relate\s+to|connect\s+(?:to|with)|depend\s+on|affect|impact|influence|interact\s+with|lead\s+to)\s+(?P<b>.+)",
    r"(?:impact|effect|effects|influence)\s+of\s+(?P<a>.+?)\s+on\s+(?P<b>.+)",
    r"(?P<a>.+?)\s+(?:vs\.?|versus)\s+(?P<b>.+)",
)]
# Words that carry no subject on their own: a question made only of these cannot be searched.
VAGUE = frozenset("""
it this that these those they them its their more other others one ones thing things stuff above previous
same else something anything everything both either all each two three former latter
""".split())
GENERIC = frozenset("""
summarize summarise summary summaries overview compare comparison comparing difference differences differ
contrast relate relationship explain describe document documents file files doc docs paper report pdf details
detail info information answer question gist tldr key points main ideas takeaways findings between versus vs
""".split())


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[_\-./]+", " ", text.casefold())).strip()


def _term(t: str) -> str:
    return t[:-1] if len(t) > 3 and t.endswith("s") and not t.endswith("ss") else t  # naive plural folding


def content_terms(text: str) -> list[str]:
    """The searchable subject words of a question (no stopwords, question words or vague words)."""
    return [t for t in tokenize(text) if t not in QUESTION_WORDS and t not in VAGUE and t not in GENERIC
            and t not in STOPWORDS]


def _strong_identifier(raw: str) -> bool:
    """Codes that must match exactly: contain a digit, a separator or camel/snake case (not plain acronyms)."""
    return any(c.isdigit() for c in raw) or bool(re.search(r"[-_./:]", raw)) or bool(re.search(r"[a-z][A-Z]", raw))


@dataclass(frozen=True)
class DocRef:
    id: str
    filename: str


@dataclass
class IntentDecision:
    intent: Intent
    reason: str
    subjects: list[str] = field(default_factory=list)
    documents: list[DocRef] = field(default_factory=list)
    identifiers: list[str] = field(default_factory=list)
    clarification: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.intent, "reason": self.reason, "subjects": self.subjects,
                "documents": [{"id": d.id, "filename": d.filename} for d in self.documents],
                "identifiers": self.identifiers}


def mentioned_documents(query: str, documents: Sequence[DocRef]) -> list[DocRef]:
    """Readable documents the question names by file name (with or without extension)."""
    q, q_norm = query.casefold(), f" {_norm(query)} "
    found = []
    for d in documents:
        stem = _norm(d.filename.rsplit(".", 1)[0])
        if d.filename.casefold() in q or (len(stem) >= 4 and f" {stem} " in q_norm):
            found.append(d)
    return found


def _title_words(text: str) -> list[str]:
    return [t for t in tokenize(text) if t not in STOPWORDS and t.isalpha() and len(t) > 1]


def titled_documents(query: str, documents: Sequence[DocRef]) -> list[DocRef]:
    """Readable documents the question names by title rather than file name ("the platform
    architecture" for ARCH-01_Platform_Architecture.md): two consecutive title words in the question."""
    words = _title_words(query)
    pairs = set(zip(words, words[1:]))
    found = []
    for d in documents:
        title = _title_words(d.filename.rsplit(".", 1)[0])
        if any(pair in pairs for pair in zip(title, title[1:])):
            found.append(d)
    return found


def _sides(text: str) -> list[str]:
    body = text.strip().rstrip("?.! ")
    for pattern in SIDE_PATTERNS:
        m = pattern.search(body)
        if m:
            sides = [re.sub(r"^(?:the|a|an)\s+", "", m.group(g).strip(" ,;:"), flags=re.I) for g in ("a", "b")]
            if all(content_terms(s) for s in sides):
                return sides
    return []


def _doc_options(documents: Sequence[DocRef], template: str) -> list[dict[str, Any]]:
    return [{"label": d.filename, "query": template.format(name=d.filename), "document_ids": [d.id]}
            for d in documents[:MAX_CLARIFICATION_OPTIONS]]


def detect_intent(query: str, readable: Sequence[DocRef], scoped: Sequence[DocRef] = ()) -> IntentDecision:
    """Classify a question. ``readable``: documents the caller may search (most recent first);
    ``scoped``: documents the caller explicitly restricted the question to."""
    text = query.strip()
    mentioned = mentioned_documents(text, readable)
    if not mentioned and (SUMMARY_RE.search(text) or COMPARE_RE.search(text)):
        mentioned = titled_documents(text, readable)  # "summarize the access control policy and the runbook"
    targets = list(scoped) or mentioned
    identifiers = [i for i in route_query(text).signals.get("identifiers", []) if _strong_identifier(i)]
    named = {t for d in mentioned for t in tokenize(d.filename.rsplit(".", 1)[0])}
    # "in 200 words", "in more detail", "briefly" say how to answer, not what the question is about.
    content = [t for t in content_terms(strip_format(text)) if t not in named]
    summary = bool(SUMMARY_RE.search(text) or ABOUT_RE.match(text))
    compare = bool(COMPARE_RE.search(text))
    relation = bool(RELATION_RE.search(text))
    sides = _sides(text) if (compare or relation) else []

    def decide(intent: Intent, reason: str, **kw: Any) -> IntentDecision:
        return IntentDecision(intent, reason, identifiers=identifiers, **kw)

    if summary:
        if not targets and ALL_DOCS_RE.search(text) and readable:
            chosen = list(readable[:MAX_ALL_DOCUMENTS])
            reason = (f"summary of all {len(chosen)} documents in scope" if len(readable) <= MAX_ALL_DOCUMENTS
                      else f"summary of the {len(chosen)} most recently updated of {len(readable)} documents")
            return decide("summary", reason, documents=chosen)
        if targets:
            return decide("summary", "summary of the named or selected document(s)", documents=targets[:MAX_SUMMARY_DOCUMENTS])
        if content:
            return decide("summary", "summary of a topic", subjects=[" ".join(content)])
        if len(readable) == 1:
            return decide("summary", "summary of the only document available", documents=list(readable))
        if readable:
            plural = bool(DOCS_RE.search(text))
            return decide("ambiguous", "summary requested without saying which document", clarification={
                "question": ("Which documents should I summarize? Pick one, or select several in the document picker."
                             if plural else "Which document should I summarize?"),
                "options": _doc_options(readable, "Summarize {name}") + ([{
                    "label": f"All {len(readable)} documents", "query": "Summarize all the documents",
                    "document_ids": []}] if len(readable) <= MAX_ALL_DOCUMENTS else [])})
    if compare:
        if len(targets) >= 2:
            return decide("comparison", "comparison of the named or selected documents", documents=targets)
        if sides:
            return decide("comparison", "comparison of two subjects", subjects=sides, documents=targets)
        if content:
            return decide("comparison", "comparison across the relevant documents", subjects=[], documents=targets)
        return decide("ambiguous", "comparison requested without saying what to compare", clarification={
            "question": "What would you like to compare? Name the two topics, terms or documents.",
            "options": []})
    if relation and (sides or len(content) >= 2):
        return decide("relationship", "question about how things are connected", subjects=sides, documents=targets)
    reference = PRONOUN_RE.search(text) or DOCS_RE.search(text)
    if reference and len(content) == 1 and not identifiers and not targets and readable:
        # "Who owns it?" with nothing before it: say what is missing instead of guessing.
        return decide("ambiguous", "the question refers to something it does not name", clarification={
            "question": f"What does “{reference.group(0)}” refer to? Name the system, topic or document you mean.",
            "options": []})
    if not content and not identifiers and not targets and readable:  # nothing to search for (and something to ask about)
        return decide("ambiguous", "the question does not say what it is about", clarification={
            "question": "What would you like to know? Name the topic, term or document you are asking about.",
            "options": []})
    if identifiers:
        return decide("identifier", "exact identifier lookup", documents=targets)
    return decide("factual", "factual question", documents=targets)


# ------------------------------------------------------------------------------------ execution


@dataclass
class OrchestratedAnswer:
    result: AnswerResult
    intent: dict[str, Any]
    clarification: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None
    graph: dict[str, Any] | None = None
    follow_up: dict[str, Any] | None = None


def named_entity_count(session: Session, tenant_id: str, query: str) -> int:
    """How many knowledge-graph entity names the question contains (a cheap pre-check; the graph
    actually used is built from authorized evidence only)."""
    nodes = {eid: {"key": key, "aliases": aliases or []} for eid, key, aliases in session.execute(
        select(GraphEntity.id, GraphEntity.key, GraphEntity.aliases).where(GraphEntity.tenant_id == tenant_id))}
    return len(link_entities(query, nodes)) if nodes else 0


def readable_documents(session: Session, tenant_id: str, scope: Sequence[str] | None,
                       access_condition: ColumnElement[bool] | None, limit: int = 500) -> list[DocRef]:
    q = select(Document.id, Document.filename).where(
        Document.tenant_id == tenant_id, Document.status == DocumentStatus.INDEXED)
    if scope is not None:
        q = q.where(Document.id.in_(list(scope)))
    if access_condition is not None:
        q = q.where(access_condition)
    return [DocRef(i, f) for i, f in session.execute(q.order_by(Document.updated_at.desc()).limit(limit))]


def _evidence_text(chunks: Sequence[RetrievedChunk]) -> str:
    return "\n".join(f"{c.chunk.section_title or ''}\n{c.chunk.text}\n{c.document.filename}" for c in chunks).casefold()


def _coverage(terms: Sequence[str], evidence_terms: set[str]) -> float | None:
    folded = {_term(t) for t in terms}
    return (sum(1 for t in folded if t in evidence_terms) / len(folded)) if folded else None


def check_evidence(decision: IntentDecision, query: str, chunks: Sequence[RetrievedChunk], settings: Settings) -> dict[str, Any]:
    """Deterministic sufficiency check on the retrieved passages, before any model call."""
    if not chunks:
        return {"sufficient": False, "reason": "No passage you can access matched this question."}
    text = _evidence_text(chunks)
    evidence_terms = {_term(t) for t in tokenize(text)}
    top = min(c.distance for c in chunks)
    out: dict[str, Any] = {"top_distance": round(top, 6)}
    if decision.intent == "identifier":
        present = [i for i in decision.identifiers if i.casefold() in text]
        out.update(identifiers_found=present)
        if not present:
            return {**out, "sufficient": False,
                    "reason": f"No document you can access mentions {', '.join(decision.identifiers)}."}
    if decision.intent == "summary" and decision.documents:
        return {**out, "sufficient": True, "reason": "passages from the requested document(s)"}
    coverage = _coverage(content_terms(query), evidence_terms)
    out["term_coverage"] = None if coverage is None else round(coverage, 3)
    missing = [s for s in decision.subjects if (_coverage(content_terms(s), evidence_terms) or 0) < 0.5]
    if missing:
        out["missing_subjects"] = missing
    if coverage is not None and coverage < settings.evidence_min_term_coverage and top > settings.evidence_max_distance:
        return {**out, "sufficient": False,
                "reason": (f"The closest passages cover {coverage:.0%} of the question's key terms and are not close "
                           f"in meaning (nearest distance {top:.2f}).")}
    return {**out, "sufficient": True, "reason": "retrieved passages cover the question"}


def _instruction(decision: IntentDecision, evidence: dict[str, Any], style: str | None = None) -> str:
    base = _base_instruction(decision, evidence)
    if not style:
        return base
    base = base.replace(" Be concise: one to three sentences, unless the question asks for a list.", "")
    base = base.replace(" Be concise.", "").replace(" as a short bulleted list", " as a bulleted list")
    return f"{base} {style}"


def _base_instruction(decision: IntentDecision, evidence: dict[str, Any]) -> str:
    missing = evidence.get("missing_subjects") or []
    gap = (f" The documents contain no clear evidence about: {'; '.join(missing)}. Say so explicitly."
           if missing else "")
    if decision.intent == "identifier":
        return (f"{ANSWER_INSTRUCTION} The question refers to {', '.join(decision.identifiers)}: rely on the excerpts "
                f"that mention it exactly and write it as it appears there. Be concise.")
    if decision.intent == "summary":
        what = ", ".join(d.filename for d in decision.documents) or (decision.subjects[0] if decision.subjects else "the topic")
        return (f"Summarize {what} using only the excerpts above: one sentence on its purpose, then the key points as a "
                f"short bulleted list. End every sentence and bullet with the number of the excerpt it comes from in "
                f"square brackets, e.g. [1]. Do not add anything the excerpts do not say.")
    if decision.intent == "comparison":
        what = " and ".join(decision.subjects) or ", ".join(d.filename for d in decision.documents) or "the relevant sources"
        return (f"Compare {what} using only the excerpts above. For each point of comparison, state what each side "
                f"says and end every statement with the excerpt numbers in square brackets, e.g. [1][3]. Point out "
                f"where the excerpts cover only one side.{gap}")
    if decision.intent == "relationship":
        what = " and ".join(decision.subjects) or "the things the question names"
        return (f"Explain how {what} are connected, using only the excerpts above. Describe each link step by step and "
                f"end every step with the excerpt number in square brackets, e.g. [2]. If the excerpts do not establish "
                f"a connection, say so instead of guessing.{gap}")
    return f"{ANSWER_INSTRUCTION} Be concise: one to three sentences, unless the question asks for a list."


def _diversify(chunks: Sequence[RetrievedChunk], limit: int) -> list[RetrievedChunk]:
    """Round-robin over documents (in order of their best passage), so every document that has
    evidence contributes before any document contributes twice."""
    by_doc: dict[str, list[RetrievedChunk]] = {}
    for c in chunks:
        by_doc.setdefault(c.document.id, []).append(c)
    out: list[RetrievedChunk] = []
    while len(out) < limit and any(by_doc.values()):
        for doc_id in list(by_doc):
            if by_doc[doc_id] and len(out) < limit:
                out.append(by_doc[doc_id].pop(0))
    return out


def answer_query(
    *, session: Session, settings: Settings, index: VectorIndex, embedder: EmbeddingService, llm: BaseChatModel,
    query: str, k: int, tenant_id: str, scope: Sequence[str] | None, requested_document_ids: Sequence[str],
    access_condition: ColumnElement[bool] | None, trace: dict[str, Any], history: Sequence[Turn] = (),
) -> OrchestratedAnswer:
    """Detect the intent, retrieve for it, check the evidence and generate a grounded answer.

    ``scope``: the documents the caller may search (None = all of the tenant, unrestricted callers);
    ``requested_document_ids``: the documents the caller explicitly picked (already validated);
    ``history``: earlier turns of the conversation (oldest first), used to understand a follow-up."""
    # Attempts to override the rules, role-play the assistant or extract its prompt or configuration
    # are refused here: nothing is retrieved and the model is never called.
    screening = screen_query(query)
    if screening.blocked:
        trace["security"] = {"blocked": screening.category, "matched": screening.matched}
        trace["excerpts"] = 0
        decision = IntentDecision("blocked", f"refused: looks like a {screening.category.replace('_', ' ')} attempt")
        return OrchestratedAnswer(AnswerResult(answer=REFUSALS[screening.category]), decision.as_dict())
    readable = readable_documents(session, tenant_id, scope, access_condition)
    t0 = time.perf_counter()
    if history:
        session.commit()  # the follow-up rewrite may call the model: do not hold a database connection meanwhile
    follow = resolve_follow_up(query, history, llm) if history else FollowUp(query, style=resolve_follow_up(query, ()).style)
    if follow.method != "none":
        trace["follow_up"] = {**follow.as_dict(), "ms": int((time.perf_counter() - t0) * 1000)}
    # Documents carried over from the previous answer apply only when the user picked none, and
    # only those the caller can still read.
    picked_ids = list(requested_document_ids) or follow.document_ids
    picked = {d: i for i, d in enumerate(picked_ids)}
    scoped = sorted((d for d in readable if d.id in picked), key=lambda d: picked[d.id])
    asked = query
    query = follow.resolved_query
    t0 = time.perf_counter()
    decision = detect_intent(query, readable, scoped)
    trace["intent"] = {**decision.as_dict(), "detect_ms": int((time.perf_counter() - t0) * 1000)}
    follow_out = follow.as_dict() if follow.method != "none" else None
    if decision.intent == "ambiguous":
        trace["excerpts"] = 0
        return OrchestratedAnswer(AnswerResult(answer=decision.clarification["question"]), decision.as_dict(),
                                  clarification=decision.clarification, follow_up=follow_out)
    if follow.document_ids and scoped and not requested_document_ids and decision.intent not in ("summary", "comparison"):
        # A carried-over scope narrows only document-level follow-ups; other questions search everything.
        scoped = []

    cap = settings.max_top_k
    broad = min(max(k, 6), cap)
    strategy = settings.retrieval_strategy

    def search(q: str, kk: int, doc_ids: Sequence[str] | None, t: dict[str, Any], how: str | None = None) -> list[RetrievedChunk]:
        return retrieve(session, index, embedder, q, kk, tenant_id, doc_ids, access_condition, t, strategy=how or strategy)

    answer_context = settings.answer_context
    if decision.intent == "summary" and decision.documents:
        try:
            vector = embedder.embed_query(query)
        except Exception as exc:
            raise EmbeddingProviderError("Embedding provider error: the query could not be embedded") from exc
        # Many documents: one passage each keeps the prompt small; a few: two or more each.
        per_doc = max(1 if len(decision.documents) > MAX_SUMMARY_DOCUMENTS else 2, broad // len(decision.documents))
        chunks = document_overview(session, index, vector, tenant_id, [d.id for d in decision.documents], per_doc,
                                   access_condition)
        trace.update(retrieved=len(chunks), authorized=len(chunks), route={"strategy": "document_overview",
                     "reason": "passages spread over the whole document"})
        answer_context = "parent"
    elif decision.intent == "summary":
        chunks = search(query, broad, scope, trace)
        answer_context = "parent"
    elif decision.intent in ("comparison", "relationship"):
        if decision.intent == "comparison" and len(decision.documents) >= 2:
            per_doc = max(2, broad // len(decision.documents))
            lists = [search(query, per_doc, [d.id], trace if i == 0 else {}) for i, d in enumerate(decision.documents)]
        else:
            sub_queries = [query, *decision.subjects]
            lists = [search(q, broad, scope, trace if i == 0 else {}) for i, q in enumerate(sub_queries)]
            trace["sub_queries"] = decision.subjects
        found = {c.chunk.id: c for lst in lists for c in lst}
        fused = [found[cid] for cid, _ in rrf_fuse([[c.chunk.id for c in lst] for lst in lists])]
        chunks = _diversify(fused, broad)
        if len(lists) > 1 and chunks:
            # Sub-queries measured distance to themselves; report every passage's distance to the question.
            try:
                vector = embedder.embed_query(query)
            except Exception as exc:
                raise EmbeddingProviderError("Embedding provider error: the query could not be embedded") from exc
            distances = index.distances(vector, [c.chunk.id for c in chunks])
            for c in chunks:
                c.distance = distances.get(c.chunk.id, c.distance)
        trace.update(retrieved=len(fused), authorized=len(chunks))
        if decision.intent == "relationship":
            answer_context = "parent"
    elif parts := split_question(query):
        # "What availability ..., how fast ..., and which vendor ...?": one search per part so every
        # part gets its own passages, interleaved best-first.
        per_part = max(2, -(-k // len(parts)))
        # Short sub-questions hinge on exact terms ("vendor", "card payments"): fuse keyword and vector
        # search for them unless a fixed strategy is configured.
        how = "hybrid" if strategy == "adaptive" else None
        lists = [search(q, per_part + 1, scope, trace if i == 0 else {}, how) for i, q in enumerate(parts)]
        trace["sub_queries"] = parts
        merged: list[RetrievedChunk] = []
        for rank in range(per_part + 1):
            for lst in lists:
                if rank < len(lst) and all(c.chunk.id != lst[rank].chunk.id for c in merged):
                    merged.append(lst[rank])
        limit = min(max(k, 2 * len(parts)), cap)
        if decision.intent == "identifier":
            exact = [c for c in merged if any(i.casefold() in _evidence_text([c]) for i in decision.identifiers)]
            merged = exact + [c for c in merged if c not in exact]
        chunks = merged[:limit]
        trace.update(retrieved=sum(len(x) for x in lists), authorized=len(chunks))
    elif decision.intent == "identifier":
        pool = search(query, min(max(3 * k, 10), cap), scope, trace)
        exact = [c for c in pool if any(i.casefold() in _evidence_text([c]) for i in decision.identifiers)]
        chunks = (exact + [c for c in pool if c not in exact])[:k]
    else:
        chunks = search(query, k, scope, trace)

    # GraphRAG: only for relationship questions or questions naming several known entities; every
    # other question keeps the pipeline above unchanged. No usable facts -> the passages above as is.
    graph: GraphResult | None = None
    if decision.intent != "summary" and (decision.intent == "relationship"
                                         or named_entity_count(session, tenant_id, query) >= 2):
        tg = time.perf_counter()
        graph = graph_search(session, tenant_id, query,
                             servable_conditions(tenant_id, index.collection_name, access_condition), scope)
        if graph.used and graph.facts:
            try:
                vector = embedder.embed_query(query)
            except Exception as exc:
                raise EmbeddingProviderError("Embedding provider error: the query could not be embedded") from exc
            graph_chunks = hydrate_chunks(session, index, vector, tenant_id, [f.chunk_id for f in graph.facts],
                                          access_condition, retrieval={"strategy": "graph"})
            served = {c.chunk.id for c in graph_chunks}
            graph.facts = [f for f in graph.facts if f.chunk_id in served]  # only facts with a citable passage
            chunks = graph_chunks + [c for c in chunks if c.chunk.id not in served]
            chunks = chunks[:max(broad, len(graph_chunks))]
            answer_context = "parent"
        if not graph.facts:
            graph.used = False
        if not graph.used and decision.intent != "relationship":
            # The pre-check saw tenant-wide names, possibly only from documents this caller cannot read:
            # report nothing, so whether an attempt was made reveals nothing about them.
            graph = None
        else:
            trace["graph"] = {**graph.as_dict(), "ms": int((time.perf_counter() - tg) * 1000)}

    evidence = check_evidence(decision, query, chunks, settings)
    if graph and graph.used:
        evidence = {**evidence, "sufficient": True,
                    "reason": f"{len(graph.facts)} relation(s) stated in the documents connect the question's entities"}
    trace["evidence"] = evidence
    if not evidence["sufficient"] and follow.method != "none":
        # Reading it as a follow-up found nothing: answer the question exactly as typed instead.
        discarded = {**follow.as_dict(), "discarded": "no evidence when read as a follow-up; answered as a new question"}
        trace.clear()
        trace["follow_up_discarded"] = discarded
        return answer_query(session=session, settings=settings, index=index, embedder=embedder, llm=llm, query=asked,
                            k=k, tenant_id=tenant_id, scope=scope, requested_document_ids=requested_document_ids,
                            access_condition=access_condition, trace=trace, history=())
    if not evidence["sufficient"]:
        trace["excerpts"] = 0
        answer = NO_CONTEXT_ANSWER if not chunks else INSUFFICIENT_EVIDENCE_ANSWER
        return OrchestratedAnswer(AnswerResult(answer=answer), decision.as_dict(), evidence=evidence,
                                  graph=graph.as_dict() if graph else None, follow_up=follow_out)
    instruction = _instruction(decision, evidence, follow.style)
    if graph and graph.used:
        instruction += (" Follow the relations listed before the excerpts step by step to connect the entities in "
                        "the question, citing the excerpt of every relation you use. Do not add connections that "
                        "neither the relations nor the excerpts state.")
    result = generate_answer(session=session, llm=llm, query=asked, chunks=chunks, answer_context=answer_context,
                             parent_context_max_tokens=settings.parent_context_max_tokens, trace=trace,
                             instruction=instruction,
                             facts=[(f.text(), f.chunk_id) for f in graph.facts] if graph and graph.used else (),
                             history=history_messages(history),
                             resolved_query=query if query != asked else None)
    return OrchestratedAnswer(result, decision.as_dict(), evidence=evidence, graph=graph.as_dict() if graph else None,
                              follow_up=follow_out)
