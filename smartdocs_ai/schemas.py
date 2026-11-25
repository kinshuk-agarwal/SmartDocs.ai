"""Pydantic response schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from .db.base import as_utc

# Every timestamp in a response is timezone-aware UTC and serialises as ISO 8601
# with a "Z" suffix (e.g. 2026-11-20T12:34:09.918038Z). Naive values (SQLite
# returns those) are UTC by construction and are tagged, not shifted.
UTCDatetime = Annotated[datetime, AfterValidator(as_utc)]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorResponse(BaseModel):
    """Every error response. Some errors add context fields (e.g. ``job_id``, ``document_id``)."""

    model_config = ConfigDict(extra="allow")

    detail: str = Field(description="Human-readable, client-safe message")
    code: str = Field(description="Stable machine-readable error code")


class ValidationErrorItem(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class ValidationErrorResponse(BaseModel):
    detail: str
    code: str = "validation_error"
    errors: list[ValidationErrorItem]


# --------------------------------------------------------------------------- existing endpoints


class UploadItem(BaseModel):
    filename: str
    outcome: str | None
    status: str
    document_id: str | None
    document_version_id: str | None
    version_number: int | None = None
    error: str | None = None
    error_code: str | None = None


class UploadResponse(BaseModel):
    uploaded: list[str] = Field(description="Filenames accepted (indexed, or detected as duplicates)")
    failed: list[str] = Field(default_factory=list)
    job_id: str
    job_status: str
    documents: list[UploadItem]


class SourceDocument(BaseModel):
    rank: int
    content: str
    distance: float
    metadata: dict[str, Any]


class AskResponse(BaseModel):
    query: str
    answer: str
    citations: list[int] = Field(
        default_factory=list,
        description="Ranks of the source documents the answer cites, in order of first citation",
    )
    sources: list[str]
    source_documents: list[SourceDocument]
    document_ids: list[str] = Field(
        default_factory=list, description="Documents the search was restricted to; empty means all readable documents"
    )
    domain_id: str | None = Field(None, description="Knowledge domain the search was restricted to")
    query_id: str | None = Field(None, description="ID of this question in the query history")
    knowledge_areas: "KnowledgeAreas | None" = None
    trace: dict[str, Any] | None = Field(None, description="Retrieval and generation timings and counts")


class StoreInfo(BaseModel):
    vectors: int = Field(description="Vectors in the active collection belonging to the active tenant")


class Cluster(BaseModel):
    cluster: int
    size: int
    labels: list[str]
    sources: list[str]


class ClusterSummary(BaseModel):
    clusters: list[Cluster]


# --------------------------------------------------------------------------- documents


class VersionOut(ORM):
    id: str
    version_number: int
    status: str
    content_hash: str
    size_bytes: int
    original_filename: str
    file_type: str
    chunking_strategy: str | None
    page_count: int | None
    char_count: int | None
    chunk_count: int | None
    parent_chunk_count: int | None = Field(None, description="Parent (section) chunks; null for flat chunking")
    error: str | None
    created_at: UTCDatetime
    indexed_at: UTCDatetime | None


ClassificationStatusValue = Literal["unclassified", "needs_classification", "classified"]
ClassificationRoleValue = Literal["primary", "secondary"]
ClassificationSourceValue = Literal["manual", "api", "import", "rule"]


class DomainRef(BaseModel):
    domain_id: str
    key: str
    name: str
    role: ClassificationRoleValue
    parent_id: str | None = None


class DocumentTypeRef(BaseModel):
    id: str
    key: str
    name: str


class DocumentSummary(ORM):
    id: str
    tenant_id: str
    filename: str
    file_type: str
    status: str
    current_version_id: str | None
    latest_version_number: int
    created_at: UTCDatetime
    updated_at: UTCDatetime
    deleted_at: UTCDatetime | None
    chunk_count: int = 0
    indexed_chunk_count: int = 0
    classification_status: ClassificationStatusValue = "unclassified"
    document_type_id: str | None = None
    external_id: str | None = None
    domains: list[DomainRef] = Field(default_factory=list, description="Knowledge domains, primary first")
    document_type: DocumentTypeRef | None = None
    owner_user_id: str | None = None
    uploaded_by: str | None = Field(default=None, description="E-mail of the uploader, when known")


class DocumentList(BaseModel):
    documents: list[DocumentSummary]
    total: int = Field(description="Matching documents before pagination")
    limit: int
    offset: int


class DocumentDetail(DocumentSummary):
    current_version: VersionOut | None = None
    versions: list[VersionOut]
    index_metadata_stale: bool = Field(
        False, description="Classification changed but the vectors' taxonomy references are not updated yet"
    )


class ChunkOut(ORM):
    id: str
    chunk_index: int
    text: str
    char_count: int
    start_index: int | None
    page: int | None
    row: int | None
    chunk_level: Literal["child"] | None = Field(None, description="'child', or null for a flat chunk")
    parent_chunk_id: str | None = None
    position_in_parent: int | None = None
    end_index: int | None = None
    page_end: int | None = None
    token_count: int | None = None
    section_title: str | None = None


class ParentChunkOut(ORM):
    id: str
    parent_index: int
    text: str
    char_count: int
    token_count: int
    start_index: int | None
    end_index: int | None
    page_start: int | None
    page_end: int | None
    row_start: int | None
    row_end: int | None
    section_title: str | None
    child_count: int


class ParentChunkList(BaseModel):
    """Parent (section) chunks of one document version, in document order."""

    document_id: str
    document_version_id: str | None
    version_number: int | None
    chunking_strategy: str | None
    parents: list[ParentChunkOut]
    total: int
    limit: int
    offset: int


class ChunkList(BaseModel):
    """One page of a document version's chunks (the text that was indexed), in document order."""

    document_id: str
    document_version_id: str | None
    version_number: int | None
    chunks: list[ChunkOut]
    total: int
    limit: int
    offset: int


