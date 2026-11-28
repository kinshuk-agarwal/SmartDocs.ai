"""Local authentication and tenant membership administration.

- Accounts are created only by a tenant admin (API/UI), the CLI, or the one-time bootstrap
  settings; there is no self-registration.
- Login returns an opaque session token (stored hashed) that the API sets as an HttpOnly cookie.
  Sessions expire absolutely (``SESSION_TTL_HOURS``) and when idle (``SESSION_IDLE_MINUTES``),
  and are revoked on logout, password change/reset, user deactivation and membership removal.
- Repeated failed logins for one e-mail are throttled in memory (single-process MVP).
- Failure messages never reveal whether an e-mail exists.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .access import Principal
from .config import Settings
from .db.base import as_utc, utcnow
from .db.models import (
    AccessEffect,
    AuditEvent,
    AuthSession,
    Document,
    DocumentPermission,
    Membership,
    MembershipStatus,
    Role,
    Tenant,
    User,
)
from .errors import AppError, ConflictError, ForbiddenError, NotFoundError
from .security import hash_password, hash_token, new_session_token, validate_password, verify_password

logger = logging.getLogger(__name__)

INVALID_LOGIN = "Invalid e-mail or password"
LAST_SEEN_RESOLUTION = timedelta(seconds=60)


class AuthError(AppError):
    status_code = 401
    code = "not_authenticated"


def normalize_email(email: str) -> str:
    value = (email or "").strip().lower()
    if "@" not in value or len(value) > 320 or value.startswith("@") or value.endswith("@") or " " in value:
        raise AppError("A valid e-mail address is required", code="invalid_email")
    return value


# --------------------------------------------------------------------------- login throttling


class LoginThrottle:
    """In-memory failed-login counter per e-mail (single-process deployment)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def check(self, key: str, max_failures: int, window_s: float) -> None:
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if time.monotonic() - t < window_s]
            self._failures[key] = recent
            if len(recent) >= max_failures:
                raise AppError("Too many failed sign-in attempts. Try again in a few minutes.",
                               status_code=429, code="too_many_attempts")

    def fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


THROTTLE = LoginThrottle()


@dataclass
class ResolvedSession:
    session: AuthSession
    user: User


