from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .base import utcnow
from .models import Tenant


def make_engine(database_url: str) -> Engine:
    connect_args = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False  # FastAPI runs sync endpoints in a threadpool
        db_path = database_url.removeprefix("sqlite:///")
        if db_path and ":memory:" not in db_path:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")  # SQLite ignores FKs/cascades otherwise
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()

    return engine


@lru_cache(maxsize=8)
def get_engine(database_url: str) -> Engine:
    return make_engine(database_url)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


DEFAULT_SEED_TEMPLATES = ("architectural", "operational", "security_and_compliance", "business")


def ensure_tenant(
    session: Session, tenant_id: str, seed_templates: tuple[str, ...] | None = None,
    seed_document_types: bool = True,
) -> Tenant:
    """Return the tenant row, creating it on first use (single-workspace mode).

    The starter taxonomy is seeded once per tenant (also for tenants created before the
    taxonomy existed); entries deleted afterwards are never re-created automatically.
    """
    from ..taxonomy import seed_tenant_taxonomy  # local import: taxonomy imports the models

    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        tenant = Tenant(id=tenant_id, slug=tenant_id, name=tenant_id, created_at=utcnow())
        session.add(tenant)
        session.commit()
    seed_tenant_taxonomy(
        session, tenant, DEFAULT_SEED_TEMPLATES if seed_templates is None else seed_templates, seed_document_types
    )
    return tenant
