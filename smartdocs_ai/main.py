"""FastAPI application.

Run with:  uvicorn smartdocs_ai.main:app --reload

Every endpoint except ``POST /auth/login`` (and ``/auth/logout``) requires a session. The tenant
of a request is the session's active membership; document content passes through
:class:`smartdocs_ai.access.DocumentAccess`, capabilities through :class:`smartdocs_ai.access.Permission`.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from . import evaluation, queries
from .access import DocumentAccess, Permission, Principal, explain_access
from .activity import KINDS, member_summaries, member_timeline
from .auth import SIGNUP_RECEIVED, AuthService, MembershipAdmin, bootstrap_admin, request_access
from .chunking import TOKENIZER_ID
from .classification import ClassificationService, document_summaries, index_metadata_stale
from .clustering import summarize_clusters
from .config import Settings, get_settings
from .db import ensure_tenant, migrate
from .db.base import new_id, utcnow
from .db.models import (
    Chunk,
    AuditEvent,
    ClassificationSource,
    ClassificationStatus,
    Conversation,
    Document,
    DocumentDomain,
    DocumentStatus,
    DocumentVersion,
    ItemOutcome,
    JobStatus,
    KnowledgeDomain,
    Membership,
    ParentChunk,
    QueryLog,
    Tenant,
    User,
)
from .deps import (  # noqa: F401  (get_session_factory / get_db are re-exported for tests and tooling)
    AccessAdminDep,
    AccessDep,
    AdminDep,
    AnalyticsDep,
    ClassifierDep,
    DbDep,
    IngestionViewerDep,
    ManageDocumentsDep,
    PrincipalDep,
    ResolvedSessionDep,
    SettingsDep,
    TaxonomyAdminDep,
    check_csrf,
    get_db,
    get_session_factory,
)
from .embedding import EmbeddingService, get_embedding_service
from .health import ProbeResult, failure_origin, probe_llm, service_topology
from .errors import INTERNAL_ERROR_MESSAGE, AppError, ForbiddenError, NotFoundError
from .ingestion import IncomingFile, IngestionService, purge_temporary_documents
from .knowledge_areas import domain_document_ids, knowledge_areas
from .providers import build_chat_model
from .conversation import HISTORY_TURNS, Turn
from .orchestration import answer_query
from .rag_pipeline import chunking_strategy
from .schemas import (
    AccessRequest,
    AccessRequestReceived,
    ActivityMemberList,
    ActivityTimeline,
    AskResponse,
    MemberApproval,
    ConversationDetail,
    ConversationList,
    ConversationOut,
    ConversationUpdate,
    ServiceTopology,
    ChunkingConfig,
    ChunkList,
    ChunkOut,
    ClassificationHistory,
    ClassificationOut,
    ClassificationUpdate,
    ClassificationUpdateResult,
    ClusterSummary,
    DeleteResponse,
    DocumentAccessOut,
    DocumentDetail,
    DocumentList,
    DocumentPermissionsUpdate,
    DocumentSummary,
    DocumentTypeCreate,
    DocumentTypeList,
    DocumentTypeOut,
    DocumentTypeUpdate,
    DomainCreate,
    DomainList,
    DomainOut,
    DomainReorder,
    DomainTemplateList,
    DomainUpdate,
    ErrorResponse,
    IndexStats,
    IndexSyncOut,
    JobDetail,
    JobList,
    JobMetrics,
    JobSummary,
    LoginRequest,
    MemberCreate,
    MemberList,
    MemberOut,
    MemberUpdate,
    MetadataFieldCreate,
    MetadataFieldList,
    MetadataFieldOut,
    MetadataFieldUpdate,
    ParentChunkList,
    ParentChunkOut,
    PasswordChange,
    PasswordReset,
    PipelineMetrics,
    QueryLogDetail,
    QueryLogList,
    SessionInfo,
    StoreInfo,
    SwitchTenantRequest,
    SystemInfo,
    SystemLimits,
    TemplateApply,
    TemplateApplyResult,
    EvalDatasetList,
    EvaluationRunDetail,
    EvaluationRunList,
    EvaluationRunRequest,
    UploadItem,
    UploadResponse,
    ValidationErrorResponse,
    VersionOut,
    Viewer,
)
from .taxonomy import MAX_DOMAIN_DEPTH, TaxonomyService
from .uploads import SUPPORTED_EXTS, sanitize_filename, validate_content
from .vector_store import VectorIndex, get_vector_index

logger = logging.getLogger(__name__)

# Item error codes caused by the uploaded file or the caller (-> 400) rather than by the server (-> 502).
CLIENT_ERROR_CODES = {"parse_failed", "no_text", "invalid_upload", "not_permitted"}

APP_VERSION = "0.3.0"
STARTED_AT = utcnow()  # process start, for the topology's uptime
DEFAULT_TOP_K = 3
MAX_ASK_DOCUMENTS = 20
MAX_DOCUMENTS_PAGE = 200
MAX_JOBS_PAGE = 500
MAX_CHUNKS_PAGE = 200
MAX_QUERIES_PAGE = 100
ACCESS_POLICY = (
    "Tenant admins read and manage everything. Everyone else reads the documents they uploaded; members "
    "with access to all documents read every other document unless an admin denied it; otherwise a "
    "document must be explicitly shared with them (allow). Classification never grants or removes access."
)

_ERROR_DESCRIPTIONS = {
    400: "Invalid request or rejected upload",
    401: "Not signed in, or the session expired or was revoked",
    403: "The signed-in role is not allowed to do this (or the CSRF header is missing)",
    404: "Resource not found (or not visible to the signed-in user)",
    409: "Conflicts with the resource's current state",
    413: "Uploaded file exceeds the size limit",
    422: "Request validation failed",
    429: "Too many failed sign-in attempts",
    500: "Internal server error (details are logged server-side, never returned)",
    502: "Embedding provider, LLM provider or vector index failure",
}


def error_responses(*statuses: int) -> dict[int | str, dict]:
    """OpenAPI documentation for the error responses a route can actually return."""
    return {
        s: {"model": ValidationErrorResponse if s == 422 else ErrorResponse, "description": _ERROR_DESCRIPTIONS[s]}
        for s in statuses
    }


def protected(*statuses: int) -> dict[int | str, dict]:
    return error_responses(401, 403, *statuses)


# --------------------------------------------------------------------------- dependencies


@lru_cache(maxsize=1)
def get_llm() -> BaseChatModel:
    return build_chat_model(get_settings())


IndexDep = Annotated[VectorIndex, Depends(get_vector_index)]
EmbedderDep = Annotated[EmbeddingService, Depends(get_embedding_service)]
LLMDep = Annotated[BaseChatModel, Depends(get_llm)]


def _resolve(app: FastAPI, dep):
    """Look up a dependency honouring app.dependency_overrides (used outside requests)."""
    return app.dependency_overrides.get(dep, dep)


def startup(app: FastAPI) -> None:
    settings: Settings = _resolve(app, get_settings)()
    if settings.auto_migrate:
        migrate.upgrade(settings.database_url)
    override = app.dependency_overrides.get(get_session_factory)
    factory = override() if override else get_session_factory(settings)
    with factory() as session:
        current = migrate.current_revision(session.get_bind())
        head = migrate.head_revision(settings.database_url)
        if current != head:
            raise RuntimeError(
                f"Database is at revision {current!r} but code expects {head!r}. "
                f"Run `alembic upgrade head` (or set AUTO_MIGRATE=true)."
            )
        ensure_tenant(session, settings.tenant_id, settings.taxonomy_seed_templates,
                      settings.taxonomy_seed_document_types)
        bootstrap_admin(session, settings)
        if not session.scalar(select(func.count()).select_from(User)):
            logger.warning("No user accounts exist. Create a tenant admin with "
                           "`python -m smartdocs_ai.cli create-user --role tenant_admin ...` to sign in.")
        # Inline mode: this process was the only one processing, so anything left running or queued
        # was abandoned by its crash. Worker mode: workers own the queue; a job whose worker died is
        # reclaimed when its lease expires, so the API must not touch live work at startup.
        if settings.ingestion_mode == "worker" and not settings.chroma_host:
            logger.error("INGESTION_MODE=worker but CHROMA_HOST is not set: no worker can share this embedded "
                         "Chroma index, so uploads will stay queued. Start `chroma run --path storage/chroma "
                         "--port 8001` and set CHROMA_HOST=localhost, or set INGESTION_MODE=inline.")
        recovered = IngestionService(session, settings, index=None, embedder=None).recover_interrupted_jobs(
            include_live=True) if settings.ingestion_mode == "inline" else []
        if recovered:
            logger.warning("Marked %d interrupted ingestion job(s) as interrupted: %s", len(recovered), recovered)


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup(app)
    yield


# --------------------------------------------------------------------------- app

app = FastAPI(
    title="SmartDocs AI - Enterprise Assistant",
    lifespan=lifespan,
    responses=error_responses(500),
)


class UnhandledErrorMiddleware:
    """Turn any exception no handler claimed into a client-safe 500 ``{detail, code}``.

    Registered *inside* CORSMiddleware so error responses still carry CORS headers.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_wrapper(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            logger.exception("Unhandled error on %s %s", scope.get("method"), scope.get("path"))
            if started:
                raise
            response = JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR_MESSAGE, "code": "internal_error"})
            await response(scope, receive, send)