class DeleteResponse(BaseModel):
    document_id: str
    deleted: bool = True
    vectors_removed: int
    chunks_removed: int
    files_removed: int


# --------------------------------------------------------------------------- ingestion


class StageOut(ORM):
    id: str
    job_item_id: str | None
    document_version_id: str | None
    stage: str
    status: str
    attempts: int
    input_count: int | None
    output_count: int | None
    failed_count: int | None
    started_at: UTCDatetime
    finished_at: UTCDatetime | None
    duration_ms: int | None
    error: str | None
    details: dict[str, Any] | None


class JobItemOut(ORM):
    id: str
    position: int
    filename: str
    document_id: str | None
    document_version_id: str | None
    status: str
    outcome: str | None
    error_code: str | None
    error: str | None
    finished_at: UTCDatetime | None


class JobMetrics(ORM):
    documents_received: int
    documents_processed: int
    documents_duplicate: int
    documents_failed: int
    pages_processed: int
    text_chars_extracted: int
    chunks_generated: int
    chunks_accepted: int
    chunks_rejected: int
    chunks_persisted: int
    embedding_attempts: int
    embedding_successes: int
    embedding_failures: int
    vectors_written: int
    vectors_verified: int
    embedding_model: str | None
    embedding_dimensions: int | None
    index_version: str | None
    collection_name: str | None
    duration_ms: int | None
    retry_count: int


class JobSummary(ORM):
    id: str
    job_type: str
    status: str
    parent_job_id: str | None
    retry_count: int
    error: str | None
    created_at: UTCDatetime
    started_at: UTCDatetime | None
    finished_at: UTCDatetime | None
    duration_ms: int | None


class JobDetail(JobSummary):
    metrics: JobMetrics
    items: list[JobItemOut]
    stages: list[StageOut]


class JobList(BaseModel):
    jobs: list[JobSummary]
    total: int = Field(description="Matching jobs before pagination")
    limit: int
    offset: int


class PipelineMetrics(BaseModel):
    jobs_total: int
    jobs_by_status: dict[str, int]
    jobs_by_type: dict[str, int]
    totals: dict[str, int]
    total_duration_ms: int
    avg_job_duration_ms: float | None
    retries_total: int
    embedding_models: list[dict[str, Any]]


class SystemLimits(BaseModel):
    max_upload_bytes: int
    max_files_per_request: int
    supported_extensions: list[str]
    max_top_k: int
    default_top_k: int
    documents_page_max: int
    jobs_page_max: int