class AuthService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings

    # ------------------------------------------------------------------ login / logout

    def login(self, email: str, password: str, tenant_id: str | None = None, user_agent: str | None = None):
        key = (email or "").strip().lower()
        THROTTLE.check(key, self.settings.login_max_failures, self.settings.login_lockout_minutes * 60)
        user = self.db.scalar(select(User).where(User.email == key)) if key else None
        ok = verify_password(password or "", user.password_hash if user else None)
        memberships = self.active_memberships(user.id) if user and ok and user.is_active else []
        if ok and user is not None and user.is_active and not memberships and self.db.scalar(
                select(func.count()).select_from(Membership).where(
                    Membership.user_id == user.id, Membership.status == MembershipStatus.PENDING)):
            # Only someone who knows the password learns that the request is still pending.
            raise AuthError("Your access request is waiting for a workspace administrator's approval.",
                            code="pending_approval")
        if not ok or user is None or not user.is_active or not memberships:
            THROTTLE.fail(key)
            raise AuthError(INVALID_LOGIN, code="invalid_credentials")
        THROTTLE.reset(key)
        chosen = next((m for m in memberships if m.tenant_id == tenant_id), None) if tenant_id else None
        if tenant_id and chosen is None:
            raise AuthError(INVALID_LOGIN, code="invalid_credentials")
        chosen = chosen or self._default_membership(user, memberships)
        token = new_session_token()
        now = utcnow()
        session = AuthSession(
            token_hash=hash_token(token), user_id=user.id, tenant_id=chosen.tenant_id, created_at=now, last_seen_at=now,
            expires_at=now + timedelta(hours=self.settings.session_ttl_hours), user_agent=(user_agent or "")[:255] or None,
        )
        user.last_login_at = now
        self.db.add(session)
        self._audit(chosen.tenant_id, user.email, "auth.login", "user", user.id, None)
        self.db.commit()
        return token, session

    def _default_membership(self, user: User, memberships: list[Membership]) -> Membership:
        """The tenant of the user's most recent session, else the first membership."""
        last = self.db.scalar(
            select(AuthSession.tenant_id).where(AuthSession.user_id == user.id, AuthSession.tenant_id.is_not(None))
            .order_by(AuthSession.created_at.desc()).limit(1)
        )
        return next((m for m in memberships if m.tenant_id == last), memberships[0])

    def logout(self, token: str | None) -> str | None:
        """Revoke the session; returns its id (None when there was no such session)."""
        if not token:
            return None
        session = self.db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
        if session is None:
            return None
        if session.revoked_at is None:
            session.revoked_at = utcnow()
            if session.tenant_id:
                email = self.db.scalar(select(User.email).where(User.id == session.user_id))
                self._audit(session.tenant_id, email or session.user_id, "auth.logout", "user", session.user_id, None)
            self.db.commit()
        return session.id

    # ------------------------------------------------------------------ session resolution

    def resolve(self, token: str | None) -> ResolvedSession:
        if not token:
            raise AuthError("Sign in to continue")
        session = self.db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
        now = utcnow()
        if session is None or session.revoked_at is not None:
            raise AuthError("Your session has ended. Sign in again.", code="session_invalid")
        idle = timedelta(minutes=self.settings.session_idle_minutes)
        if as_utc(session.expires_at) <= now or as_utc(session.last_seen_at) + idle <= now:
            raise AuthError("Your session has expired. Sign in again.", code="session_expired")
        user = self.db.get(User, session.user_id)
        if user is None or not user.is_active:
            raise AuthError("Your session has ended. Sign in again.", code="session_invalid")
        if now - as_utc(session.last_seen_at) >= LAST_SEEN_RESOLUTION:
            session.last_seen_at = now
            self.db.commit()
        return ResolvedSession(session=session, user=user)

    def principal(self, resolved: ResolvedSession) -> Principal:
        """The principal for the session's active tenant. The tenant comes only from the session row
        and must still be an active membership."""
        user, session = resolved.user, resolved.session
        membership = self.db.scalar(select(Membership).where(
            Membership.user_id == user.id, Membership.tenant_id == session.tenant_id,
            Membership.status == MembershipStatus.ACTIVE,
        )) if session.tenant_id else None
        if membership is None:
            # The membership was removed or disabled: fall back to another one, or end the session.
            others = self.active_memberships(user.id)
            if not others:
                session.revoked_at = utcnow()
                self.db.commit()
                raise AuthError("You no longer have access to this workspace.", code="session_invalid")
            membership = others[0]
            session.tenant_id = membership.tenant_id
            self.db.commit()
        tenant = self.db.get(Tenant, membership.tenant_id)
        return Principal(
            user_id=user.id, email=user.email, display_name=user.display_name, tenant_id=membership.tenant_id,
            tenant_name=tenant.name if tenant else membership.tenant_id, membership_id=membership.id,
            role=membership.role, all_domains=membership.all_domains, session_id=session.id,
        )

    def active_memberships(self, user_id: str) -> list[Membership]:
        return list(self.db.scalars(
            select(Membership).where(Membership.user_id == user_id, Membership.status == MembershipStatus.ACTIVE)
            .order_by(Membership.created_at)
        ))

    def switch_tenant(self, resolved: ResolvedSession, tenant_id: str) -> None:
        """Validated against the user's own active memberships; an unknown or foreign tenant ID is a 404."""
        if not any(m.tenant_id == tenant_id for m in self.active_memberships(resolved.user.id)):
            raise NotFoundError("Workspace not found", code="tenant_not_found")
        resolved.session.tenant_id = tenant_id
        self.db.commit()

    def change_password(self, resolved: ResolvedSession, current: str, new: str) -> None:
        if not verify_password(current, resolved.user.password_hash):
            raise AppError("Current password is incorrect", code="invalid_password")
        self._set_password(resolved.user, new, keep_session_id=resolved.session.id)
        self.db.commit()

    def _set_password(self, user: User, password: str, keep_session_id: str | None = None) -> None:
        user.password_hash = hash_password(password)
        user.password_changed_at = utcnow()
        revoke_sessions(self.db, user.id, except_session_id=keep_session_id)

    def _audit(self, tenant_id, actor, action, entity_type, entity_id, details) -> None:
        self.db.add(AuditEvent(tenant_id=tenant_id, actor=actor, action=action, entity_type=entity_type,
                               entity_id=entity_id, details=details))


