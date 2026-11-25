"""Which knowledge domains a question is about, and which domains an answer drew from.

Deterministic, no model involved:
- ``detected``: domains whose name or alias appears in the question as a whole word or phrase
  (case-insensitive, a trailing plural "s" tolerated). Longer, more specific matches win: a
  subdomain match hides its ancestors' weaker matches only when they matched the same words.
- ``sources``: domains of the documents the answer's excerpts came from, with counts.

Both are restricted to the domains the caller may see. Detection never changes what is
retrieved; scoping a question to a domain is an explicit ``domain_id`` choice of the caller.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import KnowledgeDomain
from .taxonomy import TaxonomyService


def _pattern(term: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in re.findall(r"[\w&]+", term.casefold())]
    if not words:
        return re.compile(r"(?!x)x")
    words[-1] += "s?"
    return re.compile(r"(?<![\w])" + r"[\s\-_/]+".join(words) + r"(?![\w])")


def detect_domains(query: str, domains: Iterable[KnowledgeDomain], info: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    text = query.casefold()
    found: list[dict[str, Any]] = []
    for d in domains:
        if not info.get(d.id, {}).get("effective_enabled", d.enabled):
            continue
        best = None
        for term in [d.name, *(d.aliases or [])]:
            m = _pattern(term).search(text)
            if m and (best is None or len(m.group(0)) > len(best[1])):
                best = (term, m.group(0), m.start())
        if best:
            found.append({"domain_id": d.id, "key": d.key, "name": d.name, "path": info[d.id]["path"],
                          "matched": best[0], "_span": (best[2], best[2] + len(best[1]))})
    # Drop an ancestor that matched exactly the same words as one of its descendants.
    ids = {f["domain_id"]: f for f in found}
    keep = []
    for f in found:
        shadowed = any(
            other is not f and f["name"] in other["path"][:-1] and other["_span"] == f["_span"]
            for other in ids.values()
        )
        if not shadowed:
            keep.append(f)
    keep.sort(key=lambda f: (-len(f["path"]), f["_span"][0]))
    return [{k: v for k, v in f.items() if k != "_span"} for f in keep]


def knowledge_areas(
    session: Session, tenant_id: str, query: str, excerpt_domain_ids: list[list[str]],
    visible_domain_ids: set[str] | None, scope_domain_id: str | None = None,
) -> dict[str, Any]:
    taxonomy = TaxonomyService(session, tenant_id)
    domains = taxonomy.domains()
    info = taxonomy.domain_tree_info(domains)
    visible = [d for d in domains if visible_domain_ids is None or d.id in visible_domain_ids]
    by_id = {d.id: d for d in domains}
    counts: dict[str, int] = {}
    for doc_domains in excerpt_domain_ids:
        for did in dict.fromkeys(doc_domains):
            counts[did] = counts.get(did, 0) + 1
    sources = [
        {"domain_id": did, "key": by_id[did].key, "name": by_id[did].name, "path": info[did]["path"], "excerpts": n}
        for did, n in sorted(counts.items(), key=lambda x: (-x[1], by_id[x[0]].name if x[0] in by_id else ""))
        if did in by_id and (visible_domain_ids is None or did in visible_domain_ids)
    ]
    scope = None
    if scope_domain_id and scope_domain_id in by_id:
        d = by_id[scope_domain_id]
        scope = {"domain_id": d.id, "key": d.key, "name": d.name, "path": info[d.id]["path"]}
    return {"detected": detect_domains(query, visible, info), "sources": sources, "scope": scope}


def domain_document_ids(session: Session, tenant_id: str, domain_id: str) -> set[str]:
    """Documents classified in ``domain_id`` or any of its subdomains (classification only; the
    caller intersects this with what the principal may read)."""
    from .db.models import DocumentDomain

    taxonomy = TaxonomyService(session, tenant_id)
    taxonomy.get_domain(domain_id)
    subtree = taxonomy.descendant_ids(domain_id)
    return set(session.scalars(select(DocumentDomain.document_id).where(DocumentDomain.domain_id.in_(subtree))))