class ChunkingConfig(BaseModel):
    mode: Literal["parent_child", "flat"]
    parent_tokens: int
    parent_overlap_tokens: int
    child_tokens: int
    child_overlap_tokens: int
    flat_chunk_size: int
    flat_chunk_overlap: int
    token_estimator: str


class Viewer(BaseModel):
    """The signed-in principal in its active workspace and what it may do."""

    actor: str
    display_name: str
    role: Literal["tenant_admin", "knowledge_manager", "member"]
    tenant_name: str
    all_domains: bool
    permissions: list[str]


class SystemInfo(BaseModel):
    """Client-safe configuration the UI needs. Never includes paths, URLs or credentials."""

    app_version: str
    tenant_id: str
    index_version: str
    collection: str
    embedding_provider: str
    embedding_model: str
    llm_provider: str
    llm_model: str
    chunking_strategy: str
    ingestion_mode: str = Field(description="'synchronous': uploads and reindexing finish within the request")
    limits: SystemLimits
    chunking: ChunkingConfig
    viewer: Viewer


class IndexStats(BaseModel):
    collection: str
    index_version: str
    embedding_model: str
    embedding_models: list[dict[str, Any]]
    documents_by_status: dict[str, int]
    sql_chunks: int
    sql_index_records_by_status: dict[str, int]
    sql_indexed_vectors: int
    served_vectors: int
    chroma_vectors: int
    consistent: bool
    documents_metadata_stale: int = Field(0, description="Indexed documents whose vectors' taxonomy references lag SQL")
    missing_in_chroma: list[str] | None = None
    missing_in_chroma_count: int | None = None
    orphaned_in_chroma: list[str] | None = None
    orphaned_in_chroma_count: int | None = None


# --------------------------------------------------------------------------- taxonomy


class DomainOut(ORM):
    id: str
    key: str
    name: str
    description: str | None
    aliases: list[str]
    parent_id: str | None
    enabled: bool
    effective_enabled: bool = Field(description="Enabled and every ancestor enabled; only then assignable")
    position: int
    depth: int = Field(description="1 for a top-level domain")
    path: list[str] = Field(description="Names from the top-level domain down to this one")
    template_key: str | None
    external_id: str | None
    document_count: int = Field(description="Live documents assigned directly to this domain")
    subdomain_count: int
    created_at: UTCDatetime
    updated_at: UTCDatetime


class DomainList(BaseModel):
    domains: list[DomainOut] = Field(description="Ordered by position; build the tree from parent_id")
    max_depth: int


class DomainCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    key: str | None = Field(None, max_length=64, description="Stable identifier; derived from the name if omitted")
    description: str | None = Field(None, max_length=2000)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    parent_id: str | None = None
    enabled: bool = True
    external_id: str | None = Field(None, max_length=255)


class DomainUpdate(BaseModel):
    """Only the fields that are sent are changed. ``parent_id: null`` moves a domain to the top level."""

    name: str | None = Field(None, min_length=1, max_length=120)
    key: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=2000)
    aliases: list[str] | None = Field(None, max_length=20)
    parent_id: str | None = None
    enabled: bool | None = None
    position: int | None = Field(None, ge=0)
    external_id: str | None = Field(None, max_length=255)


class DomainReorder(BaseModel):
    parent_id: str | None = Field(None, description="Whose subdomains to reorder; null for top-level domains")
    ordered_ids: list[str] = Field(description="Every direct subdomain of the parent, in the new order")


class TemplateSubdomain(BaseModel):
    key: str
    name: str
    description: str


class DomainTemplateOut(BaseModel):
    key: str
    name: str
    description: str
    aliases: list[str]
    subdomains: list[TemplateSubdomain]
    nodes_total: int
    nodes_present: int
    status: Literal["applied", "partial", "not_applied"]


class DomainTemplateList(BaseModel):
    templates: list[DomainTemplateOut]


class TemplateApply(BaseModel):
    template_keys: list[str] = Field(min_length=1, max_length=20)


class SkippedTemplateNode(BaseModel):
    template_key: str
    reason: str


class TemplateApplyResult(BaseModel):
    created: list[DomainOut]
    skipped: list[SkippedTemplateNode]


