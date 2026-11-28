"""Lightweight knowledge graph (GraphRAG): extraction at ingestion, storage in SQL, traversal with
NetworkX at question time.

Extraction is deterministic and conservative - precision over recall:

- **Entities** are noun phrases with a recognised head noun (``payment gateway``, ``ledger
  database``, ``payments team``, ``retention policy``), multi-word proper names, acronyms,
  CamelCase technology names (``PostgreSQL``) and identifiers (``ADR-014``).
- **Relations** are only created when one sentence states them with an explicit verb phrase
  between two entities: ``depends on``, ``integrates with`` / ``calls`` / ``publishes ... to``,
  ``manages`` / ``owns`` / ``leads`` (and passive ``is managed by``), ``uses`` / ``stores ... in``,
  ``belongs to`` / ``is part of``, ``declares`` / ``triggers``, plus "if X is unavailable, Y ..."
  (Y depends on X). Negated sentences are skipped. Every relation keeps the sentence, chunk,
  document and page that state it; nothing is inferred beyond that.
- **Resolution** merges names that normalise to the same key (case, articles, plurals,
  hyphens), abbreviations defined in the text ("Site Reliability Engineering (SRE)"), and, within
  one document, a bare head noun ("the gateway") with the only longer name it can refer to.

At question time the graph is built from the evidence the caller may read (same SQL conditions as
retrieval), so tenant isolation and document authorization hold for graph facts too.
"""
from __future__ import annotations

import logging
import re
from itertools import islice
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

import networkx as nx
from sqlalchemy import ColumnElement, delete, exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db.models import (
    Chunk, Document, DocumentExtraction, DocumentVersion, GraphEntity, GraphMention, GraphRelation, GraphRelationEvidence, IndexRecord,
)
from .hybrid import STOPWORDS

logger = logging.getLogger(__name__)

RELATIONS = ("depends_on", "integrates_with", "manages", "uses", "belongs_to", "triggers")
MAX_HOPS = 3
MAX_FACTS = 8
MAX_PATHS = 3  # equally short routes reported between two entities