# Order matters: middleware added later wraps middleware added earlier, so CORS is outermost.
# The web app is served same-origin (Vite proxy / reverse proxy); other origins get no CORS grant
# unless listed in CORS_ORIGINS, which is also what makes the CSRF header check effective.
app.add_middleware(UnhandledErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(get_settings().cors_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Accept", "X-SmartDocs-Client"],
)


@app.exception_handler(AppError)
async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.to_body())


_HTTP_ERROR_CODES = {404: "not_found", 405: "method_not_allowed"}


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "HTTP error"
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": detail, "code": _HTTP_ERROR_CODES.get(exc.status_code, "http_error")},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"loc": [p for p in e.get("loc", ()) if isinstance(p, (str, int))], "msg": str(e.get("msg", "")),
         "type": str(e.get("type", ""))}
        for e in exc.errors()
    ]
    summary = "; ".join(".".join(str(p) for p in e["loc"]) + ": " + e["msg"] for e in errors[:5])
    detail = "Invalid request: " + summary if summary else "Invalid request"
    return JSONResponse(status_code=422, content={"detail": detail, "code": "validation_error", "errors": errors})


def _job_detail(job) -> JobDetail:
    return JobDetail(
        **JobSummary.model_validate(job).model_dump(),
        metrics=JobMetrics.model_validate(job),
        items=job.items,
        stages=job.stages,
    )


def _ingestion_embedder(settings: Settings) -> EmbeddingService | None:
    """The embedding model, only when this process does the embedding (inline mode). In worker mode
    the API only stores files and queues jobs, so it never loads the model for ingestion."""
    if settings.ingestion_mode != "inline":
        return None
    return _resolve(app, get_embedding_service)()


def _ingestion(db: Session, settings: Settings, index, embedder, principal: Principal, access: DocumentAccess,
               temporary: bool = False):
    return IngestionService(
        db, settings, index, embedder, actor=principal.actor, tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        can_access=None if access.unrestricted else (lambda doc: access.can_read(doc.id)),
        private_namespace=not principal.is_admin,
        temporary_session_id=principal.session_id if temporary else None,
    )


def _sweep_temporary(db: Session, settings: Settings, index, session_id: str | None = None) -> None:
    """Purge temporary documents of ``session_id`` and of every other ended session. Never fails
    the request it runs in: whatever is left is retried by the next sweep."""
    try:
        if session_id:
            purge_temporary_documents(db, settings, index, session_id=session_id)
        purge_temporary_documents(db, settings, index)
    except Exception:
        db.rollback()
        logger.warning("Temporary document cleanup failed; it is retried at the next sign-in or sign-out", exc_info=True)


# =========================================================================== authentication


def _set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name, token, max_age=settings.session_ttl_hours * 3600, httponly=True,
        samesite="lax", secure=settings.session_cookie_secure, path="/",
    )


def _session_info(db: Session, settings: Settings, resolved) -> SessionInfo:
    service = AuthService(db, settings)
    principal = service.principal(resolved)
    rows = db.execute(
        select(Membership, Tenant).join(Tenant, Tenant.id == Membership.tenant_id)
        .where(Membership.user_id == resolved.user.id, Membership.status == "active").order_by(Tenant.name)
    ).all()
    return SessionInfo(
        user={"id": resolved.user.id, "email": resolved.user.email, "display_name": resolved.user.display_name},
        tenant_id=principal.tenant_id, tenant_name=principal.tenant_name, role=principal.role,
        all_domains=principal.tenant_wide, permissions=sorted(p.value for p in principal.permissions),
        memberships=[{"tenant_id": t.id, "tenant_name": t.name, "role": m.role} for m, t in rows],
        expires_at=resolved.session.expires_at,
    )


@app.post("/auth/login", response_model=SessionInfo, responses=error_responses(401, 403, 422, 429))
def login(body: LoginRequest, request: Request, response: Response, settings: SettingsDep, db: DbDep, index: IndexDep):
    """Sign in with e-mail and password. Sets an HttpOnly session cookie. Also purges temporary
    documents of sessions that have ended without a sign-out (expired or revoked)."""
    check_csrf(request)
    service = AuthService(db, settings)
    token, session = service.login(body.email, body.password, body.tenant_id, request.headers.get("user-agent"))
    _set_session_cookie(response, settings, token)
    info = _session_info(db, settings, service.resolve(token))
    _sweep_temporary(db, settings, index)
    return info


@app.post("/auth/register", response_model=AccessRequestReceived, status_code=202, responses=error_responses(403, 422, 429))
def register(body: AccessRequest, request: Request, settings: SettingsDep, db: DbDep):
    """Request an account. It stays pending, and cannot sign in, until a workspace admin approves it
    (Members). The reply never says whether the e-mail already has an account."""
    check_csrf(request)
    request_access(db, settings, email=body.email, password=body.password, display_name=body.display_name,
                   client=request.client.host if request.client else "unknown")
    return {"message": SIGNUP_RECEIVED}


@app.post("/auth/logout", status_code=204, responses=error_responses(403))
def logout(request: Request, response: Response, settings: SettingsDep, db: DbDep, index: IndexDep):
    """End the current session (idempotent) and purge its temporary documents: their stored files,
    extracted text, chunks, graph evidence and vectors. Other sessions and users are not affected."""
    check_csrf(request)
    token = request.cookies.get(settings.session_cookie_name)
    ended = AuthService(db, settings).logout(token)
    if ended:
        _sweep_temporary(db, settings, index, ended)
    response.delete_cookie(settings.session_cookie_name, path="/")
    response.status_code = 204
    return response


@app.get("/auth/session", response_model=SessionInfo, responses=error_responses(401))
def current_session(resolved: ResolvedSessionDep, settings: SettingsDep, db: DbDep):
    return _session_info(db, settings, resolved)


@app.post("/auth/switch-tenant", response_model=SessionInfo, responses=error_responses(401, 403, 404, 422))
def switch_tenant(body: SwitchTenantRequest, resolved: ResolvedSessionDep, settings: SettingsDep, db: DbDep):
    """Make another of the user's workspaces active. Only the user's own active memberships are accepted."""
    AuthService(db, settings).switch_tenant(resolved, body.tenant_id)
    return _session_info(db, settings, resolved)


@app.post("/auth/password", status_code=204, responses=error_responses(400, 401, 403, 422))
def change_password(body: PasswordChange, resolved: ResolvedSessionDep, settings: SettingsDep, db: DbDep):
    """Change the signed-in user's password; every other session of the user is ended."""
    AuthService(db, settings).change_password(resolved, body.current_password, body.new_password)
    return Response(status_code=204)


# =========================================================================== system


@app.get("/health")
def health() -> dict[str, str]:
    """Unauthenticated liveness probe. Reveals nothing about the workspace."""
    return {"status": "ok"}


def get_llm_probe(settings: SettingsDep) -> ProbeResult | None:
    """The LLM server probe (a dependency so tests can replace it)."""
    return probe_llm(settings)


@app.get("/system/topology", response_model=ServiceTopology, responses=protected())
def system_topology(
    request: Request, settings: SettingsDep, db: DbDep, index: IndexDep, embedder: EmbedderDep,
    principal: AnalyticsDep, llm_probe: Annotated[ProbeResult | None, Depends(get_llm_probe)],
):
    """Live health of every component (probes plus the last 24 h of recorded activity) and the
    ingestion and query data flows between them. Read-only."""
    return service_topology(
        session=db, settings=settings, tenant_id=principal.tenant_id, index=index, embedder=embedder,
        llm_probe=llm_probe, client=request.headers.get("x-smartdocs-client"), started_at=STARTED_AT,
        app_version=APP_VERSION,
    )