class DocumentTypeOut(ORM):
    id: str
    key: str
    name: str
    description: str | None
    aliases: list[str]
    enabled: bool
    position: int
    template_key: str | None
    external_id: str | None
    document_count: int = 0
    created_at: UTCDatetime
    updated_at: UTCDatetime


class DocumentTypeList(BaseModel):
    document_types: list[DocumentTypeOut]


class DocumentTypeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    key: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=2000)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    enabled: bool = True
    external_id: str | None = Field(None, max_length=255)


class DocumentTypeUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    key: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=2000)
    aliases: list[str] | None = Field(None, max_length=20)
    enabled: bool | None = None
    position: int | None = Field(None, ge=0)
    external_id: str | None = Field(None, max_length=255)


MetadataFieldTypeValue = Literal["string", "text", "number", "boolean", "date", "enum", "url"]


class MetadataFieldOut(ORM):
    id: str
    key: str
    label: str
    description: str | None
    field_type: MetadataFieldTypeValue
    options: list[str] | None
    enabled: bool
    position: int
    document_count: int = 0
    created_at: UTCDatetime
    updated_at: UTCDatetime


class MetadataFieldList(BaseModel):
    fields: list[MetadataFieldOut]


class MetadataFieldCreate(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    field_type: MetadataFieldTypeValue
    key: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=2000)
    options: list[str] | None = Field(None, max_length=100, description="Allowed values (enum fields only)")
    enabled: bool = True


class MetadataFieldUpdate(BaseModel):
    label: str | None = Field(None, min_length=1, max_length=120)
    field_type: MetadataFieldTypeValue | None = None
    key: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=2000)
    options: list[str] | None = Field(None, max_length=100)
    enabled: bool | None = None
    position: int | None = Field(None, ge=0)


# --------------------------------------------------------------------------- classification


class ClassificationDomainOut(BaseModel):
    domain_id: str
    key: str
    name: str
    path: list[str]
    enabled: bool
    role: ClassificationRoleValue
    source: ClassificationSourceValue
    confidence: float | None
    assigned_by: str
    assigned_at: UTCDatetime
    updated_at: UTCDatetime


class ClassificationDocumentType(DocumentTypeRef):
    enabled: bool


class MetadataValueOut(BaseModel):
    field_id: str
    key: str
    label: str
    field_type: MetadataFieldTypeValue
    value: Any
    updated_by: str
    updated_at: UTCDatetime


class ClassificationOut(BaseModel):
    document_id: str
    status: ClassificationStatusValue
    revision: int = Field(description="Increments when a reference stored in vector metadata changes")
    indexed_revision: int = Field(description="Revision the document's vectors carry")
    index_metadata_stale: bool
    domains: list[ClassificationDomainOut]
    document_type: ClassificationDocumentType | None
    external_id: str | None
    metadata: list[MetadataValueOut]


class DomainAssignmentIn(BaseModel):
    domain_id: str
    role: ClassificationRoleValue = "secondary"
    confidence: float | None = Field(None, ge=0, le=1)


class ClassificationUpdate(BaseModel):
    """Only the fields that are sent are changed.

    - ``domains`` replaces the full set of assignments (unchanged ones keep their provenance).
    - ``metadata`` merges by field key; a ``null`` value clears that field.
    - ``needs_classification: true`` flags the document; ``false`` clears the flag.
    """

    domains: list[DomainAssignmentIn] | None = Field(None, max_length=50)
    document_type_id: str | None = None
    external_id: str | None = Field(None, max_length=255)
    metadata: dict[str, Any] | None = None
    needs_classification: bool | None = None
    source: ClassificationSourceValue = "manual"


class IndexSyncOut(BaseModel):
    attempted: bool
    synced: bool
    chunks_updated: int


class ClassificationUpdateResult(BaseModel):
    classification: ClassificationOut
    index_sync: IndexSyncOut


class ClassificationEvent(BaseModel):
    id: str
    action: str
    actor: str
    created_at: UTCDatetime
    details: dict[str, Any] | None


class ClassificationHistory(BaseModel):
    events: list[ClassificationEvent]


# --------------------------------------------------------------------------- authentication

