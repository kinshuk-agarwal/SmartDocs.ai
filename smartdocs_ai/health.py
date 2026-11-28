"""Service topology: the runtime health of every SmartDocs component and the data flows between them.

Nothing here is a hard-coded status. Each component is judged from evidence gathered at request time:

- **Live probes**: ``SELECT 1`` and the Alembic revision; a Chroma count with SQL-vs-Chroma
  consistency (``queries.index_stats``); an embedding of a short text; the LLM server's model
  list; a BM25 index lookup; and self-tests of the pure pipeline stages (intent detection, RRF,
  NetworkX path finding).
- **Recorded activity** from existing instrumentation over the last ``WINDOW_HOURS``:
  - ingestion stage rows (store / parse / chunk / persist_chunks / embed / index / verify,
    including the graph extraction result each persist_chunks stage records);
  - query logs and their traces (route, retrieval hits, graph use, generation time, and the
    component a failed question failed in);
  - job leases and worker heartbeats.

Statuses:

- ``ok``: working.
- ``degraded``: working, with failures in the last hour, or a probe passing while the last use
  failed.
- ``down``: a probe failed, or the most recent use failed.
- ``idle``: a required component with nothing to judge (no recent use and no probe).
- ``inactive``: an optional component that is turned off or not in use. This is not a failure.

Everything is tenant-scoped except shared infrastructure (database, worker processes, model
servers). Error messages come from this tenant's ingestion stages, or are error codes; question
text is never included.
"""
from __future__ import annotations

import json
import logging
import os
import time
import traceback
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Literal

import networkx as nx
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .config import Settings
from .db import migrate
from .db.base import as_utc, utcnow
from .db.models import (
    AuditEvent, AuthSession, Document, DocumentVersion, GraphEntity, GraphRelation, IngestionJob, IngestionStage,
    JobStatus, QueryLog, WorkerHeartbeat,
)
from .embedding import EmbeddingService
from .hybrid import BM25_CACHE, rrf_fuse
from .vector_store import VectorIndex

logger = logging.getLogger("smartdocs_ai.health")

Status = Literal["ok", "degraded", "down", "idle", "inactive"]
WINDOW_HOURS = 24
RECENT = timedelta(hours=1)  # failures this recent make a working component "degraded"
REFRESH_SECONDS = 15
PROBE_TTL = 20.0  # seconds a model-server probe result is reused (the UI refreshes every 15 s)
HEARTBEAT_STALE = timedelta(seconds=45)  # three missed worker heartbeats (worker.HEARTBEAT_SECONDS)
QUEUE_STALL = timedelta(minutes=5)  # a due job waiting this long with workers alive is "degraded"
MAX_LOGS = 500
MAX_ERRORS = 5

# --------------------------------------------------------------------------- failure attribution

_CODE_COMPONENT = {
    "llm_provider_error": "llm",
    "embedding_provider_error": "embedding",
    "vector_index_error": "chroma",
    "index_configuration_error": "chroma",
    "storage_error": "database",
}
_MODULE_COMPONENT = {
    "graph": "graph", "vector_store": "chroma", "embedding": "embedding", "orchestration": "orchestration",
    "access": "auth", "auth": "auth", "principal": "auth", "knowledge_areas": "orchestration",
}


def failure_origin(exc: BaseException) -> dict[str, Any]:
    """Where an unexpected exception was raised: its type and the innermost SmartDocs frame."""
    frames = traceback.extract_tb(exc.__traceback__)
    ours = [f for f in frames if "smartdocs_ai" in Path(f.filename).parts]
    last = ours[-1] if ours else (frames[-1] if frames else None)
    cause = exc.__cause__
    return {"type": type(exc).__name__, "library": type(exc).__module__.split(".")[0],
            "module": Path(last.filename).stem if last else None, "function": last.name if last else None,
            "cause": type(cause).__name__ if cause is not None else None}