def revoke_sessions(db: Session, user_id: str, except_session_id: str | None = None, tenant_id: str | None = None) -> int:
    stmt = update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    if except_session_id:
        stmt = stmt.where(AuthSession.id != except_session_id)
    if tenant_id:
        stmt = stmt.where(AuthSession.tenant_id == tenant_id)
    return db.execute(stmt.values(revoked_at=utcnow())).rowcount


# --------------------------------------------------------------------------- user administration


class MembershipAdmin:
    """Tenant-admin operations on the members of one tenant."""

    def __init__(self, db: Session, principal: Principal):
        self.db = db
        self.principal = principal
        self.tenant_id = principal.tenant_id

    def _audit(self, action: str, entity_type: str, entity_id: str, details: dict | None = None) -> None:
        self.db.add(AuditEvent(tenant_id=self.tenant_id, actor=self.principal.actor, action=action,
                               entity_type=entity_type, entity_id=entity_id, details=details))

    def get(self, membership_id: str) -> Membership:
        m = self.db.get(Membership, membership_id)
        if m is None or m.tenant_id != self.tenant_id:
            raise NotFoundError("Member not found", code="member_not_found")
        return m

    def list(self) -> list[tuple[Membership, User]]:
        return list(self.db.execute(
            select(Membership, User).join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == self.tenant_id).order_by(func.lower(User.display_name))
        ).all())

    def create(self, *, email: str, display_name: str | None, role: str, password: str | None,
               all_domains: bool = False) -> Membership:
        email = normalize_email(email)
        role = self._role(role)
        user = self.db.scalar(select(User).where(User.email == email))
        if user is None:
            if not password:
                raise AppError("A password is required for a new account", code="password_required")
            validate_password(password)
            name = " ".join((display_name or "").split()) or email.split("@")[0]
            user = User(email=email, display_name=name[:120], password_hash=hash_password(password))
            self.db.add(user)
            self.db.flush()
        elif password:
            # An existing account keeps its own password: one tenant's admin must not be able to take
            # over an account that also belongs to other tenants.
            raise ConflictError("This e-mail already has an account; add it without a password",
                                code="user_exists")
        if self.db.scalar(select(Membership).where(Membership.user_id == user.id, Membership.tenant_id == self.tenant_id)):
            raise ConflictError("This person is already a member of this workspace", code="member_exists")
        membership = Membership(tenant_id=self.tenant_id, user_id=user.id, role=role,
                                all_domains=all_domains or role == Role.TENANT_ADMIN, created_by=self.principal.actor)
        self.db.add(membership)
        self.db.flush()
        self._audit("member.added", "membership", membership.id, {"email": email, "role": role})
        self.db.commit()
        return membership

    def update(self, membership_id: str, changes: dict[str, Any]) -> Membership:
        m = self.get(membership_id)
        before = {"role": m.role, "status": m.status, "all_domains": m.all_domains}
        if "role" in changes and changes["role"] is not None:
            m.role = self._role(changes["role"])
        if "status" in changes and changes["status"] is not None:
            if changes["status"] not in (MembershipStatus.ACTIVE, MembershipStatus.DISABLED):
                raise AppError("status must be active or disabled", code="invalid_status")
            m.status = changes["status"]
        if "all_domains" in changes and changes["all_domains"] is not None:
            m.all_domains = bool(changes["all_domains"])
        if m.role == Role.TENANT_ADMIN:
            m.all_domains = True
        if "display_name" in changes and changes["display_name"]:
            user = self.db.get(User, m.user_id)
            user.display_name = " ".join(changes["display_name"].split())[:120]
        self._guard_last_admin()
        if m.status == MembershipStatus.DISABLED and before["status"] != MembershipStatus.DISABLED:
            revoke_sessions(self.db, m.user_id, tenant_id=self.tenant_id)
        after = {"role": m.role, "status": m.status, "all_domains": m.all_domains}
        if after != before:
            self._audit("member.updated", "membership", m.id, {"before": before, "after": after})
        self.db.commit()
        return m

    def pending(self) -> list[tuple[Membership, User]]:
        return list(self.db.execute(
            select(Membership, User).join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == self.tenant_id, Membership.status == MembershipStatus.PENDING)
            .order_by(Membership.created_at)))

    def approve(self, membership_id: str, role: str, all_domains: bool = False) -> Membership:
        """Grant a pending access request: the account can sign in with the chosen role."""
        m = self.get(membership_id)
        if m.status != MembershipStatus.PENDING:
            raise ConflictError("This access request was already handled", code="not_pending")
        m.role = self._role(role)
        m.all_domains = all_domains or m.role == Role.TENANT_ADMIN
        m.status = MembershipStatus.ACTIVE
        self._audit("member.request_approved", "membership", m.id, {"user_id": m.user_id, "role": m.role})
        self.db.commit()
        return m

    def reject(self, membership_id: str) -> None:
        """Decline a pending access request. The account is deleted unless it belongs to another workspace."""
        m = self.get(membership_id)
        if m.status != MembershipStatus.PENDING:
            raise ConflictError("This access request was already handled", code="not_pending")
        user_id = m.user_id
        email = self.db.scalar(select(User.email).where(User.id == user_id))
        self.db.delete(m)
        self.db.flush()
        if not self.db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == user_id)):
            self.db.execute(delete(User).where(User.id == user_id))
        self._audit("member.request_rejected", "membership", membership_id, {"email": email})
        self.db.commit()

    def remove(self, membership_id: str) -> None:
        m = self.get(membership_id)
        self.db.delete(m)
        self.db.flush()
        self._guard_last_admin()
        revoke_sessions(self.db, m.user_id, tenant_id=self.tenant_id)
        self._audit("member.removed", "membership", m.id, {"user_id": m.user_id})
        self.db.commit()

    def reset_password(self, membership_id: str, password: str) -> None:
        m = self.get(membership_id)
        others = self.db.scalar(select(func.count()).select_from(Membership).where(
            Membership.user_id == m.user_id, Membership.tenant_id != self.tenant_id))
        if others:
            raise ConflictError("This account also belongs to other workspaces; only its owner can change its password",
                                code="shared_account")
        user = self.db.get(User, m.user_id)
        user.password_hash = hash_password(password)
        user.password_changed_at = utcnow()
        revoke_sessions(self.db, user.id)
        self._audit("member.password_reset", "membership", m.id, None)
        self.db.commit()

    # ------------------------------------------------------------------ document overrides

    def document_permissions(self, document_id: str) -> list[DocumentPermission]:
        self._document(document_id)
        return list(self.db.scalars(select(DocumentPermission).where(DocumentPermission.document_id == document_id)))

    def set_document_permissions(self, document_id: str, entries: list[dict[str, Any]]) -> list[DocumentPermission]:
        self._document(document_id)
        ids = [e["membership_id"] for e in entries]
        if len(ids) != len(set(ids)):
            raise AppError("Each member can have only one override per document", code="duplicate_member")
        for e in entries:
            self.get(e["membership_id"])  # 404 for members of other tenants
            if e["effect"] not in (AccessEffect.ALLOW, AccessEffect.DENY):
                raise AppError("effect must be allow or deny", code="invalid_effect")
        before = sorted((p.membership_id, p.effect) for p in self.document_permissions(document_id))
        for p in self.db.scalars(select(DocumentPermission).where(DocumentPermission.document_id == document_id)):
            self.db.delete(p)
        self.db.flush()
        rows = [DocumentPermission(tenant_id=self.tenant_id, document_id=document_id, membership_id=e["membership_id"],
                                   effect=e["effect"], note=(e.get("note") or None), created_by=self.principal.actor)
                for e in entries]
        self.db.add_all(rows)
        after = sorted((e["membership_id"], e["effect"]) for e in entries)
        if before != after:
            self._audit("document.permissions_updated", "document", document_id,
                        {"before": [list(x) for x in before], "after": [list(x) for x in after]})
        self.db.commit()
        return rows

    def _document(self, document_id: str) -> Document:
        doc = self.db.get(Document, document_id)
        if doc is None or doc.tenant_id != self.tenant_id:
            raise NotFoundError(f"Document {document_id} not found")
        return doc

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _role(role: str) -> str:
        try:
            return Role(role).value
        except ValueError:
            raise AppError("role must be tenant_admin, knowledge_manager or member", code="invalid_role") from None

    def _guard_last_admin(self) -> None:
        admins = self.db.scalar(select(func.count()).select_from(Membership).where(
            Membership.tenant_id == self.tenant_id, Membership.role == Role.TENANT_ADMIN,
            Membership.status == MembershipStatus.ACTIVE))
        if not admins:
            self.db.rollback()
            raise ConflictError("A workspace needs at least one active tenant admin", code="last_admin")


