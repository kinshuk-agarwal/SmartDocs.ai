"""Member activity for workspace admins: who did what, from records SmartDocs already keeps.

Sources (all scoped to one workspace):
- question logs (what each user asked, and the outcome);
- audit events whose actor is the user (sign-ins and sign-outs, document deletions, reindexing,
  classification and permission changes, taxonomy and member administration, access requests);
- ingestion jobs the user started (uploads, with their file names).

Nothing secret is exposed: no passwords, session tokens or document text. Viewing a user's activity
is itself audited ("admin.activity_viewed"), so the oversight is visible too.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.base import as_utc, utcnow
from .db.models import (
    AuditEvent, AuthSession, Document, IngestionJob, IngestionJobItem, Membership, QueryLog, User,
)

Kind = Literal["question", "sign_in", "sign_out", "upload", "document", "admin", "access"]
KINDS: tuple[str, ...] = ("question", "sign_in", "sign_out", "upload", "document", "admin", "access")
# Recorded alongside an upload, which the timeline already shows (with its files) from the ingestion job.
COVERED_BY_UPLOADS = frozenset({"document.created", "document.version_created"})

_TITLES = {
    "auth.login": "Signed in",
    "auth.logout": "Signed out",
    "document.deleted": "Deleted a document",
    "document.reindex_requested": "Reindexed a document",
    "document.permissions_updated": "Changed who can read a document",
    "document.classification_updated": "Classified a document",
    "document.classification_cleared": "Cleared a document's classification",
    "document.duplicate_detected": "Uploaded a duplicate",
    "document.temporary_purged": "Temporary document removed at sign-out",
    "member.access_requested": "Requested access",
    "member.added": "Added a member",
    "member.updated": "Changed a member",
    "member.removed": "Removed a member",
    "member.password_reset": "Reset a member's password",
    "member.request_approved": "Approved an access request",
    "member.request_rejected": "Rejected an access request",
    "admin.activity_viewed": "Viewed a member's activity",
    "security.prompt_attack_blocked": "Blocked: question tried to override the assistant's rules",
}


def _kind(action: str) -> str:
    if action == "auth.login":
        return "sign_in"
    if action == "auth.logout":
        return "sign_out"
    if action == "member.access_requested":
        return "access"
    if action.startswith("document."):
        return "document"
    return "admin"  # includes security.* (blocked prompt attacks), shown under "Admin changes"


def _title(action: str) -> str:
    return _TITLES.get(action) or action.replace(".", ": ").replace("_", " ").capitalize()


def member_summaries(db: Session, tenant_id: str, days: int = 30) -> list[dict[str, Any]]:
    """Every member of the workspace (pending requests included) with activity counts for ``days``."""
    since = utcnow() - timedelta(days=days)
    members = db.execute(select(Membership, User).join(User, User.id == Membership.user_id)
                         .where(Membership.tenant_id == tenant_id)).all()
    q = dict(db.execute(select(QueryLog.user_id, func.count()).where(
        QueryLog.tenant_id == tenant_id, QueryLog.created_at >= since).group_by(QueryLog.user_id)).all())
    q_failed = dict(db.execute(select(QueryLog.user_id, func.count()).where(
        QueryLog.tenant_id == tenant_id, QueryLog.created_at >= since, QueryLog.status != "ok")
        .group_by(QueryLog.user_id)).all())
    uploads = dict(db.execute(select(IngestionJob.created_by_user_id, func.count()).where(
        IngestionJob.tenant_id == tenant_id, IngestionJob.created_at >= since, IngestionJob.job_type == "upload")
        .group_by(IngestionJob.created_by_user_id)).all())
    audits = db.execute(select(AuditEvent.actor, AuditEvent.action, func.count(), func.max(AuditEvent.created_at)).where(
        AuditEvent.tenant_id == tenant_id, AuditEvent.created_at >= since).group_by(AuditEvent.actor, AuditEvent.action)).all()
    sign_ins: dict[str, int] = {}
    doc_actions: dict[str, int] = {}
    last_audit: dict[str, datetime] = {}
    for actor, action, n, at in audits:
        if action == "auth.login":
            sign_ins[actor] = sign_ins.get(actor, 0) + n
        elif action.startswith("document.") and action not in COVERED_BY_UPLOADS:
            doc_actions[actor] = doc_actions.get(actor, 0) + n
        at = as_utc(at)
        if at and (actor not in last_audit or at > last_audit[actor]):
            last_audit[actor] = at
    last_q = dict(db.execute(select(QueryLog.user_id, func.max(QueryLog.created_at)).where(
        QueryLog.tenant_id == tenant_id).group_by(QueryLog.user_id)).all())
    last_seen = dict(db.execute(select(AuthSession.user_id, func.max(AuthSession.last_seen_at)).where(
        AuthSession.tenant_id == tenant_id).group_by(AuthSession.user_id)).all())
    out = []
    for m, u in members:
        times = [t for t in (as_utc(last_q.get(u.id)), as_utc(last_seen.get(u.id)), last_audit.get(u.email)) if t]
        out.append({
            "user_id": u.id, "membership_id": m.id, "email": u.email, "display_name": u.display_name,
            "role": m.role, "status": m.status, "last_active_at": max(times) if times else None,
            "questions": q.get(u.id, 0), "failed_questions": q_failed.get(u.id, 0), "uploads": uploads.get(u.id, 0),
            "sign_ins": sign_ins.get(u.email, 0), "document_changes": doc_actions.get(u.email, 0),
        })
    out.sort(key=lambda r: (r["last_active_at"] is None, -(r["last_active_at"].timestamp() if r["last_active_at"] else 0)))
    return out


def member_timeline(db: Session, tenant_id: str, user: User, *, before: datetime | None = None, limit: int = 50,
                    kinds: list[str] | None = None) -> dict[str, Any]:
    """One member's actions, newest first. Page with ``before`` = the previous page's ``next_before``."""
    before = as_utc(before) or utcnow() + timedelta(seconds=1)
    want = set(kinds or KINDS)
    events: list[dict[str, Any]] = []

    if "question" in want:
        for log in db.scalars(select(QueryLog).where(QueryLog.tenant_id == tenant_id, QueryLog.user_id == user.id,
                                                     QueryLog.created_at < before)
                              .order_by(QueryLog.created_at.desc()).limit(limit)):
            trace = log.trace or {}
            outcome = ("failed: " + (log.error_code or "error")) if log.status != "ok" else (
                "asked to clarify" if trace.get("clarification") else
                "no answer: not enough evidence" if (trace.get("evidence") or {}).get("sufficient") is False else
                f"answered from {len(log.sources or [])} passage(s)")
            events.append({"at": as_utc(log.created_at), "kind": "question", "title": log.query,
                           "detail": outcome, "status": "error" if log.status != "ok" else "ok",
                           "conversation_id": log.conversation_id, "document_id": None})

    audit_kinds = want & {"sign_in", "sign_out", "document", "admin", "access"}
    if audit_kinds:
        rows = list(db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant_id, AuditEvent.actor == user.email,
                                                        AuditEvent.created_at < before)
                               .order_by(AuditEvent.created_at.desc()).limit(limit * 2)))
        doc_ids = [r.entity_id for r in rows if r.entity_type == "document"]
        names = dict(db.execute(select(Document.id, Document.filename).where(Document.id.in_(doc_ids))).all()) if doc_ids else {}
        for r in rows:
            kind = _kind(r.action)
            if kind not in audit_kinds or r.action in COVERED_BY_UPLOADS:
                continue
            details = r.details or {}
            subject = (names.get(r.entity_id) or details.get("filename") or details.get("email")
                       or details.get("name") or (f"{details['category'].replace('_', ' ')}: \u201c{details.get('matched')}\u201d"
                                                  if r.action.startswith("security.") else "") or "")
            events.append({"at": as_utc(r.created_at), "kind": kind, "title": _title(r.action),
                           "detail": str(subject)[:200] or None, "status": "ok", "conversation_id": None,
                           "document_id": r.entity_id if r.entity_type == "document" and r.entity_id in names else None})

    if "upload" in want:
        jobs = list(db.scalars(select(IngestionJob).where(IngestionJob.tenant_id == tenant_id,
                                                          IngestionJob.created_by_user_id == user.id,
                                                          IngestionJob.created_at < before)
                               .order_by(IngestionJob.created_at.desc()).limit(limit)))
        files: dict[str, list[str]] = {}
        if jobs:
            for job_id, filename in db.execute(select(IngestionJobItem.job_id, IngestionJobItem.filename)
                                               .where(IngestionJobItem.job_id.in_([j.id for j in jobs]))):
                files.setdefault(job_id, []).append(filename)
        for j in jobs:
            names_ = files.get(j.id, [])
            title = "Uploaded " + (names_[0] if len(names_) == 1 else f"{len(names_)} files") if j.job_type == "upload" \
                else f"Started a {j.job_type} job"
            events.append({"at": as_utc(j.created_at), "kind": "upload", "title": title,
                           "detail": ", ".join(names_[:5]) + (f" and {len(names_) - 5} more" if len(names_) > 5 else "")
                           + f" · {j.status.replace('_', ' ')}",
                           "status": "error" if j.status in ("failed", "partially_failed") else "ok",
                           "conversation_id": None, "document_id": None})

    events.sort(key=lambda e: e["at"], reverse=True)
    page = events[:limit]
    return {"events": page, "next_before": page[-1]["at"] if len(events) > limit else None}
