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


def cmd_evaluate(args) -> int:
    """Run a retrieval evaluation dataset (evaluation/datasets/<name>) and print its metrics."""
    from .embedding import get_embedding_service
    from .errors import AppError
    from .evaluation import get_dataset, list_datasets, run_evaluation
    from .vector_store import get_vector_index

    settings = get_settings()
    if args.list or not args.dataset:
        for d in list_datasets(settings):
            state = (f"v{d['version']} {d['purpose']} {d['mode']} {d['query_count']} queries, "
                     f"{d['unverified_queries']} unverified") if d["valid"] else f"INVALID: {d['error']}"
            print(f"{d['name']}: {state}")
        return 0
    _, session = _session()
    with session:
        try:
            ds = get_dataset(settings, args.dataset)
            run = run_evaluation(session, settings, get_vector_index(), get_embedding_service(), ds,
                                 principal=None, access=None, owner_tenant_id=args.tenant or settings.tenant_id,
                                 actor="cli", allow_unverified=args.allow_unverified)
        except AppError as exc:
            print(f"error ({exc.code}): {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"run_id": run.id, "metrics": run.metrics, "results": [
                {"query_id": r.query_id, "category": r.category, "status": r.status, "error": r.error,
                 "metrics": r.metrics, "first_relevant_rank": r.first_relevant_rank, "top_distance": r.top_distance}
                for r in run.results]}, indent=2))
            return 0
        print(f"run {run.id}: {run.dataset_name} v{run.dataset_version} ({run.dataset_purpose}), "
              f"model {run.embedding_model}, index {run.index_version}, {run.duration_ms} ms")
        if run.preliminary:
            print("PRELIMINARY: smoke-test dataset or unverified labels - not a retrieval baseline")
        for name, value in (run.metrics or {}).get("overall", {}).items():
            mean = "n/a" if value["mean"] is None else f"{value['mean']:.3f}"
            print(f"  {name:<13} {mean:>6}  (over {value['n']} queries)")
        for r in run.results:
            m = r.metrics or {}
            line = " ".join(f"{k}={m[k]:.2f}" for k in ("recall@10", "mrr", "ndcg@10") if m.get(k) is not None)
            print(f"  [{r.status}] {r.query_id} ({r.category}) first_relevant={r.first_relevant_rank} "
                  f"top_distance={r.top_distance:.3f} {line}" if r.top_distance is not None else
                  f"  [{r.status}] {r.query_id} ({r.category}) no results")
            if r.error:
                print(f"      {r.error}")
    return 0


def cmd_build_graph(args) -> int:
    """(Re)extract the knowledge graph of every live document's current version in a tenant."""
    from sqlalchemy import select

    from .db.models import Document, DocumentStatus, DocumentVersion
    from .graph import sync_version_graph

    settings, session = _session()
    tenant = args.tenant or settings.tenant_id
    with session:
        versions = list(session.scalars(
            select(DocumentVersion).join(Document, Document.current_version_id == DocumentVersion.id)
            .where(Document.tenant_id == tenant, Document.status == DocumentStatus.INDEXED)))
        totals = {"documents": 0, "mentions": 0, "relations": 0}
        for version in versions:
            counts = sync_version_graph(session, version)
            session.commit()
            totals["documents"] += 1
            totals["mentions"] += counts["mentions"]
            totals["relations"] += counts["relations"]
            print(f"{version.original_filename}: {counts['mentions']} mentions, {counts['relations']} relations")
        print(json.dumps(totals))
    return 0


def cmd_purge_temporary(_args) -> int:
    """Purge temporary documents of every ended session (expired, revoked or signed out)."""
    from .ingestion import purge_temporary_documents
    from .vector_store import get_vector_index

    settings, session = _session()
    with session:
        print(json.dumps(purge_temporary_documents(session, settings, get_vector_index())))
    return 0


def cmd_copy_database(args) -> int:
    """Copy the configured database (or --source) into an empty --target, e.g. SQLite -> PostgreSQL."""
    from .config import get_settings
    from .db.copy import CopyError, copy_database

    source = args.source or get_settings().database_url
    try:
        counts = copy_database(source, args.target)
    except CopyError as exc:
        print(f"copy failed, target left unchanged: {exc}", file=sys.stderr)
        return 1
    for table, n in counts.items():
        print(f"{table:28} {n}")
    print(f"copied {sum(counts.values())} rows; row counts verified. Point DATABASE_URL at the target to use it.")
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
    cp = sub.add_parser("copy-database", help="copy every row into an empty database (e.g. SQLite -> PostgreSQL)")
    cp.add_argument("--target", required=True, help="SQLAlchemy URL of the empty target database")
    cp.add_argument("--source", help="SQLAlchemy URL of the source (default: DATABASE_URL)")
    cp.set_defaults(func=cmd_copy_database)
    bg = sub.add_parser("build-graph", help="(re)extract the knowledge graph of a tenant's documents")
    bg.add_argument("--tenant", help="tenant ID (default: DEFAULT_TENANT_ID)")
    bg.set_defaults(func=cmd_build_graph)
    sub.add_parser("purge-temporary", help="purge temporary documents of ended sessions").set_defaults(func=cmd_purge_temporary)
    ev = sub.add_parser("evaluate", help="run a retrieval evaluation dataset (evaluation/datasets/<name>)")
    ev.add_argument("dataset", nargs="?", help="dataset name; omit (or --list) to list datasets")
    ev.add_argument("--list", action="store_true", help="list the available datasets")
    ev.add_argument("--allow-unverified", action="store_true",
                    help="run although some relevance labels are not verified (the run is marked preliminary)")
    ev.add_argument("--tenant", help="workspace the run belongs to (default: DEFAULT_TENANT_ID)")
    ev.add_argument("--json", action="store_true", help="print the run as JSON")
    ev.set_defaults(func=cmd_evaluate)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
