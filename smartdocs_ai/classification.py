"""Document classification: knowledge domains, document type, external ID and custom metadata.

Classification is document-level, so it applies to every version of a document. SQL is the
source of truth. Child-chunk vectors carry *references* (IDs, never names) so retrieval can
filter by them, and a classification change patches the vector metadata in place: no
re-parsing, re-chunking or re-embedding. Renaming a domain changes nothing in the index.

Provenance: every domain assignment records its ``source`` (manual / api / import / rule),
optional ``confidence``, ``assigned_by`` and timestamps. An unchanged assignment keeps its
original provenance; a changed one is re-attributed. Every change is written to the audit log
with a before/after snapshot (see :meth:`ClassificationService.history`).

Status: ``unclassified`` (no domain), ``classified`` (at least one domain) or
``needs_classification`` (explicitly flagged, e.g. for review, regardless of current domains).
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import (
    AuditEvent,
    ClassificationRole,
    ClassificationSource,
    ClassificationStatus,
    Document,
    DocumentDomain,
    DocumentFieldValue,
    DocumentStatus,
    DocumentType,
    IndexRecord,
    IndexStatus,
    KnowledgeDomain,
    MetadataField,
)
from .errors import AppError, ConflictError, NotFoundError, VectorIndexError
from .taxonomy import TaxonomyService
from .vector_store import VectorIndex

logger = logging.getLogger(__name__)

MAX_DOMAINS_PER_DOCUMENT = 50
CLASSIFICATION_ACTIONS = ("document.classification_updated", "document.classification_cleared")
SYNC_BATCH = 500

# Keys this module owns in vector metadata. Always written together (None removes a key).
VECTOR_TAXONOMY_KEYS = ("domain_ids", "primary_domain_id", "document_type_id", "external_id", "classification_revision")


def vector_taxonomy_refs(session: Session, doc: Document) -> dict[str, Any]:
    """The taxonomy references stored on every indexed chunk of ``doc``."""
    rows = session.execute(
        select(DocumentDomain.domain_id, DocumentDomain.role).where(DocumentDomain.document_id == doc.id)
        .order_by(DocumentDomain.created_at, DocumentDomain.domain_id)
    ).all()
    domain_ids = [d for d, _ in rows]
    primary = next((d for d, role in rows if role == ClassificationRole.PRIMARY), None)
    return {
        "domain_ids": domain_ids or None,  # Chroma rejects empty lists; None removes the key
        "primary_domain_id": primary,
        "document_type_id": doc.document_type_id,
        "external_id": doc.external_id,
        "classification_revision": doc.classification_revision,
    }


def index_metadata_stale(doc: Document) -> bool:
    return doc.status == DocumentStatus.INDEXED and doc.indexed_classification_revision != doc.classification_revision


def document_summaries(session: Session, tenant_id: str, docs: list[Document]) -> dict[str, dict[str, Any]]:
    """Classification summary per document for list views: domains (with names) and document type."""
    ids = [d.id for d in docs]
    out: dict[str, dict[str, Any]] = {d.id: {"domains": [], "document_type": None} for d in docs}
    if not ids:
        return out
    rows = session.execute(
        select(DocumentDomain.document_id, DocumentDomain.role, KnowledgeDomain.id, KnowledgeDomain.key,
               KnowledgeDomain.name, KnowledgeDomain.parent_id)
        .join(KnowledgeDomain, KnowledgeDomain.id == DocumentDomain.domain_id)
        .where(DocumentDomain.document_id.in_(ids))
        .order_by(DocumentDomain.document_id, DocumentDomain.role, KnowledgeDomain.name)
    ).all()
    for doc_id, role, did, key, name, parent_id in rows:
        out[doc_id]["domains"].append({"domain_id": did, "key": key, "name": name, "role": role, "parent_id": parent_id})
    type_ids = {d.document_type_id for d in docs if d.document_type_id}
    if type_ids:
        types = {t.id: t for t in session.scalars(
            select(DocumentType).where(DocumentType.id.in_(type_ids), DocumentType.tenant_id == tenant_id)
        )}
        for d in docs:
            t = types.get(d.document_type_id)
            if t is not None:
                out[d.id]["document_type"] = {"id": t.id, "key": t.key, "name": t.name}
    return out


class ClassificationService:
    def __init__(self, session: Session, tenant_id: str, actor: str = "local", index: VectorIndex | None = None):
        self.session = session
        self.tenant_id = tenant_id
        self.actor = actor
        self.index = index
        self.taxonomy = TaxonomyService(session, tenant_id, actor)

    # ================================================================== reads

    def get_document(self, document_id: str, *, live: bool = False) -> Document:
        doc = self.session.get(Document, document_id)
        if doc is None or doc.tenant_id != self.tenant_id:
            raise NotFoundError(f"Document {document_id} not found")
        if live and doc.status == DocumentStatus.DELETED:
            raise ConflictError(f"Document {document_id} is deleted; its classification cannot change",
                                code="document_deleted")
        return doc

    def view(self, document_id: str) -> dict[str, Any]:
        doc = self.get_document(document_id)
        domains = self.taxonomy.domains()
        by_id = {d.id: d for d in domains}
        info = self.taxonomy.domain_tree_info(domains)
        assignments = list(self.session.scalars(
            select(DocumentDomain).where(DocumentDomain.document_id == doc.id)
            .order_by(DocumentDomain.role, DocumentDomain.created_at)
        ))
        fields = {f.id: f for f in self.taxonomy.metadata_fields()}
        values = list(self.session.scalars(select(DocumentFieldValue).where(DocumentFieldValue.document_id == doc.id)))
        dt = self.session.get(DocumentType, doc.document_type_id) if doc.document_type_id else None
        return {
            "document_id": doc.id,
            "status": doc.classification_status,
            "revision": doc.classification_revision,
            "indexed_revision": doc.indexed_classification_revision,
            "index_metadata_stale": index_metadata_stale(doc),
            "domains": [
                {
                    "domain_id": a.domain_id, "key": by_id[a.domain_id].key, "name": by_id[a.domain_id].name,
                    "path": info[a.domain_id]["path"], "enabled": info[a.domain_id]["effective_enabled"],
                    "role": a.role, "source": a.source, "confidence": a.confidence, "assigned_by": a.assigned_by,
                    "assigned_at": a.created_at, "updated_at": a.updated_at,
                }
                for a in assignments if a.domain_id in by_id
            ],
            "document_type": {"id": dt.id, "key": dt.key, "name": dt.name, "enabled": dt.enabled} if dt else None,
            "external_id": doc.external_id,
            "metadata": [
                {
                    "field_id": v.field_id, "key": fields[v.field_id].key, "label": fields[v.field_id].label,
                    "field_type": fields[v.field_id].field_type, "value": v.value, "updated_by": v.updated_by,
                    "updated_at": v.updated_at,
                }
                for v in sorted(values, key=lambda v: (fields[v.field_id].position, fields[v.field_id].label))
                if v.field_id in fields
            ],
        }

    def history(self, document_id: str, limit: int = 50) -> list[AuditEvent]:
        doc = self.get_document(document_id)
        return list(self.session.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == self.tenant_id, AuditEvent.entity_type == "document",
                AuditEvent.entity_id == doc.id, AuditEvent.action.in_(CLASSIFICATION_ACTIONS),
            ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit)
        ))

    # ================================================================== upload scope

    def resolve_upload_scope(self, primary_domain_id: str | None, subdomain_id: str | None) -> str | None:
        """Validate an uploader's scope choice and return the domain to assign as primary: the
        subdomain when one is chosen (it implies its parent), else the top-level domain; ``None`` =
        unclassified. Runs before anything is stored, so an invalid choice rejects the whole upload.

        Rules: the primary must be a top-level domain of *this* tenant (other tenants' IDs are
        indistinguishable from unknown ones); a subdomain needs a primary and must sit under it; both
        must be enabled, including every ancestor."""
        primary_domain_id = (primary_domain_id or "").strip() or None
        subdomain_id = (subdomain_id or "").strip() or None
        if primary_domain_id is None:
            if subdomain_id is not None:
                raise AppError("Choose the primary knowledge domain before a subdomain", code="subdomain_without_primary")
            return None
        domains = self.taxonomy.domains()
        by_id = {d.id: d for d in domains}
        info = self.taxonomy.domain_tree_info(domains)
        for did in filter(None, (primary_domain_id, subdomain_id)):
            if did not in by_id:
                raise AppError(f"Knowledge domain {did} does not exist in this workspace", code="invalid_domain",
                               domain_id=did)
        primary = by_id[primary_domain_id]
        if primary.parent_id is not None:
            raise AppError(f"{primary.name!r} is a subdomain; choose a top-level domain as the primary domain",
                           code="primary_not_top_level", domain_id=primary.id)
        chosen = primary
        if subdomain_id is not None:
            if subdomain_id == primary_domain_id or primary_domain_id not in self._ancestors(by_id, subdomain_id):
                raise AppError(f"{by_id[subdomain_id].name!r} is not a subdomain of {primary.name!r}",
                               code="invalid_subdomain", domain_id=subdomain_id)
            chosen = by_id[subdomain_id]
        if not info[chosen.id]["effective_enabled"]:
            raise AppError(f"Knowledge domain {chosen.name!r} is disabled", code="domain_disabled", domain_id=chosen.id)
        return chosen.id

    @staticmethod
    def _ancestors(by_id: dict[str, KnowledgeDomain], domain_id: str) -> list[str]:
        out, seen, current = [], set(), by_id.get(domain_id)
        while current is not None and current.parent_id and current.parent_id not in seen:
            seen.add(current.parent_id)
            out.append(current.parent_id)
            current = by_id.get(current.parent_id)
        return out

    def apply_upload_scope(self, document_id: str, domain_id: str) -> None:
        """Classify a *newly created* document with the uploader's (already validated) scope, with
        provenance ``source=upload``. The caller guarantees the document is new, so no existing
        classification is ever overwritten."""
        self.update(document_id, {"domains": [{"domain_id": domain_id, "role": ClassificationRole.PRIMARY}]},
                    source=ClassificationSource.UPLOAD)

    # ================================================================== writes

    def update(self, document_id: str, changes: dict[str, Any], source: str = ClassificationSource.MANUAL) -> dict[str, Any]:
        """Apply the fields present in ``changes``; returns ``{"index_sync": {...}}`` details."""
        try:
            source = ClassificationSource(source).value
        except ValueError:
            raise AppError(f"Unknown classification source {source!r}", code="invalid_source") from None
        doc = self.get_document(document_id, live=True)
        before = self._snapshot(doc)
        refs_changed = False

        if "domains" in changes and changes["domains"] is not None:
            refs_changed |= self._apply_domains(doc, changes["domains"], source)
        if "document_type_id" in changes:
            refs_changed |= self._apply_document_type(doc, changes["document_type_id"])
        if "external_id" in changes:
            refs_changed |= self._apply_external_id(doc, changes["external_id"])
        if "metadata" in changes and changes["metadata"] is not None:
            self._apply_metadata(doc, changes["metadata"])

        self.session.flush()
        has_domains = self.session.scalar(
            select(DocumentDomain.id).where(DocumentDomain.document_id == doc.id).limit(1)
        ) is not None
        flag = changes.get("needs_classification")
        if flag is True or (
            flag is None and "domains" not in changes and doc.classification_status == ClassificationStatus.NEEDS_CLASSIFICATION
        ):
            doc.classification_status = ClassificationStatus.NEEDS_CLASSIFICATION
        else:
            doc.classification_status = ClassificationStatus.CLASSIFIED if has_domains else ClassificationStatus.UNCLASSIFIED

        if refs_changed:
            doc.classification_revision += 1
        after = self._snapshot(doc)
        if after != before:
            self.session.add(AuditEvent(
                tenant_id=self.tenant_id, actor=self.actor, action="document.classification_updated",
                entity_type="document", entity_id=doc.id,
                details={"source": source, "before": before, "after": after, "revision": doc.classification_revision},
            ))
        self.session.commit()
        sync = self.sync_index(doc) if refs_changed else {"attempted": False, "synced": not index_metadata_stale(doc),
                                                           "chunks_updated": 0}
        return {"index_sync": sync}

    def clear_for_deleted(self, doc: Document) -> dict[str, Any]:
        """Remove a deleted document's domain assignments, metadata values and type reference so the
        taxonomy entries they pointed at can be changed or deleted. Returns the removed snapshot
        (recorded in the audit log by the caller's transaction)."""
        snapshot = self._snapshot(doc)
        removed = bool(snapshot["domains"] or snapshot["metadata"] or snapshot["document_type_id"])
        for row in self.session.scalars(select(DocumentDomain).where(DocumentDomain.document_id == doc.id)):
            self.session.delete(row)
        for row in self.session.scalars(select(DocumentFieldValue).where(DocumentFieldValue.document_id == doc.id)):
            self.session.delete(row)
        doc.document_type_id = None
        if removed:
            self.session.add(AuditEvent(
                tenant_id=self.tenant_id, actor=self.actor, action="document.classification_cleared",
                entity_type="document", entity_id=doc.id, details={"reason": "document_deleted", "before": snapshot},
            ))
        return snapshot

    # ================================================================== index sync

    def sync_index(self, doc: Document) -> dict[str, Any]:
        """Patch the taxonomy references on the document's served vectors and verify them.

        SQL is already committed; if Chroma fails the document is left marked stale
        (``indexed_classification_revision`` behind) and the sync can be retried, or happens
        automatically on the next reindex.
        """
        result = {"attempted": False, "synced": False, "chunks_updated": 0}
        if self.index is None or doc.status != DocumentStatus.INDEXED or not doc.current_version_id:
            result["synced"] = not index_metadata_stale(doc)
            return result
        ids = list(self.session.scalars(
            select(IndexRecord.chunk_id).where(
                IndexRecord.document_version_id == doc.current_version_id,
                IndexRecord.collection_name == self.index.collection_name,
                IndexRecord.status == IndexStatus.INDEXED,
            )
        ))
        patch = vector_taxonomy_refs(self.session, doc)
        result["attempted"] = True
        try:
            for start in range(0, len(ids), SYNC_BATCH):
                self.index.update_metadata(ids[start:start + SYNC_BATCH], patch)
            stored = self.index.metadata_for(ids)
            mismatched = [cid for cid in ids if stored.get(cid, {}).get("classification_revision") != doc.classification_revision]
        except Exception:
            logger.warning("Vector metadata sync failed for document %s", doc.id, exc_info=True)
            return result
        if mismatched:
            logger.warning("Vector metadata sync left %d chunks of document %s behind", len(mismatched), doc.id)
            return result
        doc.indexed_classification_revision = doc.classification_revision
        self.session.commit()
        result.update(synced=True, chunks_updated=len(ids))
        return result

    def sync_or_raise(self, document_id: str) -> dict[str, Any]:
        doc = self.get_document(document_id, live=True)
        result = self.sync_index(doc)
        if result["attempted"] and not result["synced"]:
            raise VectorIndexError("Vector metadata update failed; the classification is saved and the sync can be "
                                   "retried", document_id=doc.id)
        return result

    # ================================================================== helpers

    def _apply_domains(self, doc: Document, items: list[dict[str, Any]], source: str) -> bool:
        if len(items) > MAX_DOMAINS_PER_DOCUMENT:
            raise AppError(f"A document can have at most {MAX_DOMAINS_PER_DOCUMENT} domains", code="too_many_domains")
        ids = [i["domain_id"] for i in items]
        if len(ids) != len(set(ids)):
            raise AppError("Each domain can be assigned only once", code="duplicate_domain")
        roles = [i.get("role") or ClassificationRole.SECONDARY for i in items]
        for role in roles:
            if role not in (ClassificationRole.PRIMARY, ClassificationRole.SECONDARY):
                raise AppError(f"Unknown role {role!r}: use primary or secondary", code="invalid_role")
        if roles.count(ClassificationRole.PRIMARY) > 1:
            raise AppError("At most one domain can be primary", code="multiple_primary_domains")

        domains = self.taxonomy.domains()
        by_id = {d.id: d for d in domains}
        info = self.taxonomy.domain_tree_info(domains)
        existing = {a.domain_id: a for a in self.session.scalars(
            select(DocumentDomain).where(DocumentDomain.document_id == doc.id)
        )}
        for item in items:
            did = item["domain_id"]
            if did not in by_id:
                raise AppError(f"Knowledge domain {did} does not exist in this workspace", code="invalid_domain",
                               domain_id=did)
            if did not in existing and not info[did]["effective_enabled"]:
                raise AppError(f"Knowledge domain {by_id[did].name!r} is disabled", code="domain_disabled",
                               domain_id=did)

        before = {(d, a.role) for d, a in existing.items()}
        for item, role in zip(items, roles):
            did, confidence = item["domain_id"], item.get("confidence")
            if confidence is not None and not 0 <= float(confidence) <= 1:
                raise AppError("confidence must be between 0 and 1", code="invalid_confidence")
            current = existing.pop(did, None)
            if current is None:
                self.session.add(DocumentDomain(
                    tenant_id=self.tenant_id, document_id=doc.id, domain_id=did, role=role, source=source,
                    confidence=confidence, assigned_by=self.actor,
                ))
            elif current.role != role or (confidence is not None and confidence != current.confidence):
                # A correction: re-attribute it. Unchanged assignments keep their provenance.
                current.role, current.source, current.assigned_by = role, source, self.actor
                if confidence is not None:
                    current.confidence = confidence
        for removed in existing.values():
            self.session.delete(removed)
        return before != {(i["domain_id"], r) for i, r in zip(items, roles)}

    def _apply_document_type(self, doc: Document, type_id: str | None) -> bool:
        if type_id == doc.document_type_id:
            return False
        if type_id is not None:
            dt = self.session.get(DocumentType, type_id)
            if dt is None or dt.tenant_id != self.tenant_id:
                raise AppError(f"Document type {type_id} does not exist in this workspace", code="invalid_document_type")
            if not dt.enabled:
                raise AppError(f"Document type {dt.name!r} is disabled", code="document_type_disabled")
        doc.document_type_id = type_id
        return True

    def _apply_external_id(self, doc: Document, external_id: str | None) -> bool:
        value = (external_id or "").strip() or None
        if value is not None and len(value) > 255:
            raise AppError("External ID must be at most 255 characters", code="invalid_external_id")
        if value == doc.external_id:
            return False
        if value is not None:
            clash = self.session.scalar(
                select(Document.id).where(
                    Document.tenant_id == self.tenant_id, Document.external_id == value, Document.id != doc.id,
                    Document.status != DocumentStatus.DELETED,
                ).limit(1)
            )
            if clash:
                raise ConflictError(f"Another document already has external ID {value!r}",
                                    code="duplicate_external_id", document_id=clash)
        doc.external_id = value
        return True

    def _apply_metadata(self, doc: Document, values: dict[str, Any]) -> None:
        fields = {f.key: f for f in self.session.scalars(
            select(MetadataField).where(MetadataField.tenant_id == self.tenant_id)
        )}
        existing = {v.field_id: v for v in self.session.scalars(
            select(DocumentFieldValue).where(DocumentFieldValue.document_id == doc.id)
        )}
        unknown = sorted(k for k in values if k not in fields)
        if unknown:
            raise AppError(f"Unknown metadata field(s): {', '.join(unknown)}", code="unknown_metadata_field",
                           fields=unknown)
        for key, raw in values.items():
            field = fields[key]
            current = existing.get(field.id)
            if raw is None:
                if current is not None:
                    self.session.delete(current)
                continue
            value = TaxonomyService.validate_field_value(field, raw)
            if current is not None and current.value == value:
                continue
            if not field.enabled:
                raise AppError(f"Metadata field {field.label!r} is disabled", code="metadata_field_disabled",
                               field=field.key)
            if current is None:
                self.session.add(DocumentFieldValue(
                    tenant_id=self.tenant_id, document_id=doc.id, field_id=field.id, value=value,
                    updated_by=self.actor,
                ))
            else:
                current.value, current.updated_by = value, self.actor

    def _snapshot(self, doc: Document) -> dict[str, Any]:
        self.session.flush()
        domains = self.session.execute(
            select(DocumentDomain.domain_id, DocumentDomain.role, DocumentDomain.source)
            .where(DocumentDomain.document_id == doc.id).order_by(DocumentDomain.domain_id)
        ).all()
        values = self.session.execute(
            select(MetadataField.key, DocumentFieldValue.value)
            .join(MetadataField, MetadataField.id == DocumentFieldValue.field_id)
            .where(DocumentFieldValue.document_id == doc.id).order_by(MetadataField.key)
        ).all()
        return {
            "status": doc.classification_status,
            "domains": [{"domain_id": d, "role": r, "source": s} for d, r, s in domains],
            "document_type_id": doc.document_type_id,
            "external_id": doc.external_id,
            "metadata": {k: v for k, v in values},
        }
