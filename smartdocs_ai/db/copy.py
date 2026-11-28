"""Copy every row of one SmartDocs database into another (e.g. SQLite -> PostgreSQL).

    python -m smartdocs_ai.cli copy-database --target postgresql+psycopg://user@host:5432/smartdocs

The source must be at the current schema revision; the target is migrated to it first and must
be empty, so nothing is ever overwritten. Rows are copied table by table in foreign-key order
(self-references such as subdomains are copied parents first) inside one target transaction,
then the row count of every table is compared. The source is only read. Chroma and the stored
files are not touched: vectors are keyed by chunk ID and chunk IDs are copied unchanged.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import Table, func, select

from . import migrate
from .base import Base
from .session import make_engine

BATCH = 500


class CopyError(RuntimeError):
    pass


def _parents_first(table: Table, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order rows so a row referencing another row of the same table comes after it."""
    self_fks = [(fk.parent.name, fk.column.name) for fk in table.foreign_keys if fk.column.table is table]
    if not self_fks or not rows:
        return rows
    (child_col, parent_col), = self_fks
    placed: set[Any] = set()
    ordered: list[dict[str, Any]] = []
    pending = rows
    while pending:
        ready = [r for r in pending if r[child_col] is None or r[child_col] in placed]
        if not ready:
            raise CopyError(f"{table.name}: rows reference missing parents ({len(pending)} left)")
        for r in ready:
            placed.add(r[parent_col])
        ordered.extend(ready)
        ready_ids = {id(r) for r in ready}
        pending = [r for r in pending if id(r) not in ready_ids]
    return ordered


def copy_database(source_url: str, target_url: str) -> dict[str, int]:
    """Copy all rows; returns ``{table: rows copied}``. Raises CopyError if a check fails."""
    if source_url == target_url:
        raise CopyError("source and target are the same database")
    source = make_engine(source_url)
    head = migrate.head_revision(source_url)
    if migrate.current_revision(source) != head:
        raise CopyError(f"source is at revision {migrate.current_revision(source)!r}, expected {head!r}: "
                        "upgrade it first (python -m smartdocs_ai.cli migrate)")
    migrate.upgrade(target_url)
    target = make_engine(target_url)
    tables = Base.metadata.sorted_tables
    with target.connect() as conn:
        non_empty = [t.name for t in tables if conn.scalar(select(func.count()).select_from(t))]
    if non_empty:
        raise CopyError(f"target database is not empty ({', '.join(non_empty)}); refusing to overwrite")

    copied: dict[str, int] = {}
    try:
        with source.connect() as src, target.begin() as dst:
            for table in tables:
                rows = _parents_first(table, [dict(r._mapping) for r in src.execute(select(table))])
                for start in range(0, len(rows), BATCH):
                    dst.execute(table.insert(), rows[start:start + BATCH])
                copied[table.name] = len(rows)
        with source.connect() as src, target.connect() as dst:
            mismatched = {
                t.name: (src.scalar(select(func.count()).select_from(t)), dst.scalar(select(func.count()).select_from(t)))
                for t in tables
            }
            mismatched = {k: v for k, v in mismatched.items() if v[0] != v[1]}
        if mismatched:
            raise CopyError(f"row counts differ after copying: {mismatched}")
    finally:
        source.dispose()
        target.dispose()
    return copied