@app.get("/system/info", response_model=SystemInfo, responses=protected())
def system_info(settings: SettingsDep, principal: PrincipalDep):
    """Configuration the UI needs (limits, models, index version). No paths, URLs or secrets."""
    llm_model = settings.ollama_model if settings.llm_provider == "ollama" else settings.openai_chat_model
    return SystemInfo(
        app_version=APP_VERSION,
        tenant_id=principal.tenant_id,
        index_version=settings.index_version,
        collection=settings.chroma_collection,
        embedding_provider=settings.embeddings_provider,
        embedding_model=settings.embedding_model_name,
        llm_provider=settings.llm_provider,
        llm_model=llm_model,
        chunking_strategy=chunking_strategy(settings),
        ingestion_mode=settings.ingestion_mode,
        limits=SystemLimits(
            max_upload_bytes=settings.max_upload_bytes,
            max_files_per_request=settings.max_files_per_request,
            supported_extensions=sorted(SUPPORTED_EXTS),
            max_top_k=settings.max_top_k,
            default_top_k=min(DEFAULT_TOP_K, settings.max_top_k),
            documents_page_max=MAX_DOCUMENTS_PAGE,
            jobs_page_max=MAX_JOBS_PAGE,
        ),
        chunking=ChunkingConfig(
            mode=settings.chunking_mode,
            parent_tokens=settings.parent_chunk_tokens,
            parent_overlap_tokens=settings.parent_chunk_overlap_tokens,
            child_tokens=settings.child_chunk_tokens,
            child_overlap_tokens=settings.child_chunk_overlap_tokens,
            flat_chunk_size=settings.chunk_size,
            flat_chunk_overlap=settings.chunk_overlap,
            token_estimator=TOKENIZER_ID,
        ),
        viewer=Viewer(
            actor=principal.actor, display_name=principal.display_name, role=principal.role,
            tenant_name=principal.tenant_name, all_domains=principal.tenant_wide,
            permissions=sorted(p.value for p in principal.permissions),
        ),
    )


@app.get("/store_info", response_model=StoreInfo, responses=protected())
def store_info(principal: AnalyticsDep, index: IndexDep):
    return {"vectors": queries.tenant_vector_count(index, principal.tenant_id)}


@app.get("/cluster_summary", response_model=ClusterSummary, responses=protected(422))
def cluster_summary(
    principal: AnalyticsDep, access: AccessDep, db: DbDep, index: IndexDep,
    k: Annotated[int, Query(ge=1, le=50)] = 5,
    labels: Annotated[int, Query(ge=1, le=50)] = 5,
):
    condition = None if access.unrestricted else access.condition()
    allowed = queries.served_chunk_ids(db, principal.tenant_id, index.collection_name, condition)
    return {"clusters": summarize_clusters(index, principal.tenant_id, allowed, num_clusters=k, max_labels=labels)}


# =========================================================================== ingestion: upload


@app.post("/add_docs", response_model=UploadResponse, responses=protected(400, 409, 413, 422, 502))
async def upload_docs(
    settings: SettingsDep, db: DbDep, index: IndexDep, principal: ManageDocumentsDep,
    access: AccessDep, files: list[UploadFile] = File(...),
    primary_domain_id: Annotated[str | None, Form(
        description="Top-level knowledge domain of the new documents; omit to upload them unclassified")] = None,
    subdomain_id: Annotated[str | None, Form(
        description="Optional subdomain of primary_domain_id (it implies its parent)")] = None,
    temporary: Annotated[bool, Form(
        description="Temporary upload: the new documents, their extracted text, chunks and vectors are "
                    "purged when this sign-in session ends (sign-out, expiry or revocation)")] = False,
):
    """Upload and index files. The optional scope classifies *newly created* documents (source
    ``upload``); new versions of existing documents keep their classification. The scope is
    validated before anything is stored. Classification never affects who can read a document."""
    if not files:
        raise AppError("No files uploaded")
    if len(files) > settings.max_files_per_request:
        raise AppError(f"Too many files: at most {settings.max_files_per_request} per request", code="too_many_files")
    if temporary and not principal.session_id:
        raise AppError("Temporary uploads need a sign-in session", code="temporary_needs_session")
    scope = ClassificationService(db, principal.tenant_id, actor=principal.actor).resolve_upload_scope(
        primary_domain_id, subdomain_id)

    incoming: list[IncomingFile] = []
    for f in files:
        safe_name = sanitize_filename(f.filename)
        content = await f.read(settings.max_upload_bytes + 1)
        validate_content(safe_name, content, settings.max_upload_bytes)
        incoming.append(IncomingFile(original_name=f.filename or safe_name, safe_name=safe_name, content=content))

    service = _ingestion(db, settings, index, _ingestion_embedder(settings), principal, access, temporary=temporary)
    job = await run_in_threadpool(service.upload, incoming, scope_domain_id=scope)

    scoped = set(db.scalars(select(DocumentDomain.document_id).where(
        DocumentDomain.document_id.in_([i.document_id for i in job.items if i.document_id]),
        DocumentDomain.domain_id == scope, DocumentDomain.source == ClassificationSource.UPLOAD,
    ))) if scope else set()

    def scope_outcome(item) -> str | None:
        if scope is None:
            return None
        if item.outcome == ItemOutcome.CREATED and item.document_id in scoped:
            return "applied"
        return "kept_existing" if item.outcome == ItemOutcome.NEW_VERSION else "not_applied"

    items = [
        UploadItem(
            filename=i.filename, outcome=i.outcome, status=i.status, document_id=i.document_id,
            document_version_id=i.document_version_id, error=i.error, error_code=i.error_code,
            version_number=(db.get(DocumentVersion, i.document_version_id).version_number
                            if i.document_version_id else None),
            classification=scope_outcome(i),
        )
        for i in job.items
    ]
    body = UploadResponse(
        uploaded=[i.filename for i in items if i.status in ("succeeded", "duplicate")],
        failed=[i.filename for i in items if i.status == "failed"],
        job_id=job.id, job_status=job.status, documents=items, scope_domain_id=scope,
    )
    if job.status == JobStatus.FAILED:
        first = next(i for i in items if i.status == "failed")
        client_fault = all(i.error_code in CLIENT_ERROR_CODES for i in items if i.status == "failed")
        raise AppError(
            first.error or "Ingestion failed",
            status_code=400 if client_fault else 502,
            code=first.error_code or "ingestion_failed",
            job_id=job.id, documents=[i.model_dump() for i in items],
        )
    return body


# =========================================================================== ask


