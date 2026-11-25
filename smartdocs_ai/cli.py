"""Operational commands.

    python -m smartdocs_ai.cli migrate              # alembic upgrade head
    python -m smartdocs_ai.cli status               # DB revision + index consistency
    python -m smartdocs_ai.cli import-files DIR     # ingest files from DIR (read-only, non-recursive)
    python -m smartdocs_ai.cli recover              # mark crashed 'running' jobs as interrupted
    python -m smartdocs_ai.cli rechunk [--all]      # re-index documents chunked with an older strategy
    python -m smartdocs_ai.cli create-tenant ID [--name N]                         # new workspace
    python -m smartdocs_ai.cli create-user --email E --role R [--tenant T]         # account + membership
    python -m smartdocs_ai.cli set-password --email E                              # reset a password
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import get_settings
from .db import ensure_tenant, get_engine, make_session_factory, migrate
from .db.models import JobType
from .errors import AppError
from .uploads import SUPPORTED_EXTS, sanitize_filename, validate_content


def _session():
    settings = get_settings()
    factory = make_session_factory(get_engine(settings.database_url))
    session = factory()
    ensure_tenant(session, settings.tenant_id, settings.taxonomy_seed_templates, settings.taxonomy_seed_document_types)
    return settings, session


def cmd_migrate(_args) -> int:
    settings = get_settings()
    migrate.upgrade(settings.database_url)
    print(f"Database at {migrate.head_revision(settings.database_url)}: {settings.database_url}")
    return 0


def cmd_status(_args) -> int:
    from .queries import index_stats
    from .vector_store import get_vector_index

    settings = get_settings()
    engine = get_engine(settings.database_url)
    current, head = migrate.current_revision(engine), migrate.head_revision(settings.database_url)
    print(f"database: {settings.database_url}  revision={current} head={head}")
    if current != head:
        print("database is not at head; run `python -m smartdocs_ai.cli migrate`")
        return 1
    _, session = _session()
    with session:
        stats = index_stats(session, settings.tenant_id, get_vector_index(), verify=True, include_global=True)
    print(json.dumps(stats, indent=2, default=str))
    return 0 if stats["consistent"] else 2


def cmd_import_files(args) -> int:
    """Ingest every supported file directly inside ``args.directory``.

    Intended for bringing Phase 0.1 uploads (flat files in the old DATA_DIR)
    into the Phase 1 system. Source files are only read, never moved or
    modified; content-hash de-duplication makes re-running safe.
    """
    from .embedding import get_embedding_service
    from .ingestion import IncomingFile, IngestionService
    from .vector_store import get_vector_index

    source = Path(args.directory).resolve()
    if not source.is_dir():
        print(f"not a directory: {source}", file=sys.stderr)
        return 1
    settings, session = _session()
    incoming, skipped = [], []
    for path in sorted(p for p in source.iterdir() if p.is_file()):
        if path.suffix.lower() not in SUPPORTED_EXTS:
            continue
        try:
            safe = sanitize_filename(path.name)
            content = path.read_bytes()
            validate_content(safe, content, settings.max_upload_bytes)
            incoming.append(IncomingFile(original_name=path.name, safe_name=safe, content=content))
        except AppError as exc:
            skipped.append(f"{path.name}: {exc.message}")
    for line in skipped:
        print(f"skipped {line}")
    if not incoming:
        print("nothing to import")
        return 0
    with session:
        service = IngestionService(session, settings, get_vector_index(), get_embedding_service(), actor="cli")
        job = service.upload(incoming, job_type=JobType.IMPORT)
        print(f"job {job.id}: {job.status}")
        for item in job.items:
            print(f"  {item.status:<10} {item.outcome or '':<12} {item.filename}  {item.error or ''}")
    return 0 if job.status in ("succeeded",) else 2


def cmd_rechunk(args) -> int:
    """Re-index live documents whose served version was chunked with a different strategy than the
    configured one (e.g. Phase 0.1 flat chunks -> parent-child). Each document keeps serving its
    current chunks until the new ones are verified. ``--all`` re-indexes every live document."""
    from sqlalchemy import select

    from .chunking import chunking_strategy
    from .db.models import Document, DocumentStatus, DocumentVersion
    from .embedding import get_embedding_service
    from .ingestion import IngestionService
    from .vector_store import get_vector_index

    settings, session = _session()
    target = chunking_strategy(settings)
    with session:
        rows = session.execute(
            select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .where(Document.tenant_id == settings.tenant_id,
                   Document.status.notin_([DocumentStatus.DELETED, DocumentStatus.DELETING]))
            .order_by(Document.created_at)
        ).all()
        todo = [d for d, v in rows if args.all or v.chunking_strategy != target]
        print(f"{len(todo)} of {len(rows)} document(s) to re-index with {target}")
        if args.dry_run or not todo:
            return 0
        service = IngestionService(session, settings, get_vector_index(), get_embedding_service(), actor="cli")
        failed = 0
        for doc in todo:
            job = service.reindex_document(doc.id)
            failed += job.status != "succeeded"
            print(f"  {job.status:<10} {doc.filename}  job={job.id}")
    return 0 if not failed else 2


def cmd_recover(_args) -> int:
    from .ingestion import IngestionService

    settings, session = _session()
    with session:
        ids = IngestionService(session, settings, index=None, embedder=None).recover_interrupted_jobs()
    print(f"marked {len(ids)} job(s) as interrupted: {ids}")
    return 0


def _read_password(args) -> str:
    """--password-stdin reads one line from stdin; otherwise prompt twice without echo."""
    import getpass

    if args.password_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("passwords do not match")
    return first


def cmd_create_tenant(args) -> int:
    from .db.models import Tenant

    settings, session = _session()
    with session:
        if session.get(Tenant, args.tenant_id):
            print(f"tenant {args.tenant_id} already exists")
            return 1
        ensure_tenant(session, args.tenant_id, settings.taxonomy_seed_templates, settings.taxonomy_seed_document_types)
        tenant = session.get(Tenant, args.tenant_id)
        tenant.name = args.name or args.tenant_id
        session.commit()
    print(f"created tenant {args.tenant_id}")
    return 0


def cmd_create_user(args) -> int:
    """Create an account (or reuse one) and add it to a tenant with a role."""
    from .auth import create_user_with_membership
    from .db.models import Tenant
    from .errors import AppError as _AppError

    settings, session = _session()
    tenant_id = args.tenant or settings.tenant_id
    with session:
        if session.get(Tenant, tenant_id) is None:
            print(f"unknown tenant {tenant_id}; create it with create-tenant", file=sys.stderr)
            return 1
        try:
            m = create_user_with_membership(session, tenant_id=tenant_id, email=args.email, password=_read_password(args),
                                            role=args.role, display_name=args.name, actor="cli")
        except _AppError as exc:
            print(exc.message, file=sys.stderr)
            return 1
        print(f"{args.email} is {m.role} of {tenant_id}")
    return 0


def cmd_set_password(args) -> int:
    from sqlalchemy import select

    from .auth import normalize_email, revoke_sessions
    from .db.base import utcnow
    from .db.models import User
    from .errors import AppError as _AppError
    from .security import hash_password

    _, session = _session()
    with session:
        user = session.scalar(select(User).where(User.email == normalize_email(args.email)))
        if user is None:
            print("no such user", file=sys.stderr)
            return 1
        try:
            user.password_hash = hash_password(_read_password(args))
        except _AppError as exc:
            print(exc.message, file=sys.stderr)
            return 1
        user.password_changed_at = utcnow()
        revoke_sessions(session, user.id)
        session.commit()
    print("password changed; existing sessions were ended")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smartdocs_ai.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate").set_defaults(func=cmd_migrate)
    sub.add_parser("status").set_defaults(func=cmd_status)
    imp = sub.add_parser("import-files")
    imp.add_argument("directory")
    imp.set_defaults(func=cmd_import_files)
    sub.add_parser("recover").set_defaults(func=cmd_recover)
    rechunk = sub.add_parser("rechunk", help="re-index documents chunked with an older strategy")
    rechunk.add_argument("--all", action="store_true", help="re-index every live document")
    rechunk.add_argument("--dry-run", action="store_true", help="only report what would be re-indexed")
    rechunk.set_defaults(func=cmd_rechunk)
    tenant = sub.add_parser("create-tenant", help="create a workspace (seeded with the starter taxonomy)")
    tenant.add_argument("tenant_id")
    tenant.add_argument("--name")
    tenant.set_defaults(func=cmd_create_tenant)
    user = sub.add_parser("create-user", help="create an account and add it to a tenant")
    user.add_argument("--email", required=True)
    user.add_argument("--name")
    user.add_argument("--role", default="member", choices=["tenant_admin", "knowledge_manager", "member"])
    user.add_argument("--tenant", help="tenant ID (default: DEFAULT_TENANT_ID)")
    user.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    user.set_defaults(func=cmd_create_user)
    pw = sub.add_parser("set-password", help="set an account's password and end its sessions")
    pw.add_argument("--email", required=True)
    pw.add_argument("--password-stdin", action="store_true")
    pw.set_defaults(func=cmd_set_password)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