# Head nouns that make a phrase an entity, and the entity type they imply.
HEADS: dict[str, str] = {
    **dict.fromkeys(("service", "system", "platform", "gateway", "database", "cluster", "broker", "queue",
                     "orchestrator", "ledger", "adapter", "server", "engine", "cache", "warehouse", "datastore",
                     "repository", "index", "scheduler", "relay"), "system"),
    **dict.fromkeys(("application", "app", "portal", "dashboard", "client", "tool"), "application"),
    **dict.fromkeys(("api", "endpoint", "interface", "sdk"), "api"),
    **dict.fromkeys(("policy", "standard", "runbook", "guideline", "regulation", "agreement"), "policy"),
    **dict.fromkeys(("process", "procedure", "workflow", "rotation", "pipeline", "incident", "postmortem",
                     "review", "assessment", "audit"), "process"),
    **dict.fromkeys(("team", "department", "office", "organization", "organisation", "provider", "vendor",
                     "committee", "board", "group", "unit", "division"), "organization"),
    **dict.fromkeys(("commander", "engineer", "manager", "officer", "owner", "administrator"), "role"),
}
# Words that never start or continue an entity phrase (verbs and function words seen next to nouns).
NON_MODIFIERS = frozenset("""
is are was were be been being has have had do does did will would can could should may might must shall
uses use used stores store stored writes write reads read calls call sends send publishes publish declares
declare triggers trigger manages manage managed owns own owned operates operate leads lead led approves approve
depends depend relies rely integrates integrate connects connect belongs belong part each every any all some
no not never also then when if while after before during every new old same other such this that these those
first second third its their our your his her which who whom whose where why how what there here into onto
within without through across between about above below up down out over under again further once only very
""".split()) | STOPWORDS
FAILURE_WORDS = r"(?:unavailable|down|offline|unreachable|degraded|failing|fails|failed|broken)"
NEGATION = re.compile(r"\b(?:not|never|no longer|cannot|can't|doesn't|don't|isn't|aren't|won't|without)\b", re.I)
_ART = r"(?:(?:the|a|an|its|their|all|each)\s+)?"
_ADV = r"(?:(?:also|then|always|directly|only)\s+)?"
_ANY = r"(?:[\w-]+\s+){0,4}"
# Verb phrase between subject (before) and object (after); the whole gap must match.
ACTIVE: list[tuple[str, re.Pattern]] = [(rel, re.compile(rf"^\s*{_ADV}(?:{verbs})\s+{_ART}$", re.I)) for rel, verbs in (
    ("depends_on", r"depends\s+on|depend\s+on|relies\s+on|rely\s+on|requires|require"),
    ("integrates_with", rf"integrates\s+with|integrate\s+with|connects\s+to|connect\s+to|communicates\s+with|"
                        rf"interfaces\s+with|calls|call|sends\s+{_ANY}to|send\s+{_ANY}to|publishes\s+{_ANY}to|"
                        rf"publish\s+{_ANY}to"),
    ("manages", r"manages|manage|owns|own|operates|operate|administers|administer|controls|control|leads|lead|"
                r"coordinates|coordinate|approves|approve|maintains|maintain|drives|drive"),
    ("uses", rf"uses|use|stores\s+{_ANY}in|store\s+{_ANY}in|writes\s+{_ANY}to|write\s+{_ANY}to|"
             rf"reads\s+{_ANY}from|read\s+{_ANY}from|runs\s+on|run\s+on"),
    ("belongs_to", r"belongs\s+to|belong\s+to|(?:is|are)\s+(?:a\s+)?(?:part|component|member)\s+of"),
    ("triggers", r"declares|declare|triggers|trigger|raises|raise|opens|open"),
)]
# Allow a coordinated predicate: "X stops capturing payments and declares Y".
ACTIVE_COORD = [(rel, re.compile(r"^\s*[^,;:()]{0,60}?\band\s+" + p.pattern.lstrip("^\\s*"), re.I)) for rel, p in ACTIVE]
PASSIVE: list[tuple[str, re.Pattern]] = [(rel, re.compile(rf"^\s*(?:is|are)\s+{_ADV}(?:{verbs})\s+by\s+{_ART}$", re.I))
                                         for rel, verbs in (
    ("manages", r"managed|owned|operated|led|approved|maintained|coordinated|administered|controlled"),
    ("uses", r"used"),
    ("integrates_with", r"called"),
)]
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_./]*[A-Za-z0-9]|[A-Za-z0-9]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n{2,}|\n(?=[-*•#]|\d+\.)")
_ACRONYM_DEF = [
    re.compile(r"\b((?:[A-Z][\w-]*\s+){1,6}[A-Z][\w-]*)\s+\(([A-Z][A-Z0-9]{1,9})\)"),
    re.compile(r"\b([A-Z][A-Z0-9]{1,9})\s+\(((?:[A-Z][\w-]*\s+){1,6}[A-Z][\w-]*)\)"),
]


def normalize(name: str) -> str:
    """Resolution key: case-folded, hyphens/underscores to spaces, no leading article, singular head."""
    words = re.sub(r"[-_/]+", " ", name.casefold()).replace("'s", "").split()
    while words and words[0] in ("the", "a", "an", "our", "its", "their", "all", "each"):
        words = words[1:]
    if words and len(words[-1]) > 3 and words[-1].endswith("s") and not words[-1].endswith(("ss", "us", "is")):
        words[-1] = words[-1][:-1]
    return " ".join(words)


@dataclass
class Span:
    start: int
    end: int
    text: str
    entity_type: str


def _identifier_like(tok: str) -> str | None:
    if re.search(r"\d", tok) and re.search(r"[A-Za-z]", tok) and len(tok) >= 3:
        return "identifier"
    if re.fullmatch(r"[A-Z][A-Z0-9]{1,9}", tok) and not tok.isdigit():
        return "technology"
    if re.search(r"[a-z][A-Z]|^[A-Z][a-z]+[A-Z]", tok):  # CamelCase: PostgreSQL, OAuth, PagerDuty
        return "technology"
    return None


def entity_spans(sentence: str) -> list[Span]:
    """Entity mentions in one sentence, longest non-overlapping first, in reading order."""
    tokens = list(_TOKEN.finditer(sentence))
    spans: list[Span] = []
    for i, tok in enumerate(tokens):
        word = tok.group()
        folded = word.casefold()
        head_type = None if folded in NON_MODIFIERS else (HEADS.get(folded) or HEADS.get(folded.rstrip("s")))
        if head_type:
            j = i
            while j > 0 and i - j < 3:
                prev = tokens[j - 1]
                between = sentence[prev.end():tokens[j].start()]
                pw = prev.group()
                if between.strip(" -") or pw.casefold() in NON_MODIFIERS or pw.casefold().endswith("ly") or pw.isdigit():
                    break
                j -= 1
            spans.append(Span(tokens[j].start(), tok.end(), sentence[tokens[j].start():tok.end()], head_type))
            continue
        kind = _identifier_like(word)
        if kind:
            spans.append(Span(tok.start(), tok.end(), word, kind))
    # Proper names: two or more capitalised words on one line (a heading line above a sentence is
    # not part of a name), and not only because the sentence starts there. A name may end at
    # punctuation ("... the Secrets Vault.").
    for m in re.finditer(r"\b(?:[A-Z][a-z0-9]+(?:[ \t]+|$|(?=[.,;:!?)]))){2,5}", sentence, re.M):
        text = m.group().strip()
        start = m.start()
        first = text.split()[0]
        if first.casefold() in ("the", "a", "an") and len(text.split()) >= 3:
            # "The Shadow Proxy uses ..." at the start of a sentence: the name follows the article.
            start += len(first) + (len(text) - len(text[len(first):].lstrip()) - len(first))
            text = text[len(first):].lstrip()
        elif start == 0 and len(text.split()) == 2:
            continue
        if any(w.casefold() in NON_MODIFIERS for w in text.split()[:1]):
            continue
        spans.append(Span(start, start + len(text), text, "organization"))
    spans.sort(key=lambda s: (-(s.end - s.start), s.start))
    chosen: list[Span] = []
    for s in spans:
        if all(s.end <= c.start or s.start >= c.end for c in chosen):
            chosen.append(s)
    return sorted(chosen, key=lambda s: s.start)


@dataclass
class ExtractedRelation:
    source: str
    target: str
    relation: str
    sentence: str


@dataclass
class Extraction:
    mentions: list[tuple[str, str]] = field(default_factory=list)  # (surface, entity type)
    relations: list[ExtractedRelation] = field(default_factory=list)


_HEADING_LINE = re.compile(r"(?m)^(#{1,6}[ \t].*)\n")


def sentences(text: str) -> list[str]:
    text = _HEADING_LINE.sub(r"\1\n\n", text)  # a Markdown heading is never part of the next sentence
    return [s.strip() for s in _SENTENCE.split(text) if len(s.strip()) > 3]


def _squash(text: str) -> str:
    return " ".join(text.split())


def _page_of(sentence: str, chunk: Chunk, page_texts: dict[int, str]) -> int | None:
    """The page stating ``sentence``. A chunk normally lies on one page; a short page merged into
    its neighbour gives a chunk spanning pages, and then the page whose text contains the sentence
    is used (the chunk's first page when that is not exactly one page)."""
    if chunk.page is None or not chunk.page_end or chunk.page_end <= chunk.page:
        return chunk.page
    needle = _squash(sentence)
    hits = [p for p in range(chunk.page, chunk.page_end + 1) if needle in page_texts.get(p, "")]
    return hits[0] if len(hits) == 1 else chunk.page


def _page_texts(session: Session, version: DocumentVersion) -> dict[int, str]:
    """1-based page number -> whitespace-normalized text, from the version's stored extraction."""
    out: dict[int, str] = {}
    for pages in session.scalars(select(DocumentExtraction.pages)
                                 .where(DocumentExtraction.document_version_id == version.id)):
        for p in pages or []:
            n = (p.get("metadata") or {}).get("page")
            if isinstance(n, int):
                out.setdefault(n + 1, _squash(p.get("text") or ""))  # PyPDF pages are 0-based
    return out


def extract(text: str) -> Extraction:
    """Entities and evidence-backed relations stated in ``text``."""
    out = Extraction()
    for sentence in sentences(text):
        spans = entity_spans(sentence)
        out.mentions.extend((s.text, s.entity_type) for s in spans)
        if len(spans) < 2:
            continue
        negated = bool(NEGATION.search(sentence))
        condition = re.match(rf"^\s*(?:if|when|whenever)\s+{_ART}", sentence, re.I)
        for a, b in zip(spans, spans[1:]):
            gap = sentence[a.end:b.start]
            if gap.lstrip().startswith(")") and sentence[:a.start].rstrip().endswith("("):
                gap = gap.lstrip()[1:]  # "Long Name (ACR) operates X": the acronym is the subject
            if negated and NEGATION.search(gap):
                continue
            if condition and a.start <= condition.end() + 1 and re.match(rf"^\s*(?:is|are|goes|becomes)?\s*{FAILURE_WORDS}\s*,\s*{_ART}$", gap, re.I):
                out.relations.append(ExtractedRelation(b.text, a.text, "depends_on", sentence))  # "if A fails, B ..."
                continue
            if re.search(r"[;:()]", gap):
                continue
            for rel, pattern in PASSIVE:
                if pattern.match(gap):
                    out.relations.append(ExtractedRelation(b.text, a.text, rel, sentence))
                    break
            else:
                for rel, pattern in [*ACTIVE, *ACTIVE_COORD]:
                    if pattern.match(gap):
                        out.relations.append(ExtractedRelation(a.text, b.text, rel, sentence))
                        break
    return out


def acronym_definitions(text: str) -> dict[str, str]:
    """{normalized long form: acronym} for abbreviations the text defines, when the initials match."""
    found = {}
    for pattern in _ACRONYM_DEF:
        for m in pattern.finditer(text):
            long_form, short = (m.group(1), m.group(2)) if pattern is _ACRONYM_DEF[0] else (m.group(2), m.group(1))
            initials = "".join(w[0] for w in long_form.split() if w[0].isupper())
            if initials.upper() == short.upper():
                found[normalize(long_form)] = normalize(short)
    return found


# ------------------------------------------------------------------------------------- storage


def _resolver(session: Session, tenant_id: str) -> dict[str, str]:
    """key or alias -> entity id, for the tenant."""
    out: dict[str, str] = {}
    for eid, key, aliases in session.execute(
            select(GraphEntity.id, GraphEntity.key, GraphEntity.aliases).where(GraphEntity.tenant_id == tenant_id)):
        out[key] = eid
        for alias in aliases or []:
            out.setdefault(alias, eid)
    return out


def _get_or_create(session: Session, tenant_id: str, key: str, name: str, entity_type: str,
                   resolver: dict[str, str], aliases: Iterable[str] = ()) -> str:
    eid = resolver.get(key)
    if eid is None:
        for alias in aliases:
            eid = resolver.get(alias)
            if eid:
                break
    if eid is None:
        entity = GraphEntity(tenant_id=tenant_id, key=key, name=name[:255], entity_type=entity_type, aliases=list(aliases))
        try:
            with session.begin_nested():  # another process may create the same key concurrently
                session.add(entity)
                session.flush()
            eid = entity.id
        except IntegrityError:
            eid = session.scalar(select(GraphEntity.id).where(GraphEntity.tenant_id == tenant_id, GraphEntity.key == key))
    else:
        entity = session.get(GraphEntity, eid)
        new_aliases = [a for a in aliases if a not in (entity.aliases or []) and a != entity.key]
        if new_aliases:
            entity.aliases = [*(entity.aliases or []), *new_aliases]
    resolver[key] = eid
    for alias in aliases:
        resolver.setdefault(alias, eid)
    return eid


def sync_version_graph(session: Session, version: DocumentVersion) -> dict[str, int]:
    """(Re)extract the graph evidence of one document version from its chunks. Idempotent: the
    version's previous mentions and evidence are replaced. Commits nothing; the caller does."""
    chunks = list(session.scalars(select(Chunk).where(Chunk.document_version_id == version.id).order_by(Chunk.chunk_index)))
    chunk_ids = [c.id for c in chunks]
    if chunk_ids:
        session.execute(delete(GraphMention).where(GraphMention.chunk_id.in_(chunk_ids)))
        session.execute(delete(GraphRelationEvidence).where(GraphRelationEvidence.chunk_id.in_(chunk_ids)))
    tenant_id = version.tenant_id
    resolver = _resolver(session, tenant_id)
    full_text = "\n\n".join(c.text for c in chunks)
    acronyms = acronym_definitions(full_text)
    long_of = {short: long for long, short in acronyms.items()}
    extractions = [(c, extract(c.text)) for c in chunks]
    multi_page = any(c.page is not None and c.page_end and c.page_end > c.page for c in chunks)
    page_texts = _page_texts(session, version) if multi_page else {}

    # Within this document, a bare head noun ("the gateway") refers to the only longer name with that head.
    keys = {normalize(s) for _, ex in extractions for s, _ in ex.mentions}
    by_head: dict[str, set[str]] = {}
    for k in keys:
        if " " in k:
            by_head.setdefault(k.split()[-1], set()).add(k)

    def resolve_key(surface: str) -> tuple[str, list[str]]:
        key = normalize(surface)
        if key in long_of:  # an abbreviation defined in this document
            return long_of[key], [key]
        if " " not in key and len(by_head.get(key, ())) == 1:
            return next(iter(by_head[key])), []
        return key, ([acronyms[key]] if key in acronyms else [])

    counts = {"mentions": 0, "relations": 0}
    for chunk, ex in extractions:
        seen: set[str] = set()
        for surface, etype in ex.mentions:
            key, aliases = resolve_key(surface)
            if not key or key in STOPWORDS or len(key) < 2:
                continue
            eid = _get_or_create(session, tenant_id, key, surface, etype, resolver, aliases)
            if eid not in seen:
                seen.add(eid)
                session.add(GraphMention(tenant_id=tenant_id, entity_id=eid, chunk_id=chunk.id,
                                         document_id=chunk.document_id, document_version_id=version.id,
                                         surface=surface[:255]))
                counts["mentions"] += 1
        for r in ex.relations:
            src_key, src_alias = resolve_key(r.source)
            tgt_key, tgt_alias = resolve_key(r.target)
            if src_key == tgt_key:
                continue
            src = _get_or_create(session, tenant_id, src_key, r.source, "concept", resolver, src_alias)
            tgt = _get_or_create(session, tenant_id, tgt_key, r.target, "concept", resolver, tgt_alias)
            rel_id = session.scalar(select(GraphRelation.id).where(
                GraphRelation.tenant_id == tenant_id, GraphRelation.source_id == src,
                GraphRelation.target_id == tgt, GraphRelation.relation == r.relation))
            if rel_id is None:
                relation = GraphRelation(tenant_id=tenant_id, source_id=src, target_id=tgt, relation=r.relation)
                try:
                    with session.begin_nested():
                        session.add(relation)
                        session.flush()
                    rel_id = relation.id
                except IntegrityError:
                    rel_id = session.scalar(select(GraphRelation.id).where(
                        GraphRelation.tenant_id == tenant_id, GraphRelation.source_id == src,
                        GraphRelation.target_id == tgt, GraphRelation.relation == r.relation))
            session.add(GraphRelationEvidence(
                tenant_id=tenant_id, relation_id=rel_id, chunk_id=chunk.id, document_id=chunk.document_id,
                document_version_id=version.id, page=_page_of(r.sentence, chunk, page_texts),
                sentence=r.sentence[:2000]))
            counts["relations"] += 1
    session.flush()
    prune_orphans(session, tenant_id)
    return counts


def prune_orphans(session: Session, tenant_id: str) -> None:
    """Remove relations without evidence and entities without mentions or relations."""
    session.execute(delete(GraphRelation).where(
        GraphRelation.tenant_id == tenant_id,
        ~exists().where(GraphRelationEvidence.relation_id == GraphRelation.id)))
    session.execute(delete(GraphEntity).where(
        GraphEntity.tenant_id == tenant_id,
        ~exists().where(GraphMention.entity_id == GraphEntity.id),
        ~exists().where(GraphRelation.source_id == GraphEntity.id),
        ~exists().where(GraphRelation.target_id == GraphEntity.id)))


# ------------------------------------------------------------------------------------- retrieval


@dataclass
class GraphFact:
    source: str
    relation: str
    target: str
    chunk_id: str
    document_id: str
    filename: str
    page: int | None
    sentence: str

    def text(self) -> str:
        return f"{self.source} {self.relation.replace('_', ' ')} {self.target}"


@dataclass
class GraphResult:
    used: bool
    reason: str
    entities: list[dict[str, Any]] = field(default_factory=list)
    facts: list[GraphFact] = field(default_factory=list)
    paths: list[list[str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"used": self.used, "reason": self.reason, "entities": self.entities, "paths": self.paths,
                "facts": [{"source": f.source, "relation": f.relation, "target": f.target, "document_id": f.document_id,
                           "filename": f.filename, "page": f.page, "chunk_id": f.chunk_id, "sentence": f.sentence}
                          for f in self.facts]}


def authorized_graph(session: Session, tenant_id: str, servable: Sequence[Any],
                     document_ids: Sequence[str] | None) -> tuple[nx.MultiDiGraph, dict[str, dict[str, Any]]]:
    """The tenant's graph restricted to evidence the caller may read. ``servable`` are the SQL
    conditions retrieval applies (rag_pipeline.servable_conditions), so a fact exists for the caller
    only if a passage stating it would be retrievable by them."""
    q = (select(GraphRelation.source_id, GraphRelation.target_id, GraphRelation.relation,
                GraphRelationEvidence.chunk_id, GraphRelationEvidence.page, GraphRelationEvidence.sentence,
                Document.id, Document.filename)
         .join(GraphRelationEvidence, GraphRelationEvidence.relation_id == GraphRelation.id)
         .join(Chunk, Chunk.id == GraphRelationEvidence.chunk_id)
         .join(Document, Document.id == Chunk.document_id)
         .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
         .join(IndexRecord, IndexRecord.chunk_id == Chunk.id)
         .where(GraphRelation.tenant_id == tenant_id, *servable))
    if document_ids is not None:
        q = q.where(Document.id.in_(list(document_ids)))
    g = nx.MultiDiGraph()
    for src, tgt, rel, chunk_id, page, sentence, doc_id, filename in session.execute(q):
        g.add_edge(src, tgt, key=f"{rel}:{chunk_id}", relation=rel, chunk_id=chunk_id, page=page, sentence=sentence,
                   document_id=doc_id, filename=filename)
    if g.number_of_edges():
        # Entities the caller can read about but with no stated relation are nodes too, so a question
        # naming one of them is recognised as naming it (and finds no path) instead of being read as
        # a question about the other entity alone.
        mentioned = (select(GraphMention.entity_id).distinct()
                     .join(Chunk, Chunk.id == GraphMention.chunk_id)
                     .join(Document, Document.id == Chunk.document_id)
                     .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
                     .join(IndexRecord, IndexRecord.chunk_id == Chunk.id)
                     .where(GraphMention.tenant_id == tenant_id, *servable))
        if document_ids is not None:
            mentioned = mentioned.where(Document.id.in_(list(document_ids)))
        g.add_nodes_from(session.scalars(mentioned))
    nodes: dict[str, dict[str, Any]] = {}
    if g.number_of_nodes():
        for eid, key, name, etype, aliases in session.execute(
                select(GraphEntity.id, GraphEntity.key, GraphEntity.name, GraphEntity.entity_type, GraphEntity.aliases)
                .where(GraphEntity.id.in_(list(g.nodes)))):
            nodes[eid] = {"key": key, "name": name, "type": etype, "aliases": aliases or []}
    return g, nodes


def link_entities(query: str, nodes: dict[str, dict[str, Any]]) -> list[str]:
    """Entities of the (authorized) graph named in the question, longest names first, no overlaps."""
    q = f" {normalize(re.sub(r'[^A-Za-z0-9\s-]', ' ', query))} "
    names = sorted(((name, eid) for eid, n in nodes.items() for name in (n["key"], *n["aliases"]) if len(name) >= 2),
                   key=lambda x: -len(x[0]))
    linked: list[str] = []
    taken: list[tuple[int, int]] = []
    for name, eid in names:
        pos = q.find(f" {name} ")
        if pos < 0 or eid in linked:
            continue
        span = (pos, pos + len(name) + 1)
        if any(not (span[1] <= a or span[0] >= b) for a, b in taken):
            continue
        linked.append(eid)
        taken.append(span)
    return [eid for _, eid in sorted(zip(taken, linked))]  # in the order the question names them


def graph_search(session: Session, tenant_id: str, query: str, servable: Sequence[Any],
                 document_ids: Sequence[str] | None) -> GraphResult:
    """Facts connecting the entities a question names: shortest paths (up to MAX_HOPS) between
    every pair of named entities, or the direct relations of a single named entity."""
    g, nodes = authorized_graph(session, tenant_id, servable, document_ids)
    if not g.number_of_edges():
        return GraphResult(False, "no knowledge graph evidence is available to you")
    linked = link_entities(query, nodes)
    entities = [{"id": e, "name": nodes[e]["name"], "type": nodes[e]["type"]} for e in linked]
    if not linked:
        return GraphResult(False, "the question names no entity in the knowledge graph", entities)
    undirected = g.to_undirected(as_view=True)
    edges: list[tuple[str, str]] = []
    paths: list[list[str]] = []
    if len(linked) >= 2:
        for i, a in enumerate(linked):
            for b in linked[i + 1:]:
                try:
                    # Every equally short route (up to MAX_PATHS): documents often connect two things in
                    # more than one way, and each route is evidence.
                    found = list(islice(nx.all_shortest_paths(undirected, a, b), MAX_PATHS))
                except (nx.NetworkXNoPath, nx.NodeNotFound):
                    continue
                for path in found:
                    if len(path) - 1 <= MAX_HOPS:
                        paths.append([nodes[n]["name"] for n in path])
                        edges.extend(zip(path, path[1:]))
        if not edges:
            return GraphResult(False, f"no path of at most {MAX_HOPS} relations connects the named entities", entities)
    else:
        edges = [(linked[0], n) for n in undirected.neighbors(linked[0])]
        if not edges:
            return GraphResult(False, "the named entity has no relations", entities)
    facts: list[GraphFact] = []
    seen: set[tuple[str, str, str]] = set()
    for a, b in edges:
        for u, v in ((a, b), (b, a)):  # the stored direction of the relation
            for data in (g.get_edge_data(u, v) or {}).values():
                key = (u, v, data["relation"])
                if key in seen:
                    continue
                seen.add(key)
                facts.append(GraphFact(nodes[u]["name"], data["relation"], nodes[v]["name"], data["chunk_id"],
                                       data["document_id"], data["filename"], data["page"], data["sentence"]))
    return GraphResult(True, "connected entities found in the knowledge graph", entities, facts[:MAX_FACTS], paths)
