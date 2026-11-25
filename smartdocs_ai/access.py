"""Authorization: role capabilities and domain-aware document access.

Everything here is deterministic code over SQL rows. No model output is ever consulted.

Capabilities (what a role may *do*) - :data:`ROLE_PERMISSIONS`:

==========================  ============  =================  ======
capability                  tenant_admin  knowledge_manager  member
==========================  ============  =================  ======
use_assistant / read docs   yes           yes                yes
view_own_history            yes           yes                yes
manage_documents            yes           yes                -
classify_documents          yes           yes                -
view_ingestion              yes           yes (own/visible)  -
manage_taxonomy_content     yes           yes (in scope)     -
view_analytics              yes           if all_domains     -
manage_taxonomy             yes           -                  -
manage_users / access       yes           -                  -
view_all_queries            yes           -                  -
==========================  ============  =================  ======

Document access (what a principal may *see*), evaluated per document:

1. Tenant admins see every document of their tenant.
2. An explicit ``deny`` document permission hides the document (wins over everything below).
3. ``all_domains`` memberships see every other document.
4. An explicit ``allow`` document permission shows the document.
5. Otherwise the document must be classified and **every** knowledge domain it is assigned to
   must be covered by the membership's scopes (a scope covers its subdomains when
   ``include_subdomains``). Being allowed one of several domains is not enough.
6. Unclassified documents are visible only through rules 1, 3 and 4.

Classification stays independent: it says what a document is about; access rules consume it.
Inaccessible documents behave exactly like missing ones (404, absent from lists and counts).

Owner mode (``DOCUMENT_VISIBILITY=owner``, the default) replaces rules 2-6 for everyone except
tenant admins:

1. Tenant admins see and manage every document of their tenant.
2. Everyone else sees the documents they uploaded (``documents.owner_user_id``) and documents a
   tenant admin explicitly shared with them (``allow``), unless an admin denied that share.
3. Only the uploader (or a tenant admin) may reindex, replace or delete a document; members may
   upload in this mode.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, and_, false, not_, or_, select, true
from sqlalchemy.orm import Session, aliased

from .db.models import (
    AccessEffect,
    Document,
    DocumentDomain,
    DocumentPermission,
    IngestionJob,
    IngestionJobItem,
    KnowledgeDomain,
    Role,
    UserScope,
)
from .errors import ForbiddenError, NotFoundError


class Permission(StrEnum):
    USE_ASSISTANT = "use_assistant"
    READ_DOCUMENTS = "read_documents"
    VIEW_OWN_HISTORY = "view_own_history"
    MANAGE_DOCUMENTS = "manage_documents"
    CLASSIFY_DOCUMENTS = "classify_documents"
    VIEW_INGESTION = "view_ingestion"
    MANAGE_TAXONOMY_CONTENT = "manage_taxonomy_content"
    VIEW_ANALYTICS = "view_analytics"
    MANAGE_TAXONOMY = "manage_taxonomy"
    MANAGE_USERS = "manage_users"
    MANAGE_ACCESS = "manage_access"
    VIEW_ALL_QUERIES = "view_all_queries"


_MEMBER = frozenset({Permission.USE_ASSISTANT, Permission.READ_DOCUMENTS, Permission.VIEW_OWN_HISTORY})
_MANAGER = _MEMBER | {
    Permission.MANAGE_DOCUMENTS, Permission.CLASSIFY_DOCUMENTS, Permission.VIEW_INGESTION,
    Permission.MANAGE_TAXONOMY_CONTENT,
}
ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    Role.MEMBER: _MEMBER,
    Role.KNOWLEDGE_MANAGER: frozenset(_MANAGER),
    Role.TENANT_ADMIN: frozenset(Permission),
}
ROLE_LABELS = {Role.TENANT_ADMIN: "Tenant admin", Role.KNOWLEDGE_MANAGER: "Knowledge manager", Role.MEMBER: "Member"}


@dataclass(frozen=True)
class Principal:
    """The authenticated caller in its active tenant. Built only from the session and the
    membership row - never from request parameters."""

    user_id: str
    email: str
    display_name: str
    tenant_id: str
    tenant_name: str
    membership_id: str
    role: str
    all_domains: bool
    session_id: str | None = None
    # DOCUMENT_VISIBILITY=owner: non-admins see only what they uploaded (plus explicit shares).
    owner_scoped: bool = False

    @property
    def actor(self) -> str:
        return self.email

    @property
    def is_admin(self) -> bool:
        return self.role == Role.TENANT_ADMIN

    @property
    def tenant_wide(self) -> bool:
        """Sees every document (except explicit denies for non-admins)."""
        return self.is_admin or (self.all_domains and not self.owner_scoped)

    @property
    def permissions(self) -> frozenset[Permission]:
        perms = set(ROLE_PERMISSIONS.get(self.role, frozenset()))
        if self.owner_scoped and not self.is_admin:
            # Everyone uploads and manages their own documents; tenant-wide numbers stay admin-only.
            perms |= {Permission.MANAGE_DOCUMENTS, Permission.VIEW_INGESTION}
            return frozenset(perms)
        if self.role == Role.KNOWLEDGE_MANAGER and self.all_domains:
            perms.add(Permission.VIEW_ANALYTICS)  # tenant-wide numbers only for tenant-wide access
        return frozenset(perms)

    def can(self, permission: Permission) -> bool:
        return permission in self.permissions

    def require(self, permission: Permission) -> None:
        if not self.can(permission):
            raise ForbiddenError("You don't have permission to do this", permission=permission.value)


def expand_domains(session: Session, tenant_id: str, scopes: list[tuple[str, bool]]) -> set[str]:
    """Domain IDs covered by ``(domain_id, include_subdomains)`` grants."""
    if not scopes:
        return set()
    rows = session.execute(
        select(KnowledgeDomain.id, KnowledgeDomain.parent_id).where(KnowledgeDomain.tenant_id == tenant_id)
    ).all()
    children: dict[str | None, list[str]] = {}
    known = set()
    for did, parent in rows:
        children.setdefault(parent, []).append(did)
        known.add(did)
    out: set[str] = set()
    for root, deep in scopes:
        if root not in known:
            continue
        stack = [root]
        while stack:
            cur = stack.pop()
            if cur in out:
                continue
            out.add(cur)
            if deep:
                stack.extend(children.get(cur, []))
    return out


@dataclass
class DocumentAccess:
    """Document visibility for one principal. Build once per request."""

    session: Session
    principal: Principal
    granted_domains: set[str] = field(default_factory=set)

    @classmethod
    def for_principal(cls, session: Session, principal: Principal) -> "DocumentAccess":
        access = cls(session, principal)
        if not principal.tenant_wide and not principal.owner_scoped:
            scopes = session.execute(
                select(UserScope.domain_id, UserScope.include_subdomains)
                .where(UserScope.membership_id == principal.membership_id)
            ).all()
            access.granted_domains = expand_domains(session, principal.tenant_id, [(d, s) for d, s in scopes])
        return access

    @property
    def unrestricted(self) -> bool:
        """True only for tenant admins: no per-document filtering is needed at all."""
        return self.principal.is_admin

    def condition(self, doc_id: Any = Document.id) -> ColumnElement[bool]:
        """SQL condition on a document-id column: true when the principal may read that document.
        Tenant scoping is applied separately by every query (``Document.tenant_id == ...``)."""
        p = self.principal
        if p.is_admin:
            return true()
        # Private aliases: the condition is embedded in queries that may themselves select from these
        # tables, and must never correlate to the outer query's rows by accident.
        perm, dd = aliased(DocumentPermission), aliased(DocumentDomain)
        override = lambda effect: select(perm.id).where(  # noqa: E731
            perm.document_id == doc_id, perm.membership_id == p.membership_id, perm.effect == effect,
        ).correlate_except(perm).exists()
        not_denied = not_(override(AccessEffect.DENY))
        if p.owner_scoped:
            return or_(self.owned_condition(doc_id), and_(not_denied, override(AccessEffect.ALLOW)))
        if p.all_domains:
            return not_denied
        if self.granted_domains:
            dd2 = aliased(DocumentDomain)
            classified = select(dd.id).where(dd.document_id == doc_id).correlate_except(dd).exists()
            outside = select(dd2.id).where(
                dd2.document_id == doc_id, dd2.domain_id.notin_(self.granted_domains)
            ).correlate_except(dd2).exists()
            by_domain = and_(classified, not_(outside))
        else:
            by_domain = false()
        return and_(not_denied, or_(override(AccessEffect.ALLOW), by_domain))

    def owned_condition(self, doc_id: Any = Document.id) -> ColumnElement[bool]:
        """True for documents uploaded by this principal."""
        owned = aliased(Document)
        return select(owned.id).where(
            owned.id == doc_id, owned.owner_user_id == self.principal.user_id,
        ).correlate_except(owned).exists()

    def job_condition(self) -> ColumnElement[bool]:
        """Ingestion jobs this principal may see: all (tenant-wide access), otherwise the jobs it
        started plus jobs whose every item refers to a readable document."""
        if self.principal.tenant_wide:
            return true()
        hidden_item = select(IngestionJobItem.id).where(
            IngestionJobItem.job_id == IngestionJob.id,
            or_(IngestionJobItem.document_id.is_(None), not_(self.condition(IngestionJobItem.document_id))),
        ).exists()
        return or_(IngestionJob.created_by_user_id == self.principal.user_id, not_(hidden_item))

    def accessible_ids(self, document_ids: list[str] | set[str]) -> set[str]:
        ids = list(dict.fromkeys(document_ids))
        if not ids:
            return set()
        return set(self.session.scalars(
            select(Document.id).where(
                Document.id.in_(ids), Document.tenant_id == self.principal.tenant_id, self.condition()
            )
        ))

    def can_read(self, document_id: str) -> bool:
        return bool(self.accessible_ids([document_id]))

    def get_document(self, document_id: str) -> Document:
        """The document if it exists in the principal's tenant and is readable; otherwise the same 404
        a nonexistent document produces (no existence leak)."""
        doc = self.session.get(Document, document_id)
        if doc is None or doc.tenant_id != self.principal.tenant_id or not self.can_read(document_id):
            raise NotFoundError(f"Document {document_id} not found")
        return doc

    def get_manageable_document(self, document_id: str) -> Document:
        """The document if the principal may change it (reindex, replace, delete). In owner mode only
        the uploader and tenant admins may; a document shared read-only gives a 403, a hidden one 404."""
        doc = self.get_document(document_id)
        p = self.principal
        if p.owner_scoped and not p.is_admin and doc.owner_user_id != p.user_id:
            raise ForbiddenError("Only the person who uploaded this document or a tenant admin can change it",
                                 code="not_owner")
        return doc

    def all_accessible_ids(self) -> set[str] | None:
        """Every readable live document ID, or ``None`` when unrestricted (tenant admins)."""
        if self.unrestricted:
            return None
        return set(self.session.scalars(
            select(Document.id).where(Document.tenant_id == self.principal.tenant_id, self.condition())
        ))

    def visible_domain_ids(self) -> set[str] | None:
        """Domains this principal works with (``None`` = all of them). In owner mode access does not
        depend on domains, so the whole taxonomy is shown (documents are still filtered)."""
        if self.principal.tenant_wide or self.principal.owner_scoped:
            return None
        return set(self.granted_domains)


def require_admin_or(principal: Principal, permission: Permission) -> None:
    if not (principal.is_admin or principal.can(permission)):
        raise ForbiddenError("You don't have permission to do this", permission=permission.value)


def explain_access(session: Session, tenant_id: str, document_id: str, membership: Any, *,
                   owner_scoped: bool = False) -> dict[str, Any]:
    """Why ``membership`` can or cannot read a document (for the admin access screen)."""
    if membership.role == Role.TENANT_ADMIN:
        return {"can_read": True, "reason": "tenant_admin", "missing_domain_ids": []}
    override = session.scalar(select(DocumentPermission.effect).where(
        DocumentPermission.document_id == document_id, DocumentPermission.membership_id == membership.id,
    ))
    if owner_scoped:
        owner = session.scalar(select(Document.owner_user_id).where(Document.id == document_id))
        if owner is not None and owner == membership.user_id:
            return {"can_read": True, "reason": "owner", "missing_domain_ids": []}
        if override == AccessEffect.DENY:
            return {"can_read": False, "reason": "denied_override", "missing_domain_ids": []}
        if override == AccessEffect.ALLOW:
            return {"can_read": True, "reason": "allowed_override", "missing_domain_ids": []}
        return {"can_read": False, "reason": "not_owner", "missing_domain_ids": []}
    if override == AccessEffect.DENY:
        return {"can_read": False, "reason": "denied_override", "missing_domain_ids": []}
    if membership.all_domains:
        return {"can_read": True, "reason": "all_domains", "missing_domain_ids": []}
    if override == AccessEffect.ALLOW:
        return {"can_read": True, "reason": "allowed_override", "missing_domain_ids": []}
    doc_domains = list(session.scalars(select(DocumentDomain.domain_id).where(DocumentDomain.document_id == document_id)))
    if not doc_domains:
        return {"can_read": False, "reason": "unclassified", "missing_domain_ids": []}
    scopes = session.execute(
        select(UserScope.domain_id, UserScope.include_subdomains).where(UserScope.membership_id == membership.id)
    ).all()
    granted = expand_domains(session, tenant_id, [(d, s) for d, s in scopes])
    missing = [d for d in doc_domains if d not in granted]
    if missing:
        return {"can_read": False, "reason": "missing_domains", "missing_domain_ids": missing}
    return {"can_read": True, "reason": "domains", "missing_domain_ids": []}
