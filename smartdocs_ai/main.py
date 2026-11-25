"""FastAPI application.

Run with:  uvicorn smartdocs_ai.main:app --reload

Every endpoint except ``POST /auth/login`` (and ``/auth/logout``) requires a session. The tenant
of a request is the session's active membership; document content passes through
:class:`smartdocs_ai.access.DocumentAccess`, capabilities through :class:`smartdocs_ai.access.Permission`.
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from . import queries
from .access import DocumentAccess, Permission, Principal, explain_access
from .auth import AuthService, MembershipAdmin, bootstrap_admin
from .chunking import TOKENIZER_ID
from .classification import ClassificationService, document_summaries, index_metadata_stale
from .clustering import summarize_clusters
from .config import Settings, get_settings
from .db import ensure_tenant, migrate
from .db.models import (
    ClassificationStatus,
    DocumentDomain,
    DocumentStatus,
    DocumentVersion,
    JobStatus,
    KnowledgeDomain,
    Membership,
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
from .errors import INTERNAL_ERROR_MESSAGE, AppError, ForbiddenError, NotFoundError
from .ingestion import IncomingFile, IngestionService
from .knowledge_areas import domain_document_ids, knowledge_areas
from .providers import build_chat_model
from .rag_pipeline import answer_question, chunking_strategy
from .schemas import (
    AskResponse,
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
    ScopesUpdate,
    SessionInfo,
    StoreInfo,
    SwitchTenantRequest,
    SystemInfo,
    SystemLimits,
    TemplateApply,
    TemplateApplyResult,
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
DEFAULT_TOP_K = 3
MAX_ASK_DOCUMENTS = 20
MAX_DOCUMENTS_PAGE = 200
MAX_JOBS_PAGE = 500
MAX_CHUNKS_PAGE = 200
MAX_QUERIES_PAGE = 100
ACCESS_POLICY = (
    "Tenant admins read everything. Otherwise an explicit deny hides a document; tenant-wide members read "
    "the rest; an explicit allow grants it; else the document must be classified and every one of its "
    "knowledge domains must be within the member's granted domains."
)
OWNER_ACCESS_POLICY = (
    "Tenant admins read and manage everything. Everyone else reads only the documents they uploaded, plus "
    "documents an admin shares with them (allow); a deny removes such a share."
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
        recovered = IngestionService(session, settings, index=None, embedder=None).recover_interrupted_jobs()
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


def _ingestion(db: Session, settings: Settings, index, embedder, principal: Principal, access: DocumentAccess):
    return IngestionService(
        db, settings, index, embedder, actor=principal.actor, tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        membership_id=None if principal.tenant_wide or principal.owner_scoped else principal.membership_id,
        can_access=None if access.unrestricted else (lambda doc: access.can_read(doc.id)),
        private_namespace=principal.owner_scoped and not principal.is_admin,
    )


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
        expires_at=resolved.session.expires_at, document_visibility=settings.document_visibility,
    )


@app.post("/auth/login", response_model=SessionInfo, responses=error_responses(401, 403, 422, 429))
def login(body: LoginRequest, request: Request, response: Response, settings: SettingsDep, db: DbDep):
    """Sign in with e-mail and password. Sets an HttpOnly session cookie."""
    check_csrf(request)
    service = AuthService(db, settings)
    token, session = service.login(body.email, body.password, body.tenant_id, request.headers.get("user-agent"))
    _set_session_cookie(response, settings, token)
    return _session_info(db, settings, service.resolve(token))


@app.post("/auth/logout", status_code=204, responses=error_responses(403))
def logout(request: Request, response: Response, settings: SettingsDep, db: DbDep):
    """End the current session (idempotent)."""
    check_csrf(request)
    AuthService(db, settings).logout(request.cookies.get(settings.session_cookie_name))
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
        ingestion_mode="synchronous",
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
    settings: SettingsDep, db: DbDep, index: IndexDep, embedder: EmbedderDep, principal: ManageDocumentsDep,
    access: AccessDep, files: list[UploadFile] = File(...),
):
    if not files:
        raise AppError("No files uploaded")
    if len(files) > settings.max_files_per_request:
        raise AppError(f"Too many files: at most {settings.max_files_per_request} per request", code="too_many_files")

    incoming: list[IncomingFile] = []
    for f in files:
        safe_name = sanitize_filename(f.filename)
        content = await f.read(settings.max_upload_bytes + 1)
        validate_content(safe_name, content, settings.max_upload_bytes)
        incoming.append(IncomingFile(original_name=f.filename or safe_name, safe_name=safe_name, content=content))

    service = _ingestion(db, settings, index, embedder, principal, access)
    job = await run_in_threadpool(service.upload, incoming)

    items = [
        UploadItem(
            filename=i.filename, outcome=i.outcome, status=i.status, document_id=i.document_id,
            document_version_id=i.document_version_id, error=i.error, error_code=i.error_code,
            version_number=(db.get(DocumentVersion, i.document_version_id).version_number
                            if i.document_version_id else None),
        )
        for i in job.items
    ]
    body = UploadResponse(
        uploaded=[i.filename for i in items if i.status in ("succeeded", "duplicate")],
        failed=[i.filename for i in items if i.status == "failed"],
        job_id=job.id, job_status=job.status, documents=items,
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


def _restricted_domains(meta: dict[str, Any], visible: set[str] | None) -> dict[str, Any]:
    if visible is not None and meta.get("domain_ids"):
        kept = [d for d in meta["domain_ids"] if d in visible]
        meta = {**meta, "domain_ids": kept} if kept else {k: v for k, v in meta.items() if k != "domain_ids"}
    return meta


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
):
    """Answer from the documents the signed-in user may read. Authorization is applied to the vector
    search, to SQL hydration and to section expansion; nothing else is ever retrieved or cited."""
    principal.require(Permission.USE_ASSISTANT)
    if not query or not query.strip():
        raise AppError("Query is required", code="query_required")
    if k > settings.max_top_k:
        raise AppError(f"k must be at most {settings.max_top_k}", code="k_too_large")
    started = time.perf_counter()
    visible = access.visible_domain_ids()

    scope: set[str] | None = None
    document_ids = list(dict.fromkeys(document_id or []))
    if document_ids:
        live = queries.live_document_ids(db, principal.tenant_id, document_ids) & access.accessible_ids(document_ids)
        missing = [d for d in document_ids if d not in live]
        if missing:
            raise NotFoundError("Document not found", document_id=missing[0])
        scope = set(document_ids)
    if domain_id:
        if visible is not None and domain_id not in visible:
            raise NotFoundError(f"Knowledge domain {domain_id} not found", code="domain_not_found")
        in_domain = domain_document_ids(db, principal.tenant_id, domain_id)
        scope = in_domain if scope is None else scope & in_domain
    if not access.unrestricted:
        readable = access.all_accessible_ids() or set()
        scope = readable if scope is None else scope & readable

    trace: dict[str, Any] = {}
    log = QueryLog(
        tenant_id=principal.tenant_id, user_id=principal.user_id, actor=principal.actor, query=query.strip()[:4000],
        k=k, scope={"document_ids": document_ids, "domain_id": domain_id}, status="ok",
    )
    try:
        result = answer_question(
            session=db, index=index, embedder=embedder, llm=llm, query=query.strip(), k=k,
            tenant_id=principal.tenant_id, document_ids=sorted(scope) if scope is not None else None,
            access_condition=None if access.unrestricted else access.condition(),
            answer_context=settings.answer_context, parent_context_max_tokens=settings.parent_context_max_tokens,
            trace=trace,
        )
    except AppError as exc:
        db.rollback()
        log.status, log.error_code = "error", exc.code
        log.latency_ms, log.trace = int((time.perf_counter() - started) * 1000), trace
        db.add(log)
        db.commit()
        raise

    sources = [
        {**sd, "metadata": _restricted_domains(sd["metadata"], visible)} for sd in result.source_documents
    ]
    areas = knowledge_areas(
        db, principal.tenant_id, query, [sd["metadata"].get("domain_ids", []) for sd in sources], visible, domain_id,
    )
    trace["total_ms"] = int((time.perf_counter() - started) * 1000)
    log.answer, log.citations, log.knowledge_areas, log.trace = result.answer, result.citations, areas, trace
    log.latency_ms = trace["total_ms"]
    log.sources = [
        {"rank": sd["rank"], "document_id": sd["metadata"].get("document_id"), "source": sd["metadata"].get("source"),
         "chunk_id": sd["metadata"].get("chunk_id"), "page": sd["metadata"].get("page"),
         "section_title": sd["metadata"].get("section_title"), "distance": sd["distance"],
         "context": sd["metadata"].get("context")}
        for sd in sources
    ]
    db.add(log)
    db.commit()
    return {"query": query, "answer": result.answer, "citations": result.citations, "sources": result.sources,
            "source_documents": sources, "document_ids": document_ids, "domain_id": domain_id,
            "query_id": log.id, "knowledge_areas": areas, "trace": trace}


# =========================================================================== documents


def _visible_refs(summary: dict[str, Any], visible: set[str] | None) -> dict[str, Any]:
    if visible is None:
        return summary
    return {**summary, "domains": [d for d in summary["domains"] if d["domain_id"] in visible]}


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
    visible = access.visible_domain_ids()
    domain_ids = None
    if domain_id:
        if visible is not None and domain_id not in visible:
            raise NotFoundError(f"Knowledge domain {domain_id} not found", code="domain_not_found")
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
            **_visible_refs(summaries[d.id], visible), "uploaded_by": uploaders.get(d.owner_user_id),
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
    summary = _visible_refs(document_summaries(db, principal.tenant_id, [doc])[doc.id], access.visible_domain_ids())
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
def reindex_document(document_id: str, settings: SettingsDep, db: DbDep, index: IndexDep, embedder: EmbedderDep,
                     principal: ManageDocumentsDep, access: AccessDep):
    access.get_manageable_document(document_id)
    return _job_detail(_ingestion(db, settings, index, embedder, principal, access).reindex_document(document_id))


# --------------------------------------------------------------------------- classification


def _classification_view(service: ClassificationService, document_id: str, visible: set[str] | None) -> dict:
    view = service.view(document_id)
    if visible is not None:
        view["domains"] = [d for d in view["domains"] if d["domain_id"] in visible]
    return view


@app.get("/documents/{document_id}/classification", response_model=ClassificationOut, responses=protected(404))
def get_classification(document_id: str, db: DbDep, principal: PrincipalDep, access: AccessDep):
    access.get_document(document_id)
    service = ClassificationService(db, principal.tenant_id, actor=principal.actor)
    return _classification_view(service, document_id, access.visible_domain_ids())


@app.patch(
    "/documents/{document_id}/classification", response_model=ClassificationUpdateResult,
    responses=protected(400, 404, 409, 422),
)
def update_classification(
    document_id: str, body: ClassificationUpdate, db: DbDep, index: IndexDep, principal: ClassifierDep,
    access: AccessDep,
):
    """Change a document's domains, document type, external ID, custom metadata or review flag.

    A scoped classifier can only assign domains it was granted; assignments to other domains are
    kept as they are. Vector metadata is patched in place (no re-embedding)."""
    access.get_document(document_id)
    visible = access.visible_domain_ids()
    changes = body.model_dump(exclude_unset=True, exclude={"source"})
    if "domains" in changes and changes["domains"] is not None:
        requested = [d.model_dump() for d in body.domains or []]
        if visible is not None:
            outside = [d["domain_id"] for d in requested if d["domain_id"] not in visible]
            if outside:
                raise AppError(f"Knowledge domain {outside[0]} does not exist in this workspace",
                               code="invalid_domain", domain_id=outside[0])
            kept = db.execute(select(DocumentDomain.domain_id, DocumentDomain.role).where(
                DocumentDomain.document_id == document_id, DocumentDomain.domain_id.notin_(visible))).all()
            requested += [{"domain_id": d, "role": r} for d, r in kept]
        changes["domains"] = requested
    service = ClassificationService(db, principal.tenant_id, actor=principal.actor, index=index)
    result = service.update(document_id, changes, source=body.source)
    return ClassificationUpdateResult(classification=_classification_view(service, document_id, visible),
                                      index_sync=result["index_sync"])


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
    names = dict(db.execute(select(KnowledgeDomain.id, KnowledgeDomain.name)
                            .where(KnowledgeDomain.tenant_id == principal.tenant_id)).all())
    entries = []
    for membership, user in admin.list():
        why = explain_access(db, principal.tenant_id, document_id, membership, owner_scoped=principal.owner_scoped)
        entries.append({
            "membership_id": membership.id, "email": user.email, "display_name": user.display_name,
            "role": membership.role, "status": membership.status, "override": overrides.get(membership.id),
            "can_read": why["can_read"] and membership.status == "active", "reason": why["reason"],
            "missing_domains": [{"domain_id": d, "name": names.get(d, d)} for d in why["missing_domain_ids"]],
        })
    policy = OWNER_ACCESS_POLICY if principal.owner_scoped else ACCESS_POLICY
    return DocumentAccessOut(document_id=document_id, policy=policy, members=entries)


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
def retry_job(job_id: str, settings: SettingsDep, db: DbDep, index: IndexDep, embedder: EmbedderDep,
              principal: ManageDocumentsDep, access: AccessDep):
    queries.get_job(db, principal.tenant_id, job_id, visibility=access.job_condition())
    return _job_detail(_ingestion(db, settings, index, embedder, principal, access).retry_job(job_id))


@app.get("/ingestion/metrics", response_model=PipelineMetrics, responses=protected())
def ingestion_metrics(db: DbDep, principal: AnalyticsDep):
    return queries.pipeline_metrics(db, principal.tenant_id)


@app.get("/index/stats", response_model=IndexStats, responses=protected(422))
def get_index_stats(db: DbDep, index: IndexDep, principal: AnalyticsDep, verify: bool = False):
    return queries.index_stats(db, principal.tenant_id, index, verify=verify)


# =========================================================================== taxonomy


def _taxonomy(db: Session, principal: Principal) -> TaxonomyService:
    return TaxonomyService(db, principal.tenant_id, actor=principal.actor)


def _domain_list(service: TaxonomyService, access: DocumentAccess | None = None) -> list[DomainOut]:
    """Domains the caller may see, in tree order (depth-first by position), with usage counted
    over the caller's readable documents only."""
    visible = access.visible_domain_ids() if access else None
    condition = None if access is None or access.unrestricted else access.condition()
    domains = service.domains()
    info = service.domain_tree_info(domains)
    usage = service.domain_usage(condition)
    shown = [d for d in domains if visible is None or d.id in visible]
    shown_ids = {d.id for d in shown}
    children: dict[str | None, list] = {}
    for d in shown:
        children.setdefault(d.parent_id if d.parent_id in shown_ids else None, []).append(d)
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
    """Knowledge managers may edit domains (and add subdomains) within their granted domains."""
    if principal.can(Permission.MANAGE_TAXONOMY):
        return
    principal.require(Permission.MANAGE_TAXONOMY_CONTENT)
    visible = access.visible_domain_ids()
    if domain_id is None:
        raise ForbiddenError("Only tenant admins can add top-level knowledge domains")
    if visible is not None and domain_id not in visible:
        raise NotFoundError(f"Knowledge domain {domain_id} not found", code="domain_not_found")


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
    scopes = admin.scopes([m.id for m, _ in rows])
    service = TaxonomyService(admin.db, admin.tenant_id)
    domains = {d.id: d for d in service.domains()}
    info = service.domain_tree_info(list(domains.values()))
    return [
        MemberOut(
            membership_id=m.id, user_id=u.id, email=u.email, display_name=u.display_name, role=m.role,
            status=m.status, all_domains=m.all_domains, last_login_at=u.last_login_at, created_at=m.created_at,
            scopes=[{"domain_id": s.domain_id, "name": domains[s.domain_id].name, "path": info[s.domain_id]["path"],
                     "include_subdomains": s.include_subdomains} for s in scopes[m.id] if s.domain_id in domains],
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


@app.post("/admin/members/{membership_id}/password", status_code=204, responses=protected(400, 404, 409, 422))
def reset_member_password(membership_id: str, body: PasswordReset, db: DbDep, principal: AdminDep):
    """Set a new password for an account that belongs only to this workspace; ends its sessions."""
    MembershipAdmin(db, principal).reset_password(membership_id, body.password)
    return Response(status_code=204)


@app.put("/admin/members/{membership_id}/scopes", response_model=MemberOut, responses=protected(400, 404, 422))
def set_member_scopes(membership_id: str, body: ScopesUpdate, db: DbDep, principal: AdminDep):
    """Replace the knowledge domains (and optionally their subdomains) this member may read."""
    admin = MembershipAdmin(db, principal)
    admin.set_scopes(membership_id, [s.model_dump() for s in body.scopes])
    return _one_member(admin, membership_id)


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