RoleValue = Literal["tenant_admin", "knowledge_manager", "member"]


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    tenant_id: str | None = Field(None, description="Optional workspace to open; must be one of the user's memberships")


class SessionUser(BaseModel):
    id: str
    email: str
    display_name: str


class MembershipRef(BaseModel):
    tenant_id: str
    tenant_name: str
    role: RoleValue


class SessionInfo(BaseModel):
    user: SessionUser
    tenant_id: str
    tenant_name: str
    role: RoleValue
    all_domains: bool
    permissions: list[str]
    memberships: list[MembershipRef]
    expires_at: UTCDatetime
    document_visibility: Literal["owner", "domain"] = "owner"


class SwitchTenantRequest(BaseModel):
    tenant_id: str


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


# --------------------------------------------------------------------------- members and access


class ScopeIn(BaseModel):
    domain_id: str
    include_subdomains: bool = True


class ScopeOut(BaseModel):
    domain_id: str
    name: str
    path: list[str]
    include_subdomains: bool


class MemberOut(BaseModel):
    membership_id: str
    user_id: str
    email: str
    display_name: str
    role: RoleValue
    status: Literal["active", "disabled"]
    all_domains: bool
    scopes: list[ScopeOut]
    last_login_at: UTCDatetime | None
    created_at: UTCDatetime


class MemberList(BaseModel):
    members: list[MemberOut]


class MemberCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    display_name: str | None = Field(None, max_length=120)
    role: RoleValue = "member"
    password: str | None = Field(None, max_length=256, description="Required for a new account; omit for an existing one")
    all_domains: bool = False


class MemberUpdate(BaseModel):
    role: RoleValue | None = None
    status: Literal["active", "disabled"] | None = None
    all_domains: bool | None = None
    display_name: str | None = Field(None, max_length=120)


class PasswordReset(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class ScopesUpdate(BaseModel):
    scopes: list[ScopeIn] = Field(max_length=500)


class DocumentPermissionIn(BaseModel):
    membership_id: str
    effect: Literal["allow", "deny"]
    note: str | None = Field(None, max_length=500)


class DocumentPermissionsUpdate(BaseModel):
    entries: list[DocumentPermissionIn] = Field(max_length=500)


class DomainName(BaseModel):
    domain_id: str
    name: str


class DocumentAccessEntry(BaseModel):
    membership_id: str
    email: str
    display_name: str
    role: RoleValue
    status: Literal["active", "disabled"]
    override: Literal["allow", "deny"] | None
    can_read: bool
    reason: Literal["tenant_admin", "all_domains", "allowed_override", "denied_override", "domains",
                    "missing_domains", "unclassified", "owner", "not_owner"]
    missing_domains: list[DomainName]


class DocumentAccessOut(BaseModel):
    document_id: str
    policy: str = Field(description="How multi-domain documents are evaluated")
    members: list[DocumentAccessEntry]


# --------------------------------------------------------------------------- query history


class KnowledgeAreaRef(BaseModel):
    domain_id: str
    key: str
    name: str
    path: list[str]
    matched: str | None = Field(None, description="The name or alias found in the question")
    excerpts: int | None = Field(None, description="Answer excerpts from documents in this domain")


class KnowledgeAreas(BaseModel):
    detected: list[KnowledgeAreaRef] = Field(description="Domains named in the question (deterministic match)")
    sources: list[KnowledgeAreaRef] = Field(description="Domains of the documents the answer used")
    scope: KnowledgeAreaRef | None = Field(None, description="The domain the question was restricted to")


class QueryLogSummary(BaseModel):
    id: str
    actor: str
    query: str
    k: int
    status: Literal["ok", "error"]
    error_code: str | None
    source_count: int
    latency_ms: int | None
    created_at: UTCDatetime


class QueryLogList(BaseModel):
    queries: list[QueryLogSummary]
    total: int
    limit: int
    offset: int


class QueryLogDetail(QueryLogSummary):
    answer: str | None
    citations: list[int]
    sources: list[dict[str, Any]]
    knowledge_areas: KnowledgeAreas | None
    trace: dict[str, Any] | None
    scope: dict[str, Any] | None


AskResponse.model_rebuild()