@app.get("/ask", response_model=AskResponse, responses=protected(400, 404, 422, 502))
def ask(
    settings: SettingsDep, db: DbDep, index: IndexDep, embedder: EmbedderDep, llm: LLMDep,
    principal: PrincipalDep, access: AccessDep,
    query: str, k: Annotated[int, Query(ge=1)] = DEFAULT_TOP_K,
    document_id: Annotated[
        list[str] | None,
        Query(max_length=MAX_ASK_DOCUMENTS, description="Only search these documents (repeat the parameter for several)"),
    ] = None,
    domain_id: Annotated[str | None, Query(description="Only search documents in this knowledge domain (and its subdomains)")] = None,
    conversation_id: Annotated[str | None, Query(description="Continue this chat conversation (follow-ups use its earlier turns)")] = None,
    new_conversation: Annotated[bool, Query(description="Start a new chat conversation with this question")] = False,
):
    """Answer from the documents the signed-in user may read. Authorization is applied to the vector
    search, to SQL hydration and to section expansion; nothing else is ever retrieved or cited.
    ``domain_id`` narrows *retrieval* to a knowledge domain; it never widens what may be read.
    In a conversation, a follow-up ("tell me more", "summarize both documents", "who owns it?") is
    understood from the earlier turns; the documents it may read are the same as for any question."""
    principal.require(Permission.USE_ASSISTANT)
    if not query or not query.strip():
        raise AppError("Query is required", code="query_required")
    if k > settings.max_top_k:
        raise AppError(f"k must be at most {settings.max_top_k}", code="k_too_large")
    started = time.perf_counter()

    scope: set[str] | None = None
    document_ids = list(dict.fromkeys(document_id or []))
    if document_ids:
        live = queries.live_document_ids(db, principal.tenant_id, document_ids) & access.accessible_ids(document_ids)
        missing = [d for d in document_ids if d not in live]
        if missing:
            raise NotFoundError("Document not found", document_id=missing[0])
        scope = set(document_ids)
    if domain_id:
        in_domain = domain_document_ids(db, principal.tenant_id, domain_id)
        scope = in_domain if scope is None else scope & in_domain
    if not access.unrestricted:
        readable = access.all_accessible_ids() or set()
        scope = readable if scope is None else scope & readable

    conversation: Conversation | None = None
    history: list[Turn] = []
    if conversation_id:
        conversation = _own_conversation(db, principal, conversation_id)
        history = _conversation_history(db, conversation.id)
    elif new_conversation:
        conversation = Conversation(tenant_id=principal.tenant_id, user_id=principal.user_id,
                                    title=_conversation_title(query))

    trace: dict[str, Any] = {}
    log = QueryLog(
        tenant_id=principal.tenant_id, user_id=principal.user_id, actor=principal.actor, query=query.strip()[:4000],
        k=k, scope={"document_ids": document_ids, "domain_id": domain_id}, status="ok",
    )

    def attach() -> None:
        """Add the turn (and a new conversation) to the session; the caller commits."""
        if conversation is not None:
            if conversation.id is None:
                db.add(conversation)
                db.flush()
            conversation.updated_at = utcnow()
            log.conversation_id = conversation.id
        db.add(log)

    try:
        orchestrated = answer_query(
            session=db, settings=settings, index=index, embedder=embedder, llm=llm, query=query.strip(), k=k,
            tenant_id=principal.tenant_id, scope=sorted(scope) if scope is not None else None,
            requested_document_ids=document_ids,
            access_condition=None if access.unrestricted else access.condition(), trace=trace, history=history,
        )
        result = orchestrated.result
    except AppError as exc:
        db.rollback()
        if conversation is not None and conversation.id is not None:
            conversation = db.get(Conversation, conversation.id)
        log.status, log.error_code = "error", exc.code
        if exc.status_code >= 500:  # a provider/server failure: record where (for the service topology)
            trace["error"] = failure_origin(exc)
        log.latency_ms, log.trace = int((time.perf_counter() - started) * 1000), trace
        attach()
        db.commit()
        raise
    except Exception as exc:
        # Unexpected failure: record where it happened (for the service topology), then re-raise.
        db.rollback()
        trace["error"] = failure_origin(exc)
        log.status, log.error_code = "error", "internal_error"
        log.latency_ms, log.trace = int((time.perf_counter() - started) * 1000), trace
        try:
            db.add(log)
            db.commit()
        except Exception:  # the database itself may be what failed
            db.rollback()
        raise

    sources = result.source_documents
    areas = knowledge_areas(
        db, principal.tenant_id, query, [sd["metadata"].get("domain_ids", []) for sd in sources], domain_id,
    )
    trace["total_ms"] = int((time.perf_counter() - started) * 1000)
    if orchestrated.clarification:
        trace["clarification"] = orchestrated.clarification
    if (trace.get("security") or {}).get("blocked"):
        # Visible to workspace admins in Activity; the question itself is in the query log.
        log.id = log.id or new_id()
        db.add(AuditEvent(tenant_id=principal.tenant_id, actor=principal.actor, action="security.prompt_attack_blocked",
                          entity_type="query", entity_id=log.id, details={
                              "category": trace["security"]["blocked"], "matched": trace["security"]["matched"]}))
    log.answer, log.citations, log.knowledge_areas, log.trace = result.answer, result.citations, areas, trace
    log.latency_ms = trace["total_ms"]
    log.sources = [
        {"rank": sd["rank"], "document_id": sd["metadata"].get("document_id"), "source": sd["metadata"].get("source"),
         "chunk_id": sd["metadata"].get("chunk_id"), "page": sd["metadata"].get("page"),
         "section_title": sd["metadata"].get("section_title"), "distance": sd["distance"],
         "context": sd["metadata"].get("context")}
        for sd in sources
    ]
    attach()
    db.commit()
    return {"query": query, "answer": result.answer, "citations": result.citations, "sources": result.sources,
            "source_documents": sources, "document_ids": document_ids, "domain_id": domain_id,
            "query_id": log.id, "knowledge_areas": areas, "trace": trace, "intent": orchestrated.intent,
            "clarification": orchestrated.clarification, "evidence": orchestrated.evidence,
            "graph": orchestrated.graph, "conversation_id": conversation.id if conversation else None,
            "follow_up": orchestrated.follow_up}


# =========================================================================== conversations


def _conversation_title(query: str) -> str:
    text = " ".join(query.split())
    return text if len(text) <= 80 else text[:79].rstrip() + "\u2026"


def _own_conversation(db: Session, principal: Principal, conversation_id: str) -> Conversation:
    """The caller's own conversation in the active workspace (anything else looks missing)."""
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.tenant_id != principal.tenant_id or conv.user_id != principal.user_id:
        raise NotFoundError("Conversation not found")
    return conv


def _cited_document_ids(log: QueryLog) -> list[str]:
    """The documents an answer relied on, most-cited first (all given documents if it cited none)."""
    sources = log.sources or []
    counts: dict[int, int] = {}
    for m in re.finditer(r"\[(\d+)\]", log.answer or ""):
        counts[int(m.group(1))] = counts.get(int(m.group(1)), 0) + 1
    by_doc: dict[str, int] = {}
    for s in sources:
        if s.get("document_id") and (counts.get(s.get("rank"), 0) or not counts):
            by_doc[s["document_id"]] = by_doc.get(s["document_id"], 0) + counts.get(s.get("rank"), 0)
    return sorted(by_doc, key=lambda d: -by_doc[d])  # stable: ties keep rank order


def _conversation_history(db: Session, conversation_id: str) -> list[Turn]:
    """The last *answered* turns, oldest first, as context for a follow-up. Turns that failed, were
    refused for lack of evidence or asked for clarification are skipped: a mistyped question must
    not change how the next one is understood."""
    logs = list(db.scalars(select(QueryLog).where(QueryLog.conversation_id == conversation_id, QueryLog.status == "ok")
                           .order_by(QueryLog.created_at.desc(), QueryLog.id.desc()).limit(4 * HISTORY_TURNS)))
    answered = [log for log in logs
                if not (log.trace or {}).get("clarification")
                and ((log.trace or {}).get("evidence") or {}).get("sufficient", True) is not False
                and log.sources][:HISTORY_TURNS]
    # The newest turn asked a clarifying question: the reply to it completes that question.
    pending = logs[0] if logs and (logs[0].trace or {}).get("clarification") else None
    turns = []
    for log in reversed(answered):
        resolved = ((log.trace or {}).get("follow_up") or {}).get("resolved_query") or log.query
        turns.append(Turn(query=log.query, resolved_query=resolved, answer=log.answer or "",
                          document_ids=_cited_document_ids(log)))
    if pending is not None:
        resolved = ((pending.trace or {}).get("follow_up") or {}).get("resolved_query") or pending.query
        turns.append(Turn(query=resolved, resolved_query=resolved, answer=pending.answer or "", clarification=True))
    return turns


def _conversation_out(db: Session, conv: Conversation) -> dict[str, Any]:
    count = db.scalar(select(func.count()).select_from(QueryLog).where(QueryLog.conversation_id == conv.id))
    return {"id": conv.id, "title": conv.title, "created_at": conv.created_at, "updated_at": conv.updated_at,
            "turn_count": int(count or 0)}


