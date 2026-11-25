"""Backwards-compatible import location for the principal and its dependencies.

Authentication replaced the Phase 3 configured principal: see :mod:`smartdocs_ai.access`
(roles, capabilities, document access) and :mod:`smartdocs_ai.deps` (session resolution).
"""
from .access import Permission, Principal, ROLE_PERMISSIONS  # noqa: F401
from .deps import ClassifierDep, PrincipalDep, TaxonomyAdminDep, get_principal  # noqa: F401
