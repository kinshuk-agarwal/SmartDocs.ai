"""Tenant-configurable taxonomy: knowledge domains, document types and custom metadata fields.

Nothing here is a fixed category list. The starter templates below are *data* that is copied
into a tenant once (when the tenant is first initialised, see :func:`seed_tenant_taxonomy`) or
on request (``POST /taxonomy/templates/apply``). After that every entry belongs to the tenant:
it can be renamed, described, aliased, disabled, moved, nested or deleted (when unused).

Validation rules (all scoped to one tenant):
- ``key``: stable identifier, ``[a-z0-9][a-z0-9_.-]*``, unique per tenant and kind.
- domain ``name``: unique among siblings (case-insensitive); document type / field names unique
  per tenant.
- aliases: unique across all names and aliases of the same kind (they are lookup terms).
- ``external_id``: optional, unique per tenant and kind.
- hierarchy: a parent must exist in the same tenant, a domain cannot be its own ancestor, and
  depth is limited to :data:`MAX_DOMAIN_DEPTH`.
- deletion: refused while an entry is referenced (documents, subdomains, field values). Disable
  it instead, which keeps existing classifications intact.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.base import utcnow
from .db.models import (
    AuditEvent,
    Document,
    DocumentDomain,
    DocumentFieldValue,
    DocumentStatus,
    DocumentType,
    KnowledgeDomain,
    MetadataField,
    MetadataFieldType,
    Tenant,
)
from .errors import AppError, ConflictError, NotFoundError

MAX_DOMAIN_DEPTH = 5  # a top-level domain has depth 1
MAX_NAME_LENGTH = 120
MAX_DESCRIPTION_LENGTH = 2000
MAX_ALIASES = 20
MAX_KEY_LENGTH = 64
MAX_EXTERNAL_ID_LENGTH = 255
MAX_ENUM_OPTIONS = 100
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")

# --------------------------------------------------------------------------- starter templates


@dataclass(frozen=True)
class TemplateNode:
    key: str
    name: str
    description: str
    aliases: tuple[str, ...] = ()
    children: tuple["TemplateNode", ...] = ()


def _node(key: str, name: str, description: str, aliases: tuple[str, ...] = (), children=()) -> TemplateNode:
    return TemplateNode(key=key, name=name, description=description, aliases=aliases, children=tuple(children))


# Generic starting points, not an enterprise-specific taxonomy. Technical documentation is
# classified by purpose (architecture vs operations), and compliance starts inside
# Security & Compliance; tenants add their own domains as needed.
DOMAIN_TEMPLATES: tuple[TemplateNode, ...] = (
    _node("architectural", "Architectural",
          "How systems are designed and fit together: architecture, applications and services, APIs and "
          "integrations, dependencies and design decisions.",
          ("architecture",),
          [
              _node("architectural.system_architecture", "System architecture",
                    "Overall structure of systems, components and their interactions."),
              _node("architectural.applications_and_services", "Applications and services",
                    "Individual applications, services and what they do."),
              _node("architectural.apis_and_integrations", "APIs and integrations",
                    "Interfaces, contracts and integrations between systems.", ("api", "integrations")),
              _node("architectural.dependencies", "Dependencies",
                    "Upstream and downstream dependencies, libraries and platforms."),
              _node("architectural.design_decisions", "Design decisions",
                    "Decision records and the reasoning behind design choices.", ("adr",)),
          ]),
    _node("operational", "Operational",
          "How systems are run: SOPs and runbooks, deployments and maintenance, incident management and "
          "operational workflows.",
          ("operations",),
          [
              _node("operational.sops_and_runbooks", "SOPs and runbooks",
                    "Standard operating procedures and step-by-step runbooks.", ("sop", "runbooks")),
              _node("operational.deployments_and_maintenance", "Deployments and maintenance",
                    "Releases, deployments, upgrades and routine maintenance."),
              _node("operational.incident_management", "Incident management",
                    "Incident response, escalation and post-incident reviews.", ("incidents",)),
              _node("operational.operational_workflows", "Operational workflows",
                    "Recurring operational processes and hand-offs."),
          ]),
    _node("security_and_compliance", "Security & Compliance",
          "Protecting systems and meeting obligations: identity and access management, security policies and "
          "controls, regulatory requirements, audits and risk management.",
          ("security", "compliance"),
          [
              _node("security_and_compliance.identity_and_access_management", "Identity and access management",
                    "Authentication, authorisation, identities and access reviews.", ("iam",)),
              _node("security_and_compliance.security_policies_and_controls", "Security policies and controls",
                    "Security policies, standards and the controls that implement them."),
              _node("security_and_compliance.regulatory_requirements", "Regulatory requirements",
                    "Laws, regulations and contractual obligations that apply."),
              _node("security_and_compliance.audits_and_risk_management", "Audits and risk management",
                    "Audit evidence, findings, risk assessments and treatment."),
          ]),
    _node("business", "Business",
          "Why and for whom the work is done: business requirements, processes, stakeholders and ownership, "
          "objectives and policies.",
          (),
          [
              _node("business.business_requirements", "Business requirements",
                    "What the business needs from a system or change."),
              _node("business.business_processes", "Business processes",
                    "How the business operates end to end."),
              _node("business.stakeholders_and_ownership", "Stakeholders and ownership",
                    "Who owns, uses and decides about a system or process."),
              _node("business.business_objectives_and_policies", "Business objectives and policies",
                    "Goals, priorities and business-level policies."),
          ]),
)
TEMPLATES_BY_KEY = {t.key: t for t in DOMAIN_TEMPLATES}

# Generic, editable starter document types (what kind of document, independent of domain).
DOCUMENT_TYPE_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    ("policy", "Policy", "A rule or principle the organisation has adopted."),
    ("standard", "Standard", "Mandatory requirements that implement a policy."),
    ("procedure", "Procedure", "Step-by-step instructions for a task."),
    ("runbook", "Runbook", "Operational instructions for running or recovering a system."),
    ("design_document", "Design document", "Describes a design, architecture or decision."),
    ("requirements", "Requirements", "What a system or change must do."),
    ("reference", "Reference", "Background or reference material."),
)


# --------------------------------------------------------------------------- helpers


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return (slug or "item")[:MAX_KEY_LENGTH]


def _fold(value: str) -> str:
    return " ".join(value.split()).casefold()


def _clean_name(value: str | None, what: str = "Name") -> str:
    name = " ".join((value or "").split())
    if not name:
        raise AppError(f"{what} is required", code="name_required")
    if len(name) > MAX_NAME_LENGTH:
        raise AppError(f"{what} must be at most {MAX_NAME_LENGTH} characters", code="name_too_long")
    return name


def _clean_description(value: str | None) -> str | None:
    text = (value or "").strip()
    if len(text) > MAX_DESCRIPTION_LENGTH:
        raise AppError(f"Description must be at most {MAX_DESCRIPTION_LENGTH} characters", code="description_too_long")
    return text or None


def _clean_key(value: str) -> str:
    key = value.strip().lower()
    if not key or len(key) > MAX_KEY_LENGTH or not KEY_RE.match(key):
        raise AppError(
            "Key must be 1-64 characters: lower-case letters, digits, '_', '.' or '-', starting with a letter or digit",
            code="invalid_key",
        )
    return key


def _clean_external_id(value: str | None) -> str | None:
    ext = (value or "").strip()
    if len(ext) > MAX_EXTERNAL_ID_LENGTH:
        raise AppError(f"External ID must be at most {MAX_EXTERNAL_ID_LENGTH} characters", code="invalid_external_id")
    return ext or None


def _clean_aliases(values: Iterable[str] | None, own_name: str) -> list[str]:
    out: list[str] = []
    seen = {_fold(own_name)}
    for raw in values or []:
        alias = " ".join(str(raw).split())
        if not alias:
            continue
        if len(alias) > MAX_NAME_LENGTH:
            raise AppError(f"Alias must be at most {MAX_NAME_LENGTH} characters", code="invalid_alias")
        if _fold(alias) in seen:
            continue  # duplicate of the name or of another alias of this entry
        seen.add(_fold(alias))
        out.append(alias)
    if len(out) > MAX_ALIASES:
        raise AppError(f"At most {MAX_ALIASES} aliases are allowed", code="too_many_aliases")
    return out


# --------------------------------------------------------------------------- service


class TaxonomyService:
    def __init__(self, session: Session, tenant_id: str, actor: str = "local"):
        self.session = session
        self.tenant_id = tenant_id
        self.actor = actor

    # ================================================================== domains: reads

    def domains(self) -> list[KnowledgeDomain]:
        return list(self.session.scalars(
            select(KnowledgeDomain).where(KnowledgeDomain.tenant_id == self.tenant_id)
            .order_by(KnowledgeDomain.position, KnowledgeDomain.name)
        ))

    def get_domain(self, domain_id: str) -> KnowledgeDomain:
        domain = self.session.get(KnowledgeDomain, domain_id)
        if domain is None or domain.tenant_id != self.tenant_id:
            raise NotFoundError(f"Knowledge domain {domain_id} not found", code="domain_not_found")
        return domain

    def domain_usage(self, access_condition=None) -> dict[str, int]:
        """Live documents directly assigned to each domain (only readable ones with ``access_condition``)."""
        extra = [access_condition] if access_condition is not None else []
        return dict(self.session.execute(
            select(DocumentDomain.domain_id, func.count())
            .join(Document, Document.id == DocumentDomain.document_id)
            .where(DocumentDomain.tenant_id == self.tenant_id, Document.status != DocumentStatus.DELETED, *extra)
            .group_by(DocumentDomain.domain_id)
        ).all())

    def domain_tree_info(self, domains: list[KnowledgeDomain] | None = None) -> dict[str, dict[str, Any]]:
        """depth, path (names from the root) and effective_enabled (self and all ancestors enabled)."""
        domains = domains if domains is not None else self.domains()
        by_id = {d.id: d for d in domains}
        info: dict[str, dict[str, Any]] = {}

        def resolve(d: KnowledgeDomain, guard: int = 0) -> dict[str, Any]:
            if d.id in info:
                return info[d.id]
            parent = by_id.get(d.parent_id) if d.parent_id else None
            if parent is None or guard > MAX_DOMAIN_DEPTH * 4:
                result = {"depth": 1, "path": [d.name], "effective_enabled": d.enabled}
            else:
                p = resolve(parent, guard + 1)
                result = {"depth": p["depth"] + 1, "path": [*p["path"], d.name],
                          "effective_enabled": d.enabled and p["effective_enabled"]}
            info[d.id] = result
            return result

        for d in domains:
            resolve(d)
        return info

    def descendant_ids(self, domain_id: str, domains: list[KnowledgeDomain] | None = None) -> set[str]:
        """``domain_id`` and every domain below it."""
        domains = domains if domains is not None else self.domains()
        children: dict[str | None, list[str]] = {}
        for d in domains:
            children.setdefault(d.parent_id, []).append(d.id)
        out, stack = set(), [domain_id]
        while stack:
            current = stack.pop()
            if current in out:
                continue
            out.add(current)
            stack.extend(children.get(current, []))
        return out

    # ================================================================== domains: writes

    def create_domain(
        self, *, name: str, key: str | None = None, description: str | None = None,
        aliases: list[str] | None = None, parent_id: str | None = None, enabled: bool = True,
        external_id: str | None = None, position: int | None = None, template_key: str | None = None,
        commit: bool = True,
    ) -> KnowledgeDomain:
        name = _clean_name(name)
        domains = self.domains()
        parent = self._validate_parent(None, parent_id, domains) if parent_id else None
        self._check_sibling_name(name, parent.id if parent else None, None, domains)
        key = self._unique_key(key, name, domains)
        aliases = _clean_aliases(aliases, name)
        self._check_aliases(name, aliases, None, domains)
        external_id = self._check_external_id(_clean_external_id(external_id), None, domains)
        if position is None:
            siblings = [d.position for d in domains if d.parent_id == (parent.id if parent else None)]
            position = (max(siblings) + 1) if siblings else 0
        domain = KnowledgeDomain(
            tenant_id=self.tenant_id, key=key, name=name, description=_clean_description(description),
            aliases=aliases, parent_id=parent.id if parent else None, enabled=enabled, position=position,
            template_key=template_key, external_id=external_id,
        )
        self.session.add(domain)
        self.session.flush()
        self._audit("taxonomy.domain_created", "knowledge_domain", domain.id, self._domain_snapshot(domain))
        if commit:
            self.session.commit()
        return domain

    def update_domain(self, domain_id: str, changes: dict[str, Any]) -> KnowledgeDomain:
        """Apply the given fields (only keys present in ``changes``)."""
        domain = self.get_domain(domain_id)
        before = self._domain_snapshot(domain)
        domains = self.domains()
        others = [d for d in domains if d.id != domain.id]

        name = _clean_name(changes["name"]) if "name" in changes else domain.name
        parent_id = changes["parent_id"] if "parent_id" in changes else domain.parent_id
        if "parent_id" in changes and parent_id != domain.parent_id:
            parent = self._validate_parent(domain, parent_id, domains) if parent_id else None
            parent_id = parent.id if parent else None
        if "name" in changes or "parent_id" in changes:
            self._check_sibling_name(name, parent_id, domain.id, domains)
        if "key" in changes and changes["key"] is not None:
            key = _clean_key(changes["key"])
            if key != domain.key and any(d.key == key for d in others):
                raise ConflictError(f"Another domain already uses the key {key!r}", code="duplicate_key")
            domain.key = key
        aliases = _clean_aliases(changes["aliases"], name) if "aliases" in changes else _clean_aliases(domain.aliases, name)
        self._check_aliases(name, aliases, domain.id, domains)
        if "external_id" in changes:
            domain.external_id = self._check_external_id(_clean_external_id(changes["external_id"]), domain.id, domains)
        if "description" in changes:
            domain.description = _clean_description(changes["description"])
        if "enabled" in changes and changes["enabled"] is not None:
            domain.enabled = bool(changes["enabled"])
        if "position" in changes and changes["position"] is not None:
            domain.position = int(changes["position"])
        if parent_id != domain.parent_id and "position" not in changes:
            siblings = [d.position for d in others if d.parent_id == parent_id]
            domain.position = (max(siblings) + 1) if siblings else 0
        domain.name, domain.parent_id, domain.aliases = name, parent_id, aliases
        after = self._domain_snapshot(domain)
        if after != before:
            self._audit("taxonomy.domain_updated", "knowledge_domain", domain.id, {"before": before, "after": after})
        self.session.commit()
        return domain

    def reorder_domains(self, parent_id: str | None, ordered_ids: list[str]) -> list[KnowledgeDomain]:
        domains = self.domains()
        if parent_id is not None:
            self.get_domain(parent_id)
        siblings = {d.id: d for d in domains if d.parent_id == parent_id}
        if len(ordered_ids) != len(set(ordered_ids)) or set(ordered_ids) != set(siblings):
            raise AppError(
                "ordered_ids must list every direct subdomain of the parent exactly once", code="invalid_order"
            )
        for position, did in enumerate(ordered_ids):
            siblings[did].position = position
        self._audit("taxonomy.domains_reordered", "knowledge_domain", parent_id or "root", {"ordered_ids": ordered_ids})
        self.session.commit()
        return [siblings[i] for i in ordered_ids]

    def delete_domain(self, domain_id: str) -> None:
        domain = self.get_domain(domain_id)
        children = self.session.scalar(
            select(func.count()).select_from(KnowledgeDomain).where(KnowledgeDomain.parent_id == domain.id)
        )
        if children:
            raise ConflictError(
                f"Domain {domain.name!r} has {children} subdomain(s); move or delete them first",
                code="domain_has_children", subdomains=int(children),
            )
        used = self.session.scalar(
            select(func.count()).select_from(DocumentDomain).where(DocumentDomain.domain_id == domain.id)
        )
        if used:
            raise ConflictError(
                f"Domain {domain.name!r} is assigned to {used} document(s); reclassify them or disable the domain "
                f"instead", code="domain_in_use", documents=int(used),
            )
        self._audit("taxonomy.domain_deleted", "knowledge_domain", domain.id, self._domain_snapshot(domain))
        self.session.delete(domain)
        self.session.commit()

    # ================================================================== templates

    def templates(self) -> list[dict[str, Any]]:
        present = {d.template_key for d in self.domains() if d.template_key}
        out = []
        for t in DOMAIN_TEMPLATES:
            keys = [t.key, *(c.key for c in t.children)]
            applied = sum(k in present for k in keys)
            out.append({
                "key": t.key, "name": t.name, "description": t.description, "aliases": list(t.aliases),
                "subdomains": [{"key": c.key, "name": c.name, "description": c.description} for c in t.children],
                "nodes_total": len(keys), "nodes_present": applied,
                "status": "applied" if applied == len(keys) else "partial" if applied else "not_applied",
            })
        return out

    def apply_templates(self, template_keys: list[str], *, commit: bool = True) -> dict[str, list[Any]]:
        """Copy template nodes the tenant does not have yet. Never modifies or re-creates existing entries
        other than adding missing ones; a node whose name clashes with an existing sibling is skipped."""
        unknown = [k for k in template_keys if k not in TEMPLATES_BY_KEY]
        if unknown:
            raise AppError(f"Unknown template(s): {', '.join(unknown)}", code="unknown_template")
        created: list[KnowledgeDomain] = []
        skipped: list[dict[str, str]] = []
        for key in dict.fromkeys(template_keys):
            template = TEMPLATES_BY_KEY[key]
            root = self._apply_node(template, None, created, skipped)
            for child in template.children:
                if root is None:
                    skipped.append({"template_key": child.key, "reason": "parent_missing"})
                    continue
                self._apply_node(child, root, created, skipped)
        if commit:
            self.session.commit()
        return {"created": created, "skipped": skipped}

    def _apply_node(self, node: TemplateNode, parent: KnowledgeDomain | None, created: list, skipped: list):
        existing = self.session.scalars(
            select(KnowledgeDomain).where(
                KnowledgeDomain.tenant_id == self.tenant_id, KnowledgeDomain.template_key == node.key
            )
        ).first()
        if existing is not None:
            return existing
        domains = self.domains()
        parent_id = parent.id if parent else None
        if any(d.parent_id == parent_id and _fold(d.name) == _fold(node.name) for d in domains):
            skipped.append({"template_key": node.key, "reason": "name_exists"})
            return next(d for d in domains if d.parent_id == parent_id and _fold(d.name) == _fold(node.name))
        taken = {_fold(n) for d in domains for n in (d.name, *d.aliases)}
        aliases = [a for a in node.aliases if _fold(a) not in taken]
        key = node.key if not any(d.key == node.key for d in domains) else None
        try:
            domain = self.create_domain(
                name=node.name, key=key, description=node.description, aliases=aliases, parent_id=parent_id,
                template_key=node.key, commit=False,
            )
        except AppError as exc:  # e.g. the name is already another domain's alias
            skipped.append({"template_key": node.key, "reason": exc.code})
            return None
        created.append(domain)
        return domain

    # ================================================================== document types

    def document_types(self) -> list[DocumentType]:
        return list(self.session.scalars(
            select(DocumentType).where(DocumentType.tenant_id == self.tenant_id)
            .order_by(DocumentType.position, DocumentType.name)
        ))

    def get_document_type(self, type_id: str) -> DocumentType:
        dt = self.session.get(DocumentType, type_id)
        if dt is None or dt.tenant_id != self.tenant_id:
            raise NotFoundError(f"Document type {type_id} not found", code="document_type_not_found")
        return dt

    def document_type_usage(self, access_condition=None) -> dict[str, int]:
        extra = [access_condition] if access_condition is not None else []
        return dict(self.session.execute(
            select(Document.document_type_id, func.count())
            .where(Document.tenant_id == self.tenant_id, Document.document_type_id.is_not(None),
                   Document.status != DocumentStatus.DELETED, *extra)
            .group_by(Document.document_type_id)
        ).all())

    def create_document_type(
        self, *, name: str, key: str | None = None, description: str | None = None,
        aliases: list[str] | None = None, enabled: bool = True, external_id: str | None = None,
        template_key: str | None = None, commit: bool = True,
    ) -> DocumentType:
        name = _clean_name(name)
        existing = self.document_types()
        if any(_fold(t.name) == _fold(name) for t in existing):
            raise ConflictError(f"A document type named {name!r} already exists", code="duplicate_name")
        key = self._unique_key(key, name, existing)
        aliases = _clean_aliases(aliases, name)
        self._check_aliases(name, aliases, None, existing, kind="document type")
        external_id = self._check_external_id(_clean_external_id(external_id), None, existing, kind="document type")
        dt = DocumentType(
            tenant_id=self.tenant_id, key=key, name=name, description=_clean_description(description),
            aliases=aliases, enabled=enabled, external_id=external_id, template_key=template_key,
            position=(max((t.position for t in existing), default=-1) + 1),
        )
        self.session.add(dt)
        self.session.flush()
        self._audit("taxonomy.document_type_created", "document_type", dt.id, {"key": dt.key, "name": dt.name})
        if commit:
            self.session.commit()
        return dt

    def update_document_type(self, type_id: str, changes: dict[str, Any]) -> DocumentType:
        dt = self.get_document_type(type_id)
        others = [t for t in self.document_types() if t.id != dt.id]
        name = _clean_name(changes["name"]) if "name" in changes else dt.name
        if any(_fold(t.name) == _fold(name) for t in others):
            raise ConflictError(f"A document type named {name!r} already exists", code="duplicate_name")
        if "key" in changes and changes["key"] is not None:
            key = _clean_key(changes["key"])
            if any(t.key == key for t in others):
                raise ConflictError(f"Another document type already uses the key {key!r}", code="duplicate_key")
            dt.key = key
        aliases = _clean_aliases(changes["aliases"], name) if "aliases" in changes else _clean_aliases(dt.aliases, name)
        self._check_aliases(name, aliases, dt.id, [dt, *others], kind="document type")
        if "external_id" in changes:
            dt.external_id = self._check_external_id(
                _clean_external_id(changes["external_id"]), dt.id, [dt, *others], kind="document type"
            )
        if "description" in changes:
            dt.description = _clean_description(changes["description"])
        if "enabled" in changes and changes["enabled"] is not None:
            dt.enabled = bool(changes["enabled"])
        if "position" in changes and changes["position"] is not None:
            dt.position = int(changes["position"])
        dt.name, dt.aliases = name, aliases
        self._audit("taxonomy.document_type_updated", "document_type", dt.id, {"changes": sorted(changes)})
        self.session.commit()
        return dt

    def delete_document_type(self, type_id: str) -> None:
        dt = self.get_document_type(type_id)
        used = self.session.scalar(
            select(func.count()).select_from(Document)
            .where(Document.tenant_id == self.tenant_id, Document.document_type_id == dt.id)
        )
        if used:
            raise ConflictError(
                f"Document type {dt.name!r} is used by {used} document(s); change their type or disable it instead",
                code="document_type_in_use", documents=int(used),
            )
        self._audit("taxonomy.document_type_deleted", "document_type", dt.id, {"key": dt.key, "name": dt.name})
        self.session.delete(dt)
        self.session.commit()

    # ================================================================== metadata fields

    def metadata_fields(self) -> list[MetadataField]:
        return list(self.session.scalars(
            select(MetadataField).where(MetadataField.tenant_id == self.tenant_id)
            .order_by(MetadataField.position, MetadataField.label)
        ))

    def get_metadata_field(self, field_id: str) -> MetadataField:
        f = self.session.get(MetadataField, field_id)
        if f is None or f.tenant_id != self.tenant_id:
            raise NotFoundError(f"Metadata field {field_id} not found", code="metadata_field_not_found")
        return f

    def metadata_field_usage(self, access_condition=None) -> dict[str, int]:
        extra = [access_condition] if access_condition is not None else []
        return dict(self.session.execute(
            select(DocumentFieldValue.field_id, func.count())
            .join(Document, Document.id == DocumentFieldValue.document_id)
            .where(DocumentFieldValue.tenant_id == self.tenant_id, *extra).group_by(DocumentFieldValue.field_id)
        ).all())

    def create_metadata_field(
        self, *, label: str, field_type: str, key: str | None = None, description: str | None = None,
        options: list[str] | None = None, enabled: bool = True,
    ) -> MetadataField:
        label = _clean_name(label, "Label")
        field_type = self._check_field_type(field_type)
        existing = self.metadata_fields()
        if any(_fold(f.label) == _fold(label) for f in existing):
            raise ConflictError(f"A metadata field labelled {label!r} already exists", code="duplicate_name")
        key = self._unique_key(key, label, existing)
        field = MetadataField(
            tenant_id=self.tenant_id, key=key, label=label, description=_clean_description(description),
            field_type=field_type, options=self._clean_options(field_type, options), enabled=enabled,
            position=(max((f.position for f in existing), default=-1) + 1),
        )
        self.session.add(field)
        self.session.flush()
        self._audit("taxonomy.metadata_field_created", "metadata_field", field.id,
                    {"key": field.key, "field_type": field.field_type})
        self.session.commit()
        return field

    def update_metadata_field(self, field_id: str, changes: dict[str, Any]) -> MetadataField:
        field = self.get_metadata_field(field_id)
        others = [f for f in self.metadata_fields() if f.id != field.id]
        values = list(self.session.scalars(select(DocumentFieldValue).where(DocumentFieldValue.field_id == field.id)))
        if "label" in changes:
            label = _clean_name(changes["label"], "Label")
            if any(_fold(f.label) == _fold(label) for f in others):
                raise ConflictError(f"A metadata field labelled {label!r} already exists", code="duplicate_name")
            field.label = label
        if "key" in changes and changes["key"] is not None:
            key = _clean_key(changes["key"])
            if any(f.key == key for f in others):
                raise ConflictError(f"Another metadata field already uses the key {key!r}", code="duplicate_key")
            field.key = key
        field_type = field.field_type
        if "field_type" in changes and changes["field_type"] is not None:
            field_type = self._check_field_type(changes["field_type"])
            if field_type != field.field_type and values:
                raise ConflictError(
                    f"Field {field.label!r} has values on {len(values)} document(s); its type cannot change",
                    code="field_in_use", documents=len(values),
                )
        if "options" in changes or field_type != field.field_type:
            options = self._clean_options(field_type, changes.get("options", field.options))
            if field_type == MetadataFieldType.ENUM:
                used = {v.value for v in values}
                removed = sorted(str(u) for u in used if u not in (options or []))
                if removed:
                    raise ConflictError(
                        f"Options still in use cannot be removed: {', '.join(removed)}", code="option_in_use",
                        options=removed,
                    )
            field.options = options
        field.field_type = field_type
        if "description" in changes:
            field.description = _clean_description(changes["description"])
        if "enabled" in changes and changes["enabled"] is not None:
            field.enabled = bool(changes["enabled"])
        if "position" in changes and changes["position"] is not None:
            field.position = int(changes["position"])
        self._audit("taxonomy.metadata_field_updated", "metadata_field", field.id, {"changes": sorted(changes)})
        self.session.commit()
        return field

    def delete_metadata_field(self, field_id: str) -> None:
        field = self.get_metadata_field(field_id)
        used = self.session.scalar(
            select(func.count()).select_from(DocumentFieldValue).where(DocumentFieldValue.field_id == field.id)
        )
        if used:
            raise ConflictError(
                f"Field {field.label!r} has values on {used} document(s); clear them or disable the field instead",
                code="field_in_use", documents=int(used),
            )
        self._audit("taxonomy.metadata_field_deleted", "metadata_field", field.id, {"key": field.key})
        self.session.delete(field)
        self.session.commit()

    @staticmethod
    def validate_field_value(field: MetadataField, value: Any) -> Any:
        """Return the normalised value for ``field`` or raise. ``None`` is handled by the caller (clear)."""
        def bad(msg: str) -> AppError:
            return AppError(f"{field.label}: {msg}", code="invalid_metadata_value", field=field.key)

        t = field.field_type
        if t in (MetadataFieldType.STRING, MetadataFieldType.TEXT):
            if not isinstance(value, str):
                raise bad("must be text")
            text = value.strip()
            limit = 500 if t == MetadataFieldType.STRING else 5000
            if not text:
                raise bad("must not be empty")
            if len(text) > limit:
                raise bad(f"must be at most {limit} characters")
            return text
        if t == MetadataFieldType.NUMBER:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise bad("must be a number")
            return value
        if t == MetadataFieldType.BOOLEAN:
            if not isinstance(value, bool):
                raise bad("must be true or false")
            return value
        if t == MetadataFieldType.DATE:
            try:
                return date.fromisoformat(str(value)).isoformat()
            except ValueError:
                raise bad("must be a date (YYYY-MM-DD)") from None
        if t == MetadataFieldType.ENUM:
            if value not in (field.options or []):
                raise bad(f"must be one of: {', '.join(field.options or [])}")
            return value
        if t == MetadataFieldType.URL:
            text = str(value).strip() if isinstance(value, str) else ""
            parsed = urlparse(text)
            if parsed.scheme not in ("http", "https") or not parsed.netloc or len(text) > 2000:
                raise bad("must be an http(s) URL")
            return text
        raise bad("has an unsupported type")

    # ================================================================== seeding

    def seed_defaults(self, template_keys: Iterable[str], document_types: bool) -> None:
        self.apply_templates([k for k in template_keys if k in TEMPLATES_BY_KEY], commit=False)
        if document_types:
            present = {t.template_key for t in self.document_types()}
            for key, name, description in DOCUMENT_TYPE_TEMPLATES:
                if key not in present:
                    self.create_document_type(name=name, key=key, description=description, template_key=key,
                                              commit=False)

    # ================================================================== validation helpers

    def _validate_parent(self, domain: KnowledgeDomain | None, parent_id: str, domains: list[KnowledgeDomain]):
        by_id = {d.id: d for d in domains}
        parent = by_id.get(parent_id)
        if parent is None:
            raise AppError(f"Parent domain {parent_id} does not exist in this workspace", code="invalid_parent")
        if domain is not None:
            if parent.id == domain.id:
                raise AppError("A domain cannot be its own parent", code="circular_hierarchy")
            if parent.id in self.descendant_ids(domain.id, domains):
                raise AppError(
                    f"Cannot move {domain.name!r} under its own subdomain {parent.name!r}", code="circular_hierarchy"
                )
        info = self.domain_tree_info(domains)
        subtree_height = self._height(domain.id, domains) if domain is not None else 1
        if info[parent.id]["depth"] + subtree_height > MAX_DOMAIN_DEPTH:
            raise AppError(f"Domains can be nested at most {MAX_DOMAIN_DEPTH} levels deep", code="max_depth_exceeded")
        return parent

    @staticmethod
    def _height(domain_id: str, domains: list[KnowledgeDomain]) -> int:
        children: dict[str | None, list[str]] = {}
        for d in domains:
            children.setdefault(d.parent_id, []).append(d.id)

        def h(did: str, guard: int = 0) -> int:
            kids = children.get(did, [])
            return 1 + (max((h(k, guard + 1) for k in kids), default=0) if guard < 50 else 0)

        return h(domain_id)

    @staticmethod
    def _check_sibling_name(name: str, parent_id: str | None, self_id: str | None, domains: list[KnowledgeDomain]):
        for d in domains:
            if d.id != self_id and d.parent_id == parent_id and _fold(d.name) == _fold(name):
                where = "at the top level" if parent_id is None else "under this parent"
                raise ConflictError(f"A domain named {name!r} already exists {where}", code="duplicate_name")

    @staticmethod
    def _check_aliases(name: str, aliases: list[str], self_id: str | None, entries, kind: str = "domain"):
        """Aliases are lookup terms: each must not equal any other entry's name or alias."""
        for other in entries:
            if other.id == self_id:
                continue
            taken = {_fold(other.name), *(_fold(a) for a in other.aliases or [])}
            for alias in aliases:
                if _fold(alias) in taken:
                    raise ConflictError(
                        f"Alias {alias!r} is already used by the {kind} {other.name!r}", code="duplicate_alias",
                    )
            if kind == "domain" and _fold(name) in {_fold(a) for a in other.aliases or []}:
                raise ConflictError(
                    f"{name!r} is already an alias of the {kind} {other.name!r}", code="duplicate_alias",
                )

    @staticmethod
    def _check_external_id(external_id: str | None, self_id: str | None, entries, kind: str = "domain"):
        if external_id and any(e.id != self_id and e.external_id == external_id for e in entries):
            raise ConflictError(f"Another {kind} already has external ID {external_id!r}", code="duplicate_external_id")
        return external_id

    @staticmethod
    def _unique_key(key: str | None, name: str, entries) -> str:
        taken = {e.key for e in entries}
        if key:
            key = _clean_key(key)
            if key in taken:
                raise ConflictError(f"The key {key!r} is already used in this workspace", code="duplicate_key")
            return key
        base = slugify(name)
        candidate, n = base, 2
        while candidate in taken:
            suffix = f"_{n}"
            candidate, n = base[: MAX_KEY_LENGTH - len(suffix)] + suffix, n + 1
        return candidate

    @staticmethod
    def _check_field_type(field_type: str) -> str:
        try:
            return MetadataFieldType(str(field_type).lower()).value
        except ValueError:
            allowed = ", ".join(t.value for t in MetadataFieldType)
            raise AppError(f"field_type must be one of: {allowed}", code="invalid_field_type") from None

    @staticmethod
    def _clean_options(field_type: str, options: list[str] | None) -> list[str] | None:
        if field_type != MetadataFieldType.ENUM:
            return None
        cleaned = list(dict.fromkeys(" ".join(str(o).split()) for o in options or [] if str(o).strip()))
        if not cleaned:
            raise AppError("An enum field needs at least one option", code="options_required")
        if len(cleaned) > MAX_ENUM_OPTIONS or any(len(o) > MAX_NAME_LENGTH for o in cleaned):
            raise AppError(f"At most {MAX_ENUM_OPTIONS} options of up to {MAX_NAME_LENGTH} characters",
                           code="invalid_options")
        return cleaned

    @staticmethod
    def _domain_snapshot(d: KnowledgeDomain) -> dict[str, Any]:
        return {"key": d.key, "name": d.name, "parent_id": d.parent_id, "enabled": d.enabled,
                "aliases": list(d.aliases or []), "external_id": d.external_id, "position": d.position}

    def _audit(self, action: str, entity_type: str, entity_id: str, details: dict | None) -> None:
        self.session.add(AuditEvent(
            tenant_id=self.tenant_id, actor=self.actor, action=action, entity_type=entity_type,
            entity_id=entity_id, details=details,
        ))


def seed_tenant_taxonomy(session: Session, tenant: Tenant, template_keys: Iterable[str], document_types: bool) -> bool:
    """Seed the starter taxonomy once per tenant. Returns True if it ran."""
    if tenant.taxonomy_seeded_at is not None:
        return False
    TaxonomyService(session, tenant.id, actor="system").seed_defaults(template_keys, document_types)
    tenant.taxonomy_seeded_at = utcnow()
    session.commit()
    return True