def _turn(db: Session, access: DocumentAccess, log: QueryLog) -> dict[str, Any]:
    """A stored turn for display. Passage text is re-read from the live chunks, only where the reader
    may still read the document, so a deleted (or temporary, purged) document's text never comes back."""
    trace = log.trace or {}
    chunk_ids = [s.get("chunk_id") for s in log.sources or [] if s.get("chunk_id")]
    rows = {c.id: (c, d) for c, d in db.execute(
        select(Chunk, Document).join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_(chunk_ids), Document.tenant_id == log.tenant_id,
               Document.status == DocumentStatus.INDEXED))} if chunk_ids else {}
    parent_ids = [c.parent_chunk_id for c, _ in rows.values() if c.parent_chunk_id]
    parents = {p.id: p.text for p in db.scalars(select(ParentChunk).where(ParentChunk.id.in_(parent_ids)))} if parent_ids else {}
    source_documents = []
    for s in log.sources or []:
        found = rows.get(s.get("chunk_id"))
        readable = found is not None and access.can_read(found[1].id)
        if readable:
            chunk, doc = found
            content = parents.get(chunk.parent_chunk_id, chunk.text) if s.get("context") == "parent" else chunk.text
        else:
            content = ""
        meta = {k: v for k, v in {
            "source": s.get("source"), "document_id": s.get("document_id"), "chunk_id": s.get("chunk_id"),
            "page": s.get("page"), "section_title": s.get("section_title"), "context": s.get("context"),
            "matched_chunk_ids": [s.get("chunk_id")] if s.get("chunk_id") else None,
            "file_type": found[1].file_type if readable else None,
            "unavailable": None if readable else True,
        }.items() if v is not None}
        source_documents.append({"rank": s.get("rank"), "content": content, "distance": s.get("distance") or 0.0,
                                 "metadata": meta})
    intent = trace.get("intent") or {}
    return {
        "query": log.query, "answer": log.answer or "", "citations": log.citations or [],
        "sources": [s.get("source") for s in log.sources or []], "source_documents": source_documents,
        "document_ids": (log.scope or {}).get("document_ids") or [], "domain_id": (log.scope or {}).get("domain_id"),
        "query_id": log.id, "knowledge_areas": log.knowledge_areas, "trace": trace,
        "intent": {"type": intent["type"], "reason": intent.get("reason", "")} if intent.get("type") else None,
        "clarification": trace.get("clarification"), "evidence": trace.get("evidence"),
        "graph": trace.get("graph"), "conversation_id": log.conversation_id,
        "follow_up": trace.get("follow_up"), "asked_at": log.created_at, "k": log.k,
        "status": log.status, "error_code": log.error_code,
    }


@app.get("/conversations", response_model=ConversationList, responses=protected(422))
def list_conversations(
    db: DbDep, principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
):
    """The caller's own chat conversations in this workspace, most recently active first."""
    principal.require(Permission.USE_ASSISTANT)
    mine = (Conversation.tenant_id == principal.tenant_id, Conversation.user_id == principal.user_id)
    total = db.scalar(select(func.count()).select_from(Conversation).where(*mine))
    convs = db.scalars(select(Conversation).where(*mine)
                       .order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(limit).offset(offset))
    return {"conversations": [_conversation_out(db, c) for c in convs], "total": int(total or 0),
            "limit": limit, "offset": offset}


@app.get("/conversations/{conversation_id}", response_model=ConversationDetail, responses=protected(404))
def get_conversation(conversation_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep):
    principal.require(Permission.USE_ASSISTANT)
    conv = _own_conversation(db, principal, conversation_id)
    logs = db.scalars(select(QueryLog).where(QueryLog.conversation_id == conv.id)
                      .order_by(QueryLog.created_at, QueryLog.id))
    return {**_conversation_out(db, conv), "turns": [_turn(db, access, log) for log in logs]}


@app.patch("/conversations/{conversation_id}", response_model=ConversationOut, responses=protected(404, 422))
def rename_conversation(conversation_id: str, body: ConversationUpdate, db: DbDep, principal: PrincipalDep):
    principal.require(Permission.USE_ASSISTANT)
    conv = _own_conversation(db, principal, conversation_id)
    conv.title = " ".join(body.title.split())[:200]
    db.commit()
    return _conversation_out(db, conv)


@app.delete("/conversations/{conversation_id}", status_code=204, responses=protected(404))
def delete_conversation(conversation_id: str, db: DbDep, principal: PrincipalDep):
    """Delete a conversation and its turns (they also leave the query history)."""
    principal.require(Permission.USE_ASSISTANT)
    conv = _own_conversation(db, principal, conversation_id)
    db.execute(delete(QueryLog).where(QueryLog.conversation_id == conv.id))
    db.delete(conv)
    db.commit()
    return Response(status_code=204)


# =========================================================================== documents


