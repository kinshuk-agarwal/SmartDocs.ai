"""Authorization: role capabilities and document access.

Everything here is deterministic code over SQL rows. No model output is ever consulted, and
**classification is never consulted**: knowledge domains say what a document is about, never who
may read it. Reclassifying a document cannot change who sees it.

Capabilities (what a role may *do*) - :data:`ROLE_PERMISSIONS`:

==========================  ============  =================  ======
capability                  tenant_admin  knowledge_manager  member
==========================  ============  =================  ======
use_assistant / read docs   yes           yes                yes
view_own_history            yes           yes                yes
manage_documents (own)      yes           yes                yes
classify_documents          yes           yes                -
view_ingestion (visible)    yes           yes                yes
manage_taxonomy_content     yes           yes (tenant-wide)  -
view_analytics              yes           if all_domains     -
manage_taxonomy             yes           -                  -
manage_users / access       yes           -                  -
view_all_queries            yes           -                  -
==========================  ============  =================  ======

Document access (what a principal may *see*), evaluated per document. Only explicit grants count:

1. Tenant admins see every document of their tenant.
2. The uploader (``documents.owner_user_id``) always sees their own document.
3. An explicit ``deny`` document permission hides the document (wins over rules 4 and 5).
4. Memberships with ``all_domains`` ("access to all documents", an explicit per-member grant)
   see every other document.
5. An explicit ``allow`` document permission shows the document.

Everything else is hidden. Inaccessible documents behave exactly like missing ones (404, absent
from lists and counts). Only the uploader or a tenant admin may reindex, replace or delete a
document. (Domain scopes - ``user_scopes`` rows - are no longer read by anything.)
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, and_, not_, or_, select, true
from sqlalchemy.orm import Session, aliased

from .db.models import (
    AccessEffect,
    Document,
    DocumentPermission,
    IngestionJob,
    IngestionJobItem,
    Role,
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
    all_domains: bool  # explicit "access to all documents" grant on the membership
    session_id: str | None = None

    @property
    def actor(self) -> str:
        return self.email

    @property
    def is_admin(self) -> bool:
        return self.role == Role.TENANT_ADMIN

    @property
    def tenant_wide(self) -> bool:
        """Sees every document (except explicit denies for non-admins)."""
        return self.is_admin or self.all_domains

    @property
    def permissions(self) -> frozenset[Permission]:
        perms = set(ROLE_PERMISSIONS.get(self.role, frozenset()))
        if not self.is_admin:
            # Everyone uploads and manages their own documents (see get_manageable_document).
            perms |= {Permission.MANAGE_DOCUMENTS, Permission.VIEW_INGESTION}
        if self.role == Role.KNOWLEDGE_MANAGER and self.all_domains:
            perms.add(Permission.VIEW_ANALYTICS)  # tenant-wide numbers only for tenant-wide access
        return frozenset(perms)

    def can(self, permission: Permission) -> bool:
        return permission in self.permissions

    def require(self, permission: Permission) -> None:
        if not self.can(permission):
            raise ForbiddenError("You don't have permission to do this", permission=permission.value)


@dataclass
class DocumentAccess:
    """Document visibility for one principal. Build once per request."""

    session: Session
    principal: Principal

    @classmethod
    def for_principal(cls, session: Session, principal: Principal) -> "DocumentAccess":
        return cls(session, principal)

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
        # A private alias: the condition is embedded in queries that may themselves select from this
        # table, and must never correlate to the outer query's rows by accident.
        perm = aliased(DocumentPermission)
        override = lambda effect: select(perm.id).where(  # noqa: E731
            perm.document_id == doc_id, perm.membership_id == p.membership_id, perm.effect == effect,
        ).correlate_except(perm).exists()
        not_denied = not_(override(AccessEffect.DENY))
        granted = not_denied if p.all_domains else and_(not_denied, override(AccessEffect.ALLOW))
        return or_(self.owned_condition(doc_id), granted)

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
        """The document if the principal may change it (reindex, replace, delete): only the uploader
        and tenant admins may; a readable document of someone else gives a 403, a hidden one 404."""
        doc = self.get_document(document_id)
        p = self.principal
        if not p.is_admin and doc.owner_user_id != p.user_id:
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



def require_admin_or(principal: Principal, permission: Permission) -> None:
    if not (principal.is_admin or principal.can(permission)):
        raise ForbiddenError("You don't have permission to do this", permission=permission.value)


def explain_access(session: Session, document_id: str, membership: Any) -> dict[str, Any]:
    """Why ``membership`` can or cannot read a document (for the admin access screen). Mirrors
    :meth:`DocumentAccess.condition` rule by rule; classification plays no part."""
    if membership.role == Role.TENANT_ADMIN:
        return {"can_read": True, "reason": "tenant_admin"}
    owner = session.scalar(select(Document.owner_user_id).where(Document.id == document_id))
    if owner is not None and owner == membership.user_id:
        return {"can_read": True, "reason": "owner"}
    override = session.scalar(select(DocumentPermission.effect).where(
        DocumentPermission.document_id == document_id, DocumentPermission.membership_id == membership.id,
    ))
    if override == AccessEffect.DENY:
        return {"can_read": False, "reason": "denied_override"}
    if membership.all_domains:
        return {"can_read": True, "reason": "all_domains"}
    if override == AccessEffect.ALLOW:
        return {"can_read": True, "reason": "allowed_override"}
    return {"can_read": False, "reason": "not_shared"}