def failed_component(error_code: str | None, origin: dict[str, Any] | None) -> str:
    """The component a failed question failed in."""
    if error_code in _CODE_COMPONENT:
        return _CODE_COMPONENT[error_code]
    origin = origin or {}
    if origin.get("library") == "sqlalchemy" or str(origin.get("type", "")).endswith(("OperationalError", "DatabaseError")):
        return "database"
    module, function = origin.get("module"), origin.get("function") or ""
    if module == "hybrid":
        return "rrf" if function == "rrf_fuse" else "orchestration" if function == "route_query" else "bm25"
    if module == "rag_pipeline":
        return "answer" if function in ("generate_answer", "cited_ranks", "_format_context", "_source") else "dense"
    return _MODULE_COMPONENT.get(module or "", "api")


# --------------------------------------------------------------------------- model-server probes


@dataclass
class ProbeResult:
    ok: bool
    detail: str
    latency_ms: int | None = None


_PROBE_CACHE: dict[str, tuple[float, ProbeResult]] = {}


def _cached(key: str, fn: Callable[[], ProbeResult]) -> ProbeResult:
    hit = _PROBE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < PROBE_TTL:
        return hit[1]
    result = fn()
    _PROBE_CACHE[key] = (time.monotonic(), result)
    return result


def probe_llm(settings: Settings) -> ProbeResult | None:
    """Ollama: is the server reachable and is the configured model pulled? (``GET /api/tags``; no
    generation). Hosted providers are not probed (each call is billed): returns None."""
    if settings.llm_provider != "ollama":
        return None
    base = (settings.ollama_base_url or os.getenv("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
    if "://" not in base:
        base = f"http://{base}"

    def run() -> ProbeResult:
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(f"{base}/api/tags", timeout=2) as r:  # noqa: S310 - configured URL
                models = [m.get("name", "") for m in json.loads(r.read() or b"{}").get("models", [])]
        except Exception as exc:
            return ProbeResult(False, f"Ollama server unreachable ({type(exc).__name__})")
        ms = int((time.perf_counter() - t0) * 1000)
        want = settings.ollama_model
        if not any(m == want or m.split(":")[0] == want.split(":")[0] for m in models):
            return ProbeResult(False, f"model {want} is not pulled on the Ollama server", ms)
        return ProbeResult(True, f"Ollama reachable, {want} available", ms)

    return _cached(f"llm:{base}:{settings.ollama_model}", run)


def probe_embedder(embedder: EmbeddingService) -> ProbeResult | None:
    """Embed a short text with the configured model. Hosted providers are not probed: None."""
    if embedder.provider == "openai":
        return None

    def run() -> ProbeResult:
        t0 = time.perf_counter()
        try:
            vector = embedder.embed_query("health check")
        except Exception as exc:
            return ProbeResult(False, f"embedding failed ({type(exc).__name__})")
        return ProbeResult(bool(vector), f"{len(vector)}-dimensional vector", int((time.perf_counter() - t0) * 1000))

    return _cached(f"embed:{embedder.provider}:{embedder.model_name}:{id(embedder)}", run)


# --------------------------------------------------------------------------- building blocks


@dataclass
class Event:
    at: datetime
    ok: bool
    message: str = ""
    source: str = ""


@dataclass
class Node:
    id: str
    label: str
    role: str
    pipelines: list[str]
    optional: bool = False
    status: Status = "idle"
    summary: str = ""
    checks: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)

    def check(self, label: str, value: Any, status: Status | None = None) -> None:
        self.checks.append({"label": label, "value": str(value), "status": status})


def _ago(at: datetime | None, now: datetime) -> str:
    if at is None:
        return "never"
    s = int((now - at).total_seconds())
    return f"{s} s ago" if s < 120 else f"{s // 60} min ago" if s < 7200 else f"{s // 3600} h ago"


def judge(node: Node, events: list[Event], now: datetime, probe: ProbeResult | None = None,
          idle: str = "No recent activity to judge") -> None:
    """Set a node's status from its probe (if any) and its recorded activity (newest first)."""
    events = sorted(events, key=lambda e: e.at, reverse=True)
    failures = [e for e in events if not e.ok]
    node.errors = [{"at": e.at, "source": e.source, "message": e.message} for e in failures[:MAX_ERRORS]]
    used = f"{len(events)} use(s) in {WINDOW_HOURS} h, {len(failures)} failed" if events else ""
    if probe is not None and not probe.ok:
        node.status, node.summary = "down", probe.detail
    elif events and not events[0].ok:
        node.status = "degraded" if probe is not None else "down"
        node.summary = f"Last use failed ({_ago(events[0].at, now)})" + (": probe passes now" if probe else "")
    elif any(e.at >= now - RECENT for e in failures):
        node.status, node.summary = "degraded", f"Failures in the last hour; last use succeeded · {used}"
    elif events or probe is not None:
        node.status, node.summary = "ok", used or probe.detail  # type: ignore[union-attr]
    else:
        node.status, node.summary = "idle", idle
    if probe is not None:
        node.check("Live probe", probe.detail + (f" ({probe.latency_ms} ms)" if probe.latency_ms is not None else ""),
                   "ok" if probe.ok else "down")
    node.check(f"Activity ({WINDOW_HOURS} h)", f"{len(events)} use(s), {len(failures)} failed" if events else "none",
               ("degraded" if failures else "ok") if events else None)


def _guard(node: Node, fn: Callable[[], None]) -> None:
    """A check that raises marks its node down rather than failing the whole topology."""
    try:
        fn()
    except Exception as exc:
        logger.warning("Health check for %s failed", node.id, exc_info=True)
        node.status, node.summary = "down", f"Health check failed: {type(exc).__name__}"
        node.errors.insert(0, {"at": utcnow(), "source": "health check", "message": f"{type(exc).__name__}: {exc}"[:500]})


# --------------------------------------------------------------------------- the topology


def service_topology(*, session: Session, settings: Settings, tenant_id: str, index: VectorIndex,
                     embedder: EmbeddingService, llm_probe: ProbeResult | None, client: str | None,
                     started_at: datetime, app_version: str) -> dict[str, Any]:
    now = utcnow()
    since = now - timedelta(hours=WINDOW_HOURS)
    inline = settings.ingestion_mode == "inline"
    strategy = settings.retrieval_strategy
    N = {n.id: n for n in [
        Node("frontend", "React frontend", "Web client", ["ingestion", "query"]),
        Node("api", "FastAPI backend", "HTTP API", ["ingestion", "query"]),
        Node("auth", "Authentication", "Sessions and permissions", ["ingestion", "query"]),
        Node("worker", "Ingestion worker", "Background job runner", ["ingestion"], optional=True),
        Node("extraction", "Extraction & chunking", "Parse, clean, chunk, persist", ["ingestion"]),
        Node("embedding", "Embedding model", settings.embedding_model_name, ["ingestion", "query"]),
        Node("chroma", "Chroma", "Vector index", ["ingestion", "query"]),
        Node("database", "SQL database", "SQL system of record", ["ingestion", "query"]),
        Node("orchestration", "Query orchestration", "Intent, scope, evidence check", ["query"]),
        Node("dense", "Dense retrieval", "Nearest-neighbour search", ["query"], optional=strategy == "keyword"),
        Node("bm25", "BM25", "Keyword search", ["query"], optional=True),
        Node("rrf", "RRF fusion", "Reciprocal rank fusion", ["query"], optional=True),
        Node("graph", "GraphRAG", "Knowledge graph on NetworkX", ["ingestion", "query"], optional=True),
        Node("llm", "LLM", f"{settings.llm_provider} · {settings.ollama_model if settings.llm_provider == 'ollama' else settings.openai_chat_model}", ["query"]),
        Node("answer", "Answer generation", "Grounded answer and citations", ["query"]),
    ]}
    events: dict[str, list[Event]] = {k: [] for k in N}
    traffic: dict[str, int] = {}

    # ---- recorded query activity (this tenant) -----------------------------------------------
    logs = session.execute(
        select(QueryLog.created_at, QueryLog.status, QueryLog.error_code, QueryLog.trace, QueryLog.citations)
        .where(QueryLog.tenant_id == tenant_id, QueryLog.created_at >= since)
        .order_by(QueryLog.created_at.desc()).limit(MAX_LOGS)).all()
    for at, status, code, trace, citations in logs:
        at, t = as_utc(at), trace or {}
        route = (t.get("route") or {})
        if status != "ok":
            comp = failed_component(code, t.get("error"))
            where = t.get("error") or {}
            detail = code or "error"
            if where.get("module"):
                detail += f" in {where['module']}.{where.get('function')}"
            if where.get("cause") or (code == "internal_error" and where.get("type")):
                detail += f" ({where.get('cause') or where.get('type')})"
            events[comp].append(Event(at, False, detail, "question"))
            continue
        fused = route.get("strategy") == "hybrid" and "dense_hits" in t and "keyword_hits" in t
        used = {
            "api": True, "auth": True, "orchestration": True, "database": True,
            "embedding": "embed_ms" in t, "dense": "dense_hits" in t, "chroma": "dense_hits" in t,
            "bm25": "keyword_hits" in t, "rrf": fused, "graph": "graph" in t,
            "answer": "generate_ms" in t, "llm": "generate_ms" in t,
        }
        for comp, flag in used.items():
            if flag:
                events[comp].append(Event(at, True))
        for edge, flag in (("q:frontend-api", True), ("q:api-auth", True), ("q:auth-orchestration", True),
                           ("q:orchestration-embedding", used["embedding"]), ("q:embedding-dense", used["dense"]),
                           ("q:dense-chroma", used["dense"]), ("q:orchestration-bm25", used["bm25"]),
                           ("q:database-bm25", used["bm25"]), ("q:dense-rrf", fused), ("q:bm25-rrf", fused),
                           ("q:orchestration-graph", used["graph"]), ("q:database-graph", used["graph"]),
                           ("q:graph-answer", bool((t.get("graph") or {}).get("used"))),
                           ("q:rrf-answer", fused and used["answer"]),
                           ("q:dense-answer", used["dense"] and not fused and used["answer"]),
                           ("q:bm25-answer", used["bm25"] and not fused and used["answer"]),
                           ("q:answer-llm", used["llm"]), ("q:database-answer", used["answer"])):
            if flag:
                traffic[edge] = traffic.get(edge, 0) + 1
    questions = len(logs)
    cited = sum(1 for _, s, _, t, c in logs if s == "ok" and t and "generate_ms" in t and c)
    generated = sum(1 for _, s, _, t, _ in logs if s == "ok" and t and "generate_ms" in t)
    refused = sum(1 for _, s, _, t, _ in logs if s == "ok" and t and (t.get("evidence") or {}).get("sufficient") is False)

    # ---- recorded ingestion activity (this tenant) -------------------------------------------
    stages = session.execute(
        select(IngestionStage.stage, IngestionStage.status, IngestionStage.error, IngestionStage.started_at,
               IngestionStage.finished_at, IngestionStage.details, IngestionStage.output_count, Document.filename)
        .join(IngestionJob, IngestionJob.id == IngestionStage.job_id)
        .outerjoin(DocumentVersion, DocumentVersion.id == IngestionStage.document_version_id)
        .outerjoin(Document, Document.id == DocumentVersion.document_id)
        .where(IngestionJob.tenant_id == tenant_id, IngestionStage.started_at >= since)
        .order_by(IngestionStage.started_at.desc()).limit(4 * MAX_LOGS)).all()
    stage_component = {"store": "extraction", "parse": "extraction", "chunk": "extraction",
                       "persist_chunks": "extraction", "embed": "embedding", "index": "chroma", "verify": "chroma"}
    for stage, status, error, started, finished, details, output, filename in stages:
        at = as_utc(finished or started)
        comp = stage_component.get(stage)
        if comp is None:
            continue
        ok = status != "failed"
        msg = f"{stage}: {error or status}" + (f" ({filename})" if filename else "")
        events[comp].append(Event(at, ok and status != "partial", msg if (not ok or status == "partial") else "",
                                  f"ingestion · {stage}"))
        if stage == "persist_chunks":
            g = (details or {}).get("graph")
            if isinstance(g, dict):
                failed = "error" in g
                events["graph"].append(Event(at, not failed, f"graph extraction: {g.get('error')}" + (f" ({filename})" if filename else "") if failed else "", "ingestion · graph"))
                traffic["i:extraction-graph"] = traffic.get("i:extraction-graph", 0) + 1
                if not failed:
                    traffic["i:graph-database"] = traffic.get("i:graph-database", 0) + 1
            if ok:
                traffic["i:extraction-database"] = traffic.get("i:extraction-database", 0) + 1
        if stage == "embed" and ok:
            traffic["i:extraction-embedding"] = traffic.get("i:extraction-embedding", 0) + 1
        if stage == "index" and ok:
            traffic["i:embedding-chroma"] = traffic.get("i:embedding-chroma", 0) + 1
    jobs = session.execute(select(IngestionJob.claimed_by, func.count()).where(
        IngestionJob.tenant_id == tenant_id, IngestionJob.created_at >= since).group_by(IngestionJob.claimed_by)).all()
    jobs_total = sum(n for _, n in jobs)
    traffic["i:frontend-api"] = traffic["i:api-auth"] = jobs_total
    traffic["i:api-worker" if not inline else "i:api-extraction"] = jobs_total
    traffic["i:worker-extraction"] = sum(n for by, n in jobs if by)

    # ---- frontend / api / auth ---------------------------------------------------------------
    fe = N["frontend"]
    fe.status, fe.summary = "ok", "This request came from the client"
    fe.check("Client", client or "unknown", "ok")

    api = N["api"]
    api.check("Version", app_version)
    api.check("Uptime", _ago(started_at, now).replace(" ago", ""))
    api.check("Ingestion mode", settings.ingestion_mode)
    judge(api, events["api"], now, ProbeResult(True, "Serving requests"))
    if api.status == "ok":
        api.summary = f"Serving requests · {questions} question(s) in {WINDOW_HOURS} h"

    auth = N["auth"]

    def check_auth() -> None:
        active = session.scalar(select(func.count()).select_from(AuthSession).where(
            AuthSession.tenant_id == tenant_id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > now))
        logins = session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id, AuditEvent.action == "auth.login", AuditEvent.created_at >= since))
        auth.check("Active sessions", active)
        auth.check(f"Sign-ins ({WINDOW_HOURS} h)", logins)
        judge(auth, events["auth"], now, ProbeResult(True, "This request was authenticated and authorized"))
    _guard(auth, check_auth)

    # ---- database ------------------------------------------------------------------------------
    db = N["database"]

    def check_db() -> None:
        engine = session.get_bind()
        dialect = engine.dialect.name
        db.label = {"postgresql": "PostgreSQL", "sqlite": "SQLite"}.get(dialect, dialect)
        t0 = time.perf_counter()
        session.execute(text("SELECT 1"))
        ms = int((time.perf_counter() - t0) * 1000)
        db.check("Engine", dialect + ("" if dialect == "postgresql" else " (PostgreSQL not configured)"))
        current, head = migrate.current_revision(engine), migrate.head_revision(settings.database_url)
        db.check("Schema revision", f"{current} (latest {head})", "ok" if current == head else "degraded")
        judge(db, events["database"], now, ProbeResult(True, "SELECT 1 succeeded", ms))
        if current != head:
            db.status, db.summary = "degraded", f"Schema at {current}, code expects {head}: run migrations"
    _guard(db, check_db)

    # ---- worker ------------------------------------------------------------------------------
    wk = N["worker"]

    def check_worker() -> None:
        due = (IngestionJob.status == JobStatus.QUEUED) & (
            IngestionJob.next_attempt_at.is_(None) | (IngestionJob.next_attempt_at <= now))
        waiting, oldest = session.execute(select(func.count(), func.min(IngestionJob.created_at)).where(
            due, IngestionJob.tenant_id == tenant_id)).one()
        wk.check("Jobs waiting", waiting)
        if inline:
            wk.status = "inactive"
            wk.summary = "Not used: ingestion runs inside the API process (INGESTION_MODE=inline)"
            return
        beats = session.execute(select(WorkerHeartbeat).where(WorkerHeartbeat.last_seen_at >= since)).scalars().all()
        alive = [b for b in beats if b.stopped_at is None and as_utc(b.last_seen_at) >= now - HEARTBEAT_STALE]
        leased = session.scalar(select(func.count()).select_from(IngestionJob).where(
            IngestionJob.status == JobStatus.RUNNING, IngestionJob.lease_expires_at > now))
        expired = session.scalar(select(func.count()).select_from(IngestionJob).where(
            IngestionJob.status == JobStatus.RUNNING, IngestionJob.lease_expires_at <= now))
        last = max((as_utc(b.last_seen_at) for b in beats), default=None)
        wk.check("Workers reporting", f"{len(alive)} alive" + (f", {len(beats) - len(alive)} stopped or silent" if len(beats) > len(alive) else ""),
                 "ok" if alive or leased else "down")
        wk.check("Last heartbeat", _ago(last, now))
        wk.check("Jobs with a live lease", leased)
        for b in beats:
            if b.last_error and b.last_error_at and as_utc(b.last_error_at) >= since:
                events["worker"].append(Event(as_utc(b.last_error_at), False, b.last_error, "worker loop"))
        events["worker"].sort(key=lambda e: e.at, reverse=True)
        wk.errors = [{"at": e.at, "source": e.source, "message": e.message} for e in events["worker"][:MAX_ERRORS]]
        oldest = as_utc(oldest)
        if not alive and not leased:
            wk.status = "down"
            wk.summary = (f"No worker has reported in {int(HEARTBEAT_STALE.total_seconds())} s"
                          + (f"; {waiting} job(s) waiting" if waiting else "") + " · start: python -m smartdocs_ai.worker")
        elif expired:
            wk.status, wk.summary = "degraded", f"{expired} running job(s) with an expired lease (will be reclaimed)"
        elif waiting and oldest and oldest < now - QUEUE_STALL:
            wk.status, wk.summary = "degraded", f"{waiting} job(s) waiting, oldest {_ago(oldest, now)}"
        else:
            wk.status = "ok"
            wk.summary = f"{len(alive) or 'A'} worker(s) alive" + (f", {leased} job(s) in progress" if leased else ", queue empty" if not waiting else f", {waiting} queued")
    _guard(wk, check_worker)

    # ---- extraction ----------------------------------------------------------------------------
    judge(N["extraction"], events["extraction"], now, idle=f"No documents ingested in the last {WINDOW_HOURS} h")
    N["extraction"].check("Chunking", f"{settings.chunking_mode}")

    # ---- embedding -----------------------------------------------------------------------------
    em = N["embedding"]
    _guard(em, lambda: (em.check("Provider", embedder.provider),
                        judge(em, events["embedding"], now, probe_embedder(embedder))))

    # ---- chroma --------------------------------------------------------------------------------
    ch = N["chroma"]

    def check_chroma() -> None:
        from .queries import index_stats
        t0 = time.perf_counter()
        stats = index_stats(session, tenant_id, index)
        ms = int((time.perf_counter() - t0) * 1000)
        ch.check("Mode", "server" if settings.chroma_host else "embedded")
        ch.check("Collection", index.collection_name)
        ch.check("Vectors (this workspace)", stats["chroma_vectors"])
        ch.check("Indexed SQL records", stats["sql_indexed_vectors"])
        ch.check("SQL and Chroma agree", "yes" if stats["consistent"] else "no", "ok" if stats["consistent"] else "degraded")
        judge(ch, events["chroma"], now, ProbeResult(True, "Collection reachable", ms))
        if not stats["consistent"] and ch.status == "ok":
            ch.status, ch.summary = "degraded", "SQL and Chroma disagree: run full verification below"
    _guard(ch, check_chroma)

    # ---- query pipeline --------------------------------------------------------------------------
    orch = N["orchestration"]

    def check_orch() -> None:
        from .orchestration import detect_intent
        intent = detect_intent("How is the alpha service connected to the beta gateway?", [])  # deterministic self-test
        orch.check("Intent self-test", "passes" if intent.intent == "relationship" else f"got {intent.intent}",
                   "ok" if intent.intent == "relationship" else "down")
        if intent.intent != "relationship":
            orch.status, orch.summary = "down", "Intent detection self-test failed"
            return
        orch.check("Retrieval strategy", strategy)
        orch.check(f"Questions ({WINDOW_HOURS} h)", questions)
        orch.check("Refused for insufficient evidence", refused)
        judge(orch, events["orchestration"], now, idle=f"No questions in the last {WINDOW_HOURS} h")
    _guard(orch, check_orch)

    dn = N["dense"]
    judge(dn, events["dense"], now, idle=f"Not used in the last {WINDOW_HOURS} h")
    if strategy == "keyword":
        dn.status, dn.summary = "inactive", "Turned off: RETRIEVAL_STRATEGY=keyword"

    bm = N["bm25"]

    def check_bm25() -> None:
        if strategy == "semantic":
            bm.status, bm.summary = "inactive", "Turned off: RETRIEVAL_STRATEGY=semantic"
            return
        t0 = time.perf_counter()
        n = len(BM25_CACHE.get(session, tenant_id, index.collection_name))
        bm.check("Index", f"{n} passage(s) ({int((time.perf_counter() - t0) * 1000)} ms)", "ok")
        judge(bm, events["bm25"], now, idle=f"Not used in the last {WINDOW_HOURS} h")
        if bm.status == "idle":
            bm.status = "inactive"
            bm.summary = f"Ready ({n} passages) but not used in the last {WINDOW_HOURS} h: the router chose dense search"
    _guard(bm, check_bm25)

    rr = N["rrf"]

    def check_rrf() -> None:
        if strategy in ("semantic", "keyword"):
            rr.status, rr.summary = "inactive", f"Turned off: RETRIEVAL_STRATEGY={strategy}"
            return
        fused = [d for d, _ in rrf_fuse([["a", "b"], ["b", "c"]])]
        rr.check("Self-test", "passes" if fused[0] == "b" else f"unexpected order {fused}", "ok" if fused[0] == "b" else "down")
        if fused[0] != "b":
            rr.status, rr.summary = "down", "RRF self-test failed"
            return
        judge(rr, events["rrf"], now)
        if rr.status == "idle":
            rr.status, rr.summary = "inactive", f"No hybrid question in the last {WINDOW_HOURS} h"
    _guard(rr, check_rrf)

    gr = N["graph"]

    def check_graph() -> None:
        g = nx.DiGraph([("a", "b"), ("b", "c")])
        ok = nx.shortest_path(g, "a", "c") == ["a", "b", "c"]
        entities = session.scalar(select(func.count()).select_from(GraphEntity).where(GraphEntity.tenant_id == tenant_id))
        relations = session.scalar(select(func.count()).select_from(GraphRelation).where(GraphRelation.tenant_id == tenant_id))
        gr.check("NetworkX", f"{nx.__version__}, path self-test {'passes' if ok else 'fails'}", "ok" if ok else "down")
        gr.check("Entities / relations", f"{entities} / {relations}")
        if not ok:
            gr.status, gr.summary = "down", "NetworkX self-test failed"
            return
        judge(gr, events["graph"], now)
        if gr.status == "idle":
            gr.status = "inactive"
            gr.summary = ("No relations extracted yet: upload documents or run build-graph" if not relations
                          else f"{relations} relation(s) ready; no relationship question in {WINDOW_HOURS} h")
    _guard(gr, check_graph)

    lm = N["llm"]
    _guard(lm, lambda: judge(lm, events["llm"], now, llm_probe,
                             idle="Hosted provider: not probed (each call is billed); no use in the last 24 h"))
    if llm_probe is None:
        lm.check("Live probe", "not run for hosted providers (each call is billed)")

    an = N["answer"]
    judge(an, events["answer"], now, idle=f"No answers generated in the last {WINDOW_HOURS} h")
    an.check("Answers with citations", f"{cited} of {generated}" if generated else "none generated",
             ("ok" if cited == generated else "degraded") if generated else None)
    if generated and an.status == "ok" and cited < generated:
        an.summary = f"{generated - cited} of {generated} answer(s) cited no excerpt"

    # ---- edges -----------------------------------------------------------------------------------
    def edge(eid: str, source: str, target: str, label: str, enabled: bool = True, note: str | None = None):
        pipeline = "ingestion" if eid.startswith("i:") else "query"
        return {"id": eid, "source": source, "target": target, "label": label, "pipeline": pipeline,
                "enabled": enabled, "traffic": traffic.get(eid, 0), "note": note}

    hybrid_on = strategy in ("adaptive", "hybrid")
    edges = [
        edge("i:frontend-api", "frontend", "api", "upload"),
        edge("i:api-auth", "api", "auth", "session + permission"),
        edge("i:api-worker", "api", "worker", "job via SQL queue", enabled=not inline,
             note="INGESTION_MODE=inline: the API runs the pipeline itself" if inline else None),
        edge("i:worker-extraction", "worker", "extraction", "claimed job", enabled=not inline),
        edge("i:api-extraction", "api", "extraction", "inline pipeline", enabled=inline,
             note=None if inline else "INGESTION_MODE=worker: the worker runs the pipeline"),
        edge("i:extraction-database", "extraction", "database", "chunks, structure"),
        edge("i:extraction-graph", "extraction", "graph", "sentences"),
        edge("i:graph-database", "graph", "database", "entities, relations, evidence"),
        edge("i:extraction-embedding", "extraction", "embedding", "chunk texts"),
        edge("i:embedding-chroma", "embedding", "chroma", "vectors"),
        edge("q:frontend-api", "frontend", "api", "question"),
        edge("q:api-auth", "api", "auth", "session + readable documents"),
        edge("q:auth-orchestration", "auth", "orchestration", "authorized scope"),
        edge("q:orchestration-embedding", "orchestration", "embedding", "query text"),
        edge("q:embedding-dense", "embedding", "dense", "query vector", enabled=strategy != "keyword"),
        edge("q:dense-chroma", "dense", "chroma", "nearest neighbours", enabled=strategy != "keyword"),
        edge("q:orchestration-bm25", "orchestration", "bm25", "query terms", enabled=strategy != "semantic"),
        edge("q:database-bm25", "database", "bm25", "served passages", enabled=strategy != "semantic"),
        edge("q:dense-rrf", "dense", "rrf", "ranked ids", enabled=hybrid_on),
        edge("q:bm25-rrf", "bm25", "rrf", "ranked ids", enabled=hybrid_on),
        edge("q:rrf-answer", "rrf", "answer", "fused passages", enabled=hybrid_on),
        edge("q:dense-answer", "dense", "answer", "passages", enabled=strategy != "keyword"),
        edge("q:bm25-answer", "bm25", "answer", "passages", enabled=strategy != "semantic"),
        edge("q:orchestration-graph", "orchestration", "graph", "named entities"),
        edge("q:database-graph", "database", "graph", "authorized evidence"),
        edge("q:graph-answer", "graph", "answer", "relation facts"),
        edge("q:database-answer", "database", "answer", "authorized passages"),
        edge("q:answer-llm", "answer", "llm", "prompt with excerpts"),
    ]
    return {
        "generated_at": now, "window_hours": WINDOW_HOURS, "refresh_seconds": REFRESH_SECONDS,
        "nodes": [{"id": n.id, "label": n.label, "role": n.role, "pipelines": n.pipelines, "optional": n.optional,
                   "status": n.status, "summary": n.summary, "checks": n.checks, "errors": n.errors} for n in N.values()],
        "edges": edges,
    }