@app.get("/documents", response_model=DocumentList, responses=protected(422))
def list_documents(
    db: DbDep, index: IndexDep, principal: PrincipalDep, access: AccessDep,
    include_deleted: bool = False,
    limit: Annotated[int, Query(ge=1, le=MAX_DOCUMENTS_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    q: Annotated[str | None, Query(max_length=200, description="Case-insensitive filename or external ID search")] = None,
    status: Annotated[DocumentStatus | None, Query(description="Only documents in this status")] = None,
    domain_id: Annotated[str | None, Query(description="Only documents assigned to this knowledge domain")] = None,
    include_subdomains: Annotated[bool, Query(description="With domain_id: also match its subdomains")] = True,
    document_type_id: Annotated[str | None, Query(description="Only documents of this type")] = None,
    classification: Annotated[ClassificationStatus | None, Query(description="Only documents in this classification state")] = None,
):
    """Documents the signed-in user may read; ``total`` counts only those."""
    domain_ids = None
    if domain_id:
        taxonomy = TaxonomyService(db, principal.tenant_id)
        taxonomy.get_domain(domain_id)
        domain_ids = taxonomy.descendant_ids(domain_id) if include_subdomains else {domain_id}
    docs, total = queries.list_documents(
        db, principal.tenant_id, include_deleted, limit=limit, offset=offset,
        q=(q or "").strip() or None, status=status, domain_ids=domain_ids,
        document_type_id=document_type_id, classification_status=classification,
        access_condition=None if access.unrestricted else access.condition(),
    )
    counts = queries.chunk_counts(db, [d.id for d in docs], index.collection_name)
    summaries = document_summaries(db, principal.tenant_id, docs)
    uploaders = _uploaders(db, docs)
    out = [
        DocumentSummary.model_validate({
            **DocumentSummary.model_validate(d).model_dump(), **counts.get(d.id, {}),
            **summaries[d.id], "uploaded_by": uploaders.get(d.owner_user_id),
        })
        for d in docs
    ]
    return DocumentList(documents=out, total=total, limit=limit, offset=offset)


def _uploaders(db: Session, docs) -> dict[str, str]:
    """Uploader e-mail per owner user ID (only for documents the caller may already read)."""
    ids = {d.owner_user_id for d in docs if d.owner_user_id}
    if not ids:
        return {}
    return dict(db.execute(select(User.id, User.email).where(User.id.in_(ids))).all())


@app.get("/documents/{document_id}", response_model=DocumentDetail, responses=protected(404))
def get_document(document_id: str, db: DbDep, index: IndexDep, principal: PrincipalDep, access: AccessDep):
    doc = access.get_document(document_id)
    counts = queries.chunk_counts(db, [doc.id], index.collection_name)[doc.id]
    parents = queries.parent_counts(db, [v.id for v in doc.versions])
    versions = [
        VersionOut.model_validate(v).model_copy(update={"parent_chunk_count": parents.get(v.id)})
        for v in doc.versions
    ]
    current = next((v for v in versions if v.id == doc.current_version_id), None)
    summary = document_summaries(db, principal.tenant_id, [doc])[doc.id]
    return DocumentDetail(
        **DocumentSummary.model_validate(doc).model_dump(
            exclude={"chunk_count", "indexed_chunk_count", "domains", "document_type", "uploaded_by"}
        ),
        **counts, **summary, current_version=current, versions=versions,
        index_metadata_stale=index_metadata_stale(doc), uploaded_by=_uploaders(db, [doc]).get(doc.owner_user_id),
    )


@app.get("/documents/{document_id}/chunks", response_model=ChunkList, responses=protected(404, 422))
def list_document_chunks(
    document_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep,
    version_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_CHUNKS_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    parent_id: Annotated[str | None, Query(description="Only the children of this parent chunk")] = None,
):
    doc, version, chunks, total = queries.list_chunks(
        db, principal.tenant_id, document_id, version_id=version_id, limit=limit, offset=offset,
        parent_id=parent_id, access=access,
    )
    return ChunkList(
        document_id=doc.id, document_version_id=version.id if version else None,
        version_number=version.version_number if version else None,
        chunks=[ChunkOut.model_validate(c) for c in chunks], total=total, limit=limit, offset=offset,
    )


@app.get("/documents/{document_id}/parents", response_model=ParentChunkList, responses=protected(404, 422))
def list_document_parents(
    document_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep,
    version_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_CHUNKS_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Parent (section) chunks of the current (or given) version, in document order."""
    doc, version, parents, total = queries.list_parents(
        db, principal.tenant_id, document_id, version_id=version_id, limit=limit, offset=offset, access=access,
    )
    return ParentChunkList(
        document_id=doc.id, document_version_id=version.id if version else None,
        version_number=version.version_number if version else None,
        chunking_strategy=version.chunking_strategy if version else None,
        parents=[ParentChunkOut.model_validate(p) for p in parents], total=total, limit=limit, offset=offset,
    )


@app.delete("/documents/{document_id}", response_model=DeleteResponse, responses=protected(404, 502))
def delete_document(document_id: str, settings: SettingsDep, db: DbDep, index: IndexDep,
                    principal: ManageDocumentsDep, access: AccessDep):
    access.get_manageable_document(document_id)
    return _ingestion(db, settings, index, None, principal, access).delete_document(document_id)


@app.post("/documents/{document_id}/reindex", response_model=JobDetail, responses=protected(404, 409))
def reindex_document(document_id: str, settings: SettingsDep, db: DbDep, index: IndexDep,
                     principal: ManageDocumentsDep, access: AccessDep):
    access.get_manageable_document(document_id)
    return _job_detail(_ingestion(db, settings, index, _ingestion_embedder(settings), principal, access).reindex_document(document_id))


# --------------------------------------------------------------------------- classification


@app.get("/documents/{document_id}/classification", response_model=ClassificationOut, responses=protected(404))
def get_classification(document_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep):
    access.get_document(document_id)
    return ClassificationService(db, principal.tenant_id, actor=principal.actor).view(document_id)


@app.patch(
    "/documents/{document_id}/classification", response_model=ClassificationUpdateResult,
    responses=protected(400, 404, 409, 422),
)
def update_classification(
    document_id: str, body: ClassificationUpdate, db: DbDep, index: IndexDep, principal: ClassifierDep,
    access: AccessDep,
):
    """Change a document's domains, document type, external ID, custom metadata or review flag.

    Classifiers may classify any document they can read. Classification never changes who can read
    the document. Vector metadata is patched in place (no re-embedding)."""
    access.get_document(document_id)
    changes = body.model_dump(exclude_unset=True, exclude={"source"})
    if "domains" in changes and changes["domains"] is not None:
        changes["domains"] = [d.model_dump() for d in body.domains or []]
    service = ClassificationService(db, principal.tenant_id, actor=principal.actor, index=index)
    result = service.update(document_id, changes, source=body.source)
    return ClassificationUpdateResult(classification=service.view(document_id), index_sync=result["index_sync"])


@app.post("/documents/{document_id}/classification/sync", response_model=IndexSyncOut,
          responses=protected(404, 409, 502))
def sync_classification(document_id: str, db: DbDep, index: IndexDep, principal: ClassifierDep, access: AccessDep):
    """Re-apply the document's taxonomy references to its vectors (after a failed sync)."""
    access.get_document(document_id)
    return ClassificationService(db, principal.tenant_id, actor=principal.actor, index=index).sync_or_raise(document_id)


@app.get("/documents/{document_id}/classification/history", response_model=ClassificationHistory,
         responses=protected(404, 422))
def classification_history(
    document_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    access.get_document(document_id)
    events = ClassificationService(db, principal.tenant_id, actor=principal.actor).history(document_id, limit=limit)
    return ClassificationHistory(events=[
        {"id": e.id, "action": e.action, "actor": e.actor, "created_at": e.created_at, "details": e.details}
        for e in events
    ])


# --------------------------------------------------------------------------- document access (admin)


def _document_access(db: Session, principal: Principal, document_id: str) -> DocumentAccessOut:
    admin = MembershipAdmin(db, principal)
    overrides = {p.membership_id: p.effect for p in admin.document_permissions(document_id)}
    entries = []
    for membership, user in admin.list():
        why = explain_access(db, document_id, membership)
        entries.append({
            "membership_id": membership.id, "email": user.email, "display_name": user.display_name,
            "role": membership.role, "status": membership.status, "override": overrides.get(membership.id),
            "can_read": why["can_read"] and membership.status == "active", "reason": why["reason"],
        })
    return DocumentAccessOut(document_id=document_id, policy=ACCESS_POLICY, members=entries)


@app.get("/documents/{document_id}/access", response_model=DocumentAccessOut, responses=protected(404))
def get_document_access(document_id: str, db: DbDep, principal: AccessAdminDep):
    """Who can read this document and why (tenant admins)."""
    return _document_access(db, principal, document_id)


@app.put("/documents/{document_id}/access", response_model=DocumentAccessOut, responses=protected(400, 404, 422))
def set_document_access(document_id: str, body: DocumentPermissionsUpdate, db: DbDep, principal: AccessAdminDep):
    """Replace the document's per-member overrides (``allow`` / ``deny``)."""
    MembershipAdmin(db, principal).set_document_permissions(document_id, [e.model_dump() for e in body.entries])
    return _document_access(db, principal, document_id)


# =========================================================================== ingestion jobs & metrics


@app.get("/ingestion/jobs", response_model=JobList, responses=protected(422))
def list_jobs(
    db: DbDep, principal: IngestionViewerDep, access: AccessDep,
    limit: Annotated[int, Query(ge=1, le=MAX_JOBS_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    status: Annotated[JobStatus | None, Query(description="Only jobs in this status")] = None,
):
    jobs, total = queries.list_jobs(db, principal.tenant_id, limit=limit, offset=offset, status=status,
                                    visibility=access.job_condition())
    return JobList(jobs=jobs, total=total, limit=limit, offset=offset)


@app.get("/ingestion/jobs/{job_id}", response_model=JobDetail, responses=protected(404))
def get_job(job_id: str, db: DbDep, principal: IngestionViewerDep, access: AccessDep):
    return _job_detail(queries.get_job(db, principal.tenant_id, job_id, visibility=access.job_condition()))


@app.post("/ingestion/jobs/{job_id}/retry", response_model=JobDetail, responses=protected(404, 409))
def retry_job(job_id: str, settings: SettingsDep, db: DbDep, index: IndexDep,
              principal: ManageDocumentsDep, access: AccessDep):
    queries.get_job(db, principal.tenant_id, job_id, visibility=access.job_condition())
    return _job_detail(_ingestion(db, settings, index, _ingestion_embedder(settings), principal, access).retry_job(job_id))


@app.get("/ingestion/metrics", response_model=PipelineMetrics, responses=protected())
def ingestion_metrics(db: DbDep, principal: IngestionViewerDep, access: AccessDep):
    """Pipeline totals over the jobs the caller may see: the whole workspace for tenant-wide access,
    otherwise the caller's own jobs and jobs whose every document they can read."""
    return queries.pipeline_metrics(db, principal.tenant_id, visibility=access.job_condition())


@app.get("/index/stats", response_model=IndexStats, responses=protected(422))
def get_index_stats(db: DbDep, index: IndexDep, principal: AnalyticsDep, verify: bool = False):
    return queries.index_stats(db, principal.tenant_id, index, verify=verify)


# =========================================================================== retrieval evaluation
#
# Separate from /ask: evaluation calls the retrieval step only (no answer generation, no query
# history). Tenant admins only (view_analytics); runs are stored and listed per workspace.


@app.get("/evaluations/datasets", response_model=EvalDatasetList, responses=protected())
def evaluation_datasets(settings: SettingsDep, principal: AnalyticsDep):
    """Evaluation datasets available on the server, with their validation status."""
    return {"datasets": evaluation.list_datasets(settings)}


@app.post("/evaluations", response_model=EvaluationRunDetail, responses=protected(404, 409, 422, 502))
def run_evaluation(
    body: EvaluationRunRequest, settings: SettingsDep, db: DbDep, index: IndexDep, embedder: EmbedderDep,
    principal: AnalyticsDep, access: AccessDep,
):
    """Run a dataset through the configured dense retrieval now and store the run. Corpus-mode
    datasets retrieve only from their own documents (indexed on first use); live-mode datasets
    retrieve from this workspace with the caller's document access."""
    ds = evaluation.get_dataset(settings, body.dataset)
    return evaluation.run_evaluation(
        db, settings, index, embedder, ds, principal=principal, access=access,
        owner_tenant_id=principal.tenant_id, actor=principal.actor, allow_unverified=body.allow_unverified,
    )


@app.get("/evaluations", response_model=EvaluationRunList, responses=protected(422))
def list_evaluations(
    db: DbDep, principal: AnalyticsDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0)] = 0,
):
    runs, total = evaluation.list_runs(db, principal.tenant_id, limit, offset)
    return {"runs": runs, "total": total, "limit": limit, "offset": offset}


@app.get("/evaluations/{run_id}", response_model=EvaluationRunDetail, responses=protected(404))
def get_evaluation(run_id: str, db: DbDep, principal: AnalyticsDep):
    """A run with its aggregate metrics and every query's expected and retrieved passages."""
    return evaluation.get_run(db, principal.tenant_id, run_id)


# =========================================================================== taxonomy


def _taxonomy(db: Session, principal: Principal) -> TaxonomyService:
    return TaxonomyService(db, principal.tenant_id, actor=principal.actor)


def _domain_list(service: TaxonomyService, access: DocumentAccess | None = None) -> list[DomainOut]:
    """The tenant's domains in tree order (depth-first by position), with usage counted over the
    caller's readable documents only."""
    condition = None if access is None or access.unrestricted else access.condition()
    domains = service.domains()
    info = service.domain_tree_info(domains)
    usage = service.domain_usage(condition)
    ids = {d.id for d in domains}
    children: dict[str | None, list] = {}
    for d in domains:
        children.setdefault(d.parent_id if d.parent_id in ids else None, []).append(d)
    ordered: list = []

    def walk(parent_id: str | None) -> None:
        for d in sorted(children.get(parent_id, []), key=lambda x: (x.position, x.name.casefold())):
            ordered.append(d)
            walk(d.id)

    walk(None)
    stored = [f for f in DomainOut.model_fields if hasattr(KnowledgeDomain, f)]
    return [
        DomainOut.model_validate({
            **{f: getattr(d, f) for f in stored},
            "effective_enabled": info[d.id]["effective_enabled"], "depth": info[d.id]["depth"],
            "path": info[d.id]["path"], "document_count": usage.get(d.id, 0),
            "subdomain_count": len(children.get(d.id, [])),
        })
        for d in ordered
    ]


def _domain_out(service: TaxonomyService, domain_id: str, access: DocumentAccess | None = None) -> DomainOut:
    found = next((d for d in _domain_list(service, access) if d.id == domain_id), None)
    if found is None:
        raise NotFoundError(f"Knowledge domain {domain_id} not found", code="domain_not_found")
    return found


def _require_domain_content_rights(principal: Principal, access: DocumentAccess, domain_id: str | None) -> None:
    """Knowledge managers may edit any domain's content (and add subdomains) tenant-wide; only tenant
    admins change the top level. Taxonomy rights say nothing about document access."""
    if principal.can(Permission.MANAGE_TAXONOMY):
        return
    principal.require(Permission.MANAGE_TAXONOMY_CONTENT)
    if domain_id is None:
        raise ForbiddenError("Only tenant admins can add top-level knowledge domains")


KM_DOMAIN_FIELDS = {"name", "description", "aliases", "external_id"}


@app.get("/taxonomy/domains", response_model=DomainList, responses=protected())
def list_domains(db: DbDep, principal: PrincipalDep, access: AccessDep, include_disabled: bool = True):
    """The knowledge domains the signed-in user works with (all of them for tenant-wide access)."""
    domains = _domain_list(_taxonomy(db, principal), access)
    if not include_disabled:
        domains = [d for d in domains if d.effective_enabled]
    return DomainList(domains=domains, max_depth=MAX_DOMAIN_DEPTH)


@app.post("/taxonomy/domains", response_model=DomainOut, status_code=201, responses=protected(400, 404, 409, 422))
def create_domain(body: DomainCreate, db: DbDep, principal: PrincipalDep, access: AccessDep):
    _require_domain_content_rights(principal, access, body.parent_id)
    service = _taxonomy(db, principal)
    domain = service.create_domain(**body.model_dump())
    return _domain_out(service, domain.id)


@app.get("/taxonomy/domains/{domain_id}", response_model=DomainOut, responses=protected(404))
def get_domain(domain_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep):
    return _domain_out(_taxonomy(db, principal), domain_id, access)


@app.patch("/taxonomy/domains/{domain_id}", response_model=DomainOut, responses=protected(400, 404, 409, 422))
def update_domain(domain_id: str, body: DomainUpdate, db: DbDep, principal: PrincipalDep, access: AccessDep):
    """Rename, describe, alias, enable/disable, move or reposition a domain (tenant admins).
    Knowledge managers may change the name, description, aliases and external ID of granted domains."""
    changes = body.model_dump(exclude_unset=True)
    _require_domain_content_rights(principal, access, domain_id)
    if not principal.can(Permission.MANAGE_TAXONOMY) and set(changes) - KM_DOMAIN_FIELDS:
        raise ForbiddenError("Only tenant admins can move, enable/disable, re-key or reorder domains")
    service = _taxonomy(db, principal)
    service.update_domain(domain_id, changes)
    return _domain_out(service, domain_id)


@app.delete("/taxonomy/domains/{domain_id}", status_code=204, responses=protected(404, 409))
def delete_domain(domain_id: str, db: DbDep, principal: TaxonomyAdminDep):
    """Delete an unused domain. Refused (409) while it has subdomains or assigned documents."""
    _taxonomy(db, principal).delete_domain(domain_id)


@app.post("/taxonomy/domains/reorder", response_model=DomainList, responses=protected(400, 404, 422))
def reorder_domains(body: DomainReorder, db: DbDep, principal: TaxonomyAdminDep):
    service = _taxonomy(db, principal)
    service.reorder_domains(body.parent_id, body.ordered_ids)
    return DomainList(domains=_domain_list(service), max_depth=MAX_DOMAIN_DEPTH)


@app.get("/taxonomy/templates", response_model=DomainTemplateList, responses=protected())
def list_templates(db: DbDep, principal: TaxonomyAdminDep):
    return {"templates": _taxonomy(db, principal).templates()}


@app.post("/taxonomy/templates/apply", response_model=TemplateApplyResult, responses=protected(400, 422))
def apply_templates(body: TemplateApply, db: DbDep, principal: TaxonomyAdminDep):
    """Add the starter domains of the given templates that this workspace does not have yet."""
    service = _taxonomy(db, principal)
    result = service.apply_templates(body.template_keys)
    created_ids = {d.id for d in result["created"]}
    return TemplateApplyResult(
        created=[d for d in _domain_list(service) if d.id in created_ids], skipped=result["skipped"],
    )


@app.get("/taxonomy/document-types", response_model=DocumentTypeList, responses=protected())
def list_document_types(db: DbDep, principal: PrincipalDep, access: AccessDep):
    service = _taxonomy(db, principal)
    usage = service.document_type_usage(None if access.unrestricted else access.condition())
    return {"document_types": [
        DocumentTypeOut.model_validate(t).model_copy(update={"document_count": usage.get(t.id, 0)})
        for t in service.document_types()
    ]}


@app.post("/taxonomy/document-types", response_model=DocumentTypeOut, status_code=201,
          responses=protected(400, 409, 422))
def create_document_type(body: DocumentTypeCreate, db: DbDep, principal: TaxonomyAdminDep):
    return DocumentTypeOut.model_validate(_taxonomy(db, principal).create_document_type(**body.model_dump()))


@app.patch("/taxonomy/document-types/{type_id}", response_model=DocumentTypeOut, responses=protected(400, 404, 409, 422))
def update_document_type(type_id: str, body: DocumentTypeUpdate, db: DbDep, principal: TaxonomyAdminDep):
    service = _taxonomy(db, principal)
    dt = service.update_document_type(type_id, body.model_dump(exclude_unset=True))
    return DocumentTypeOut.model_validate(dt).model_copy(update={"document_count": service.document_type_usage().get(dt.id, 0)})


@app.delete("/taxonomy/document-types/{type_id}", status_code=204, responses=protected(404, 409))
def delete_document_type(type_id: str, db: DbDep, principal: TaxonomyAdminDep):
    _taxonomy(db, principal).delete_document_type(type_id)


@app.get("/taxonomy/metadata-fields", response_model=MetadataFieldList, responses=protected())
def list_metadata_fields(db: DbDep, principal: PrincipalDep, access: AccessDep):
    service = _taxonomy(db, principal)
    usage = service.metadata_field_usage(None if access.unrestricted else access.condition())
    return {"fields": [
        MetadataFieldOut.model_validate(f).model_copy(update={"document_count": usage.get(f.id, 0)})
        for f in service.metadata_fields()
    ]}


@app.post("/taxonomy/metadata-fields", response_model=MetadataFieldOut, status_code=201,
          responses=protected(400, 409, 422))
def create_metadata_field(body: MetadataFieldCreate, db: DbDep, principal: TaxonomyAdminDep):
    return MetadataFieldOut.model_validate(_taxonomy(db, principal).create_metadata_field(**body.model_dump()))


@app.patch("/taxonomy/metadata-fields/{field_id}", response_model=MetadataFieldOut,
           responses=protected(400, 404, 409, 422))
def update_metadata_field(field_id: str, body: MetadataFieldUpdate, db: DbDep, principal: TaxonomyAdminDep):
    service = _taxonomy(db, principal)
    field = service.update_metadata_field(field_id, body.model_dump(exclude_unset=True))
    return MetadataFieldOut.model_validate(field).model_copy(
        update={"document_count": service.metadata_field_usage().get(field.id, 0)}
    )


@app.delete("/taxonomy/metadata-fields/{field_id}", status_code=204, responses=protected(404, 409))
def delete_metadata_field(field_id: str, db: DbDep, principal: TaxonomyAdminDep):
    _taxonomy(db, principal).delete_metadata_field(field_id)


# =========================================================================== members (tenant admins)


def _member_out(admin: MembershipAdmin, rows: list[tuple]) -> list[MemberOut]:
    return [
        MemberOut(
            membership_id=m.id, user_id=u.id, email=u.email, display_name=u.display_name, role=m.role,
            status=m.status, all_domains=m.all_domains, last_login_at=u.last_login_at, created_at=m.created_at,
        )
        for m, u in rows
    ]


@app.get("/admin/members", response_model=MemberList, responses=protected())
def list_members(db: DbDep, principal: AdminDep):
    admin = MembershipAdmin(db, principal)
    return MemberList(members=_member_out(admin, admin.list()))


def _one_member(admin: MembershipAdmin, membership_id: str) -> MemberOut:
    m = admin.get(membership_id)
    return _member_out(admin, [(m, admin.db.get(User, m.user_id))])[0]


@app.post("/admin/members", response_model=MemberOut, status_code=201, responses=protected(400, 409, 422))
def add_member(body: MemberCreate, db: DbDep, principal: AdminDep):
    """Create an account (with an initial password) or add an existing account to this workspace."""
    admin = MembershipAdmin(db, principal)
    m = admin.create(email=body.email, display_name=body.display_name, role=body.role, password=body.password,
                     all_domains=body.all_domains)
    return _one_member(admin, m.id)


@app.patch("/admin/members/{membership_id}", response_model=MemberOut, responses=protected(400, 404, 409, 422))
def update_member(membership_id: str, body: MemberUpdate, db: DbDep, principal: AdminDep):
    admin = MembershipAdmin(db, principal)
    admin.update(membership_id, body.model_dump(exclude_unset=True))
    return _one_member(admin, membership_id)


@app.delete("/admin/members/{membership_id}", status_code=204, responses=protected(404, 409))
def remove_member(membership_id: str, db: DbDep, principal: AdminDep):
    MembershipAdmin(db, principal).remove(membership_id)


@app.post("/admin/members/{membership_id}/approve", response_model=MemberOut, responses=protected(404, 409, 422))
def approve_member(membership_id: str, body: MemberApproval, db: DbDep, principal: AdminDep):
    """Approve a pending access request with a role; the person can then sign in."""
    admin = MembershipAdmin(db, principal)
    admin.approve(membership_id, body.role, body.all_domains)
    return _one_member(admin, membership_id)


@app.post("/admin/members/{membership_id}/reject", status_code=204, responses=protected(404, 409))
def reject_member(membership_id: str, db: DbDep, principal: AdminDep):
    """Decline a pending access request (the account is removed unless it belongs to another workspace)."""
    MembershipAdmin(db, principal).reject(membership_id)
    return Response(status_code=204)


@app.get("/admin/activity", response_model=ActivityMemberList, responses=protected(422))
def activity_members(db: DbDep, principal: AdminDep, days: Annotated[int, Query(ge=1, le=365)] = 30):
    """Every member of the workspace with what they did in the last ``days`` (tenant admins)."""
    return {"days": days, "members": member_summaries(db, principal.tenant_id, days)}


@app.get("/admin/activity/{user_id}", response_model=ActivityTimeline, responses=protected(404, 422))
def activity_timeline(
    user_id: str, db: DbDep, principal: AdminDep,
    before: Annotated[datetime | None, Query(description="Only events before this time (paging)")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    kind: Annotated[list[str] | None, Query(description=f"Only these kinds: {', '.join(KINDS)}")] = None,
):
    """One member's actions, newest first: questions, sign-ins, uploads, document and admin changes.
    Viewing it is recorded in the audit log."""
    member = next((m for m in member_summaries(db, principal.tenant_id, 30) if m["user_id"] == user_id), None)
    if member is None:
        raise NotFoundError("Member not found")
    if kind and any(k not in KINDS for k in kind):
        raise AppError(f"kind must be one of {', '.join(KINDS)}", code="invalid_kind")
    user = db.get(User, user_id)
    timeline = member_timeline(db, principal.tenant_id, user, before=before, limit=limit, kinds=kind)
    if before is None:  # the first page of a view, not every scroll
        db.add(AuditEvent(tenant_id=principal.tenant_id, actor=principal.actor, action="admin.activity_viewed",
                          entity_type="user", entity_id=user_id, details={"email": user.email}))
        db.commit()
    return {"member": member, **timeline}


@app.post("/admin/members/{membership_id}/password", status_code=204, responses=protected(400, 404, 409, 422))
def reset_member_password(membership_id: str, body: PasswordReset, db: DbDep, principal: AdminDep):
    """Set a new password for an account that belongs only to this workspace; ends its sessions."""
    MembershipAdmin(db, principal).reset_password(membership_id, body.password)
    return Response(status_code=204)


# =========================================================================== query history


def _query_summary(log: QueryLog) -> dict[str, Any]:
    return {"id": log.id, "actor": log.actor, "query": log.query, "k": log.k, "status": log.status,
            "error_code": log.error_code, "source_count": len(log.sources or []), "latency_ms": log.latency_ms,
            "created_at": log.created_at}


@app.get("/queries", response_model=QueryLogList, responses=protected(422))
def list_queries(
    db: DbDep, principal: PrincipalDep,
    scope: Annotated[str, Query(pattern="^(mine|all)$", description="'mine' (default) or 'all' (tenant admins)")] = "mine",
    limit: Annotated[int, Query(ge=1, le=MAX_QUERIES_PAGE)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    conditions = [QueryLog.tenant_id == principal.tenant_id]
    if scope == "all":
        principal.require(Permission.VIEW_ALL_QUERIES)
    else:
        principal.require(Permission.VIEW_OWN_HISTORY)
        conditions.append(QueryLog.user_id == principal.user_id)
    total = db.scalar(select(func.count()).select_from(QueryLog).where(*conditions))
    logs = db.scalars(select(QueryLog).where(*conditions)
                      .order_by(QueryLog.created_at.desc(), QueryLog.id.desc()).limit(limit).offset(offset))
    return QueryLogList(queries=[_query_summary(q) for q in logs], total=int(total or 0), limit=limit, offset=offset)


@app.get("/queries/{query_id}", response_model=QueryLogDetail, responses=protected(404))
def get_query(query_id: str, db: DbDep, principal: PrincipalDep):
    log = db.get(QueryLog, query_id)
    if (log is None or log.tenant_id != principal.tenant_id
            or (log.user_id != principal.user_id and not principal.can(Permission.VIEW_ALL_QUERIES))):
        raise NotFoundError("Query not found")
    return QueryLogDetail(**_query_summary(log), answer=log.answer, citations=log.citations or [],
                          sources=log.sources or [], knowledge_areas=log.knowledge_areas, trace=log.trace,
                          scope=log.scope)
