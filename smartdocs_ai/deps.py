"""FastAPI dependencies: database sessions, the authenticated principal and permission guards.

The tenant of every request comes from the authenticated session's active membership. No
endpoint accepts a tenant ID from the client except ``POST /auth/switch-tenant``, which is
validated against the caller's own memberships.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Iterator

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from .access import DocumentAccess, Permission, Principal
from .auth import AuthError, AuthService, ResolvedSession
from .config import Settings, get_settings
from .db import get_engine, make_session_factory
from .errors import AppError

CSRF_HEADER = "X-SmartDocs-Client"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@lru_cache(maxsize=4)
def _session_factory(database_url: str) -> sessionmaker[Session]:
    return make_session_factory(get_engine(database_url))


def get_session_factory(settings: Annotated[Settings, Depends(get_settings)]) -> sessionmaker[Session]:
    return _session_factory(settings.database_url)


def get_db(factory: Annotated[sessionmaker[Session], Depends(get_session_factory)]) -> Iterator[Session]:
    with factory() as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_settings)]
DbDep = Annotated[Session, Depends(get_db)]


def check_csrf(request: Request) -> None:
    """Cookie-authenticated state changes must carry a custom header. Browsers only send custom
    headers cross-origin after a CORS preflight, which this API does not grant to other origins."""
    if request.method in UNSAFE_METHODS and not request.headers.get(CSRF_HEADER):
        raise AppError(f"Missing {CSRF_HEADER} header", status_code=403, code="csrf_check_failed")


def get_resolved_session(request: Request, settings: SettingsDep, db: DbDep) -> ResolvedSession:
    check_csrf(request)
    resolved = AuthService(db, settings).resolve(request.cookies.get(settings.session_cookie_name))
    db.commit()  # each sync dependency waits for its own worker thread: hold no connection meanwhile
    return resolved


ResolvedSessionDep = Annotated[ResolvedSession, Depends(get_resolved_session)]


def get_principal(resolved: ResolvedSessionDep, settings: SettingsDep, db: DbDep, request: Request) -> Principal:
    principal = AuthService(db, settings).principal(resolved)
    request.state.principal = principal
    # End the read transaction: a request waiting for a worker thread must not hold one of the few
    # pooled database connections (under load the waiters exhausted the pool and requests failed).
    db.commit()
    return principal


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def get_access(principal: PrincipalDep, db: DbDep) -> DocumentAccess:
    access = DocumentAccess.for_principal(db, principal)
    db.commit()  # as in get_principal: no connection held between dependency resolution and the endpoint
    return access


AccessDep = Annotated[DocumentAccess, Depends(get_access)]


def require(permission: Permission):
    """Dependency factory: the principal, or 403 when its role lacks ``permission``."""

    def dependency(principal: PrincipalDep) -> Principal:
        principal.require(permission)
        return principal

    dependency.__name__ = f"require_{permission.value}"
    return dependency


def require_dep(permission: Permission):
    return Annotated[Principal, Depends(require(permission))]


AdminDep = require_dep(Permission.MANAGE_USERS)
ManageDocumentsDep = require_dep(Permission.MANAGE_DOCUMENTS)
ClassifierDep = require_dep(Permission.CLASSIFY_DOCUMENTS)
IngestionViewerDep = require_dep(Permission.VIEW_INGESTION)
AnalyticsDep = require_dep(Permission.VIEW_ANALYTICS)
TaxonomyAdminDep = require_dep(Permission.MANAGE_TAXONOMY)
AccessAdminDep = require_dep(Permission.MANAGE_ACCESS)

__all__ = [
    "AccessDep", "AdminDep", "AnalyticsDep", "AuthError", "ClassifierDep", "DbDep", "IngestionViewerDep",
    "ManageDocumentsDep", "PrincipalDep", "ResolvedSessionDep", "SettingsDep", "TaxonomyAdminDep",
    "AccessAdminDep", "get_db", "get_principal", "get_session_factory", "require",
]