# --------------------------------------------------------------------------- provisioning (CLI / bootstrap)


def create_user_with_membership(db: Session, *, tenant_id: str, email: str, password: str, role: str,
                                display_name: str | None = None, actor: str = "system") -> Membership:
    """Create (or reuse) an account and add it to ``tenant_id``. Used by the CLI and bootstrap."""
    email = normalize_email(email)
    role = MembershipAdmin._role(role)
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, display_name=(display_name or email.split("@")[0])[:120],
                    password_hash=hash_password(password))
        db.add(user)
        db.flush()
    existing = db.scalar(select(Membership).where(Membership.user_id == user.id, Membership.tenant_id == tenant_id))
    if existing:
        return existing
    m = Membership(tenant_id=tenant_id, user_id=user.id, role=role, all_domains=role == Role.TENANT_ADMIN,
                   created_by=actor)
    db.add(m)
    db.flush()
    db.add(AuditEvent(tenant_id=tenant_id, actor=actor, action="member.added", entity_type="membership",
                      entity_id=m.id, details={"email": email, "role": role}))
    db.commit()
    return m


SIGNUP_RECEIVED = ("Thanks. If the request can be accepted, a workspace administrator will review it; "
                   "you can sign in once it is approved.")


def request_access(db: Session, settings: Settings, *, email: str, password: str, display_name: str | None,
                   client: str) -> None:
    """Self sign-up: create an account whose membership of the default workspace is *pending* until
    a workspace admin approves it. The reply is the same whether or not the e-mail is already known,
    so the form cannot be used to find out who has an account. Attempts are throttled per client."""
    if not settings.self_signup:
        raise ForbiddenError("Sign-up is disabled. Ask a workspace administrator for an account.", code="signup_disabled")
    THROTTLE.check(f"signup:{client}", settings.login_max_failures, settings.login_lockout_minutes * 60)
    THROTTLE.fail(f"signup:{client}")  # every request counts: this endpoint needs no account
    email = normalize_email(email)
    validate_password(password)
    tenant = db.get(Tenant, settings.tenant_id)
    if tenant is None or db.scalar(select(User.id).where(User.email == email)):
        return
    user = User(email=email, display_name=((display_name or "").strip() or email.split("@")[0])[:120],
                password_hash=hash_password(password))
    db.add(user)
    db.flush()
    m = Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER, status=MembershipStatus.PENDING,
                   created_by="self-signup")
    db.add(m)
    db.flush()
    db.add(AuditEvent(tenant_id=tenant.id, actor=email, action="member.access_requested", entity_type="membership",
                      entity_id=m.id, details={"email": email}))
    db.commit()


def bootstrap_admin(db: Session, settings: Settings) -> bool:
    """Create the first tenant admin from BOOTSTRAP_ADMIN_* when the database has no users yet."""
    if not (settings.bootstrap_admin_email and settings.bootstrap_admin_password):
        return False
    if db.scalar(select(func.count()).select_from(User)):
        return False
    create_user_with_membership(db, tenant_id=settings.tenant_id, email=settings.bootstrap_admin_email,
                                password=settings.bootstrap_admin_password, role=Role.TENANT_ADMIN, actor="bootstrap")
    logger.warning("Created bootstrap tenant admin %s; change its password after the first sign-in.",
                   settings.bootstrap_admin_email)
    return True
