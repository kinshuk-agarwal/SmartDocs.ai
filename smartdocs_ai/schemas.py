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
    classification: Literal["applied", "kept_existing", "not_applied"] | None = Field(
        None, description=(
            "Only when a scope was requested: 'applied' (new document classified with it), 'kept_existing' "
            "(new version of an existing document; its classification is unchanged), 'not_applied' "
            "(duplicate, or no document was created)"),
    )


class UploadResponse(BaseModel):
    uploaded: list[str] = Field(description="Filenames accepted (indexed, or detected as duplicates)")
    failed: list[str] = Field(default_factory=list)
    job_id: str
    job_status: str
    documents: list[UploadItem]
    scope_domain_id: str | None = Field(
        None, description="The domain new documents were classified under (the subdomain if one was chosen)")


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
    intent: "QuestionIntent | None" = Field(None, description="How the question was understood (deterministic)")
    clarification: "Clarification | None" = Field(
        None, description="Set when the question was too ambiguous to answer: what to clarify, with options")
    evidence: "EvidenceCheck | None" = Field(None, description="Whether the retrieved passages were sufficient")
    graph: "GraphEvidence | None" = Field(
        None, description="Knowledge-graph facts used for the answer (relationship / multi-entity questions)")
    conversation_id: str | None = Field(None, description="The chat conversation this answer belongs to")
    follow_up: "FollowUpOut | None" = Field(
        None, description="Set when the question was read as a follow-up: what was searched for, and how")


class FollowUpOut(BaseModel):
    resolved_query: str = Field(description="What was searched for")
    method: Literal["rule", "llm"]
    reason: str
    document_ids: list[str] = Field(default_factory=list, description="Documents carried over from the previous answer")
    style: str | None = Field(None, description="Answer length / detail instruction taken from the question")


class GraphFactOut(BaseModel):
    source: str
    relation: Literal["depends_on", "integrates_with", "manages", "uses", "belongs_to", "triggers"]
    target: str
    document_id: str
    filename: str
    page: int | None = None
    chunk_id: str
    sentence: str = Field(description="The sentence in the document that states this relation")


class GraphEvidence(BaseModel):
    used: bool
    reason: str
    entities: list[dict[str, Any]] = Field(default_factory=list, description="Entities the question names")
    paths: list[list[str]] = Field(default_factory=list, description="Entity paths connecting them")
    facts: list[GraphFactOut] = Field(default_factory=list)


class QuestionIntent(BaseModel):
    type: Literal["factual", "identifier", "summary", "comparison", "relationship", "ambiguous", "blocked"] = Field(
        description="blocked: refused before retrieval as an attempt to override the rules or extract the prompt")
    reason: str
    subjects: list[str] = Field(default_factory=list)
    documents: list[dict[str, str]] = Field(default_factory=list)
    identifiers: list[str] = Field(default_factory=list)


class ClarificationOption(BaseModel):
    label: str
    query: str = Field(description="The question to ask instead")
    document_ids: list[str] = Field(default_factory=list, description="Documents to restrict it to")


class Clarification(BaseModel):
    question: str
    options: list[ClarificationOption] = Field(default_factory=list)


class EvidenceCheck(BaseModel):
    sufficient: bool
    reason: str
    term_coverage: float | None = Field(None, description="Share of the question's key terms found in the passages")
    top_distance: float | None = None
    identifiers_found: list[str] | None = None
    missing_subjects: list[str] | None = Field(None, description="Compared or related subjects without evidence")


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
ClassificationSourceValue = Literal["manual", "api", "import", "rule", "upload"]
# Sources a caller may claim when editing a classification; "upload" is set only by the upload itself.
ClassificationEditSourceValue = Literal["manual", "api", "import", "rule"]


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
    temporary: bool = Field(default=False, description="Temporary upload: purged when the uploader's session ends")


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
    current_stage: str | None = Field(None, description="Stage being processed right now (running items)")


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
    attempts: int = Field(0, description="Processing attempts so far (automatic retries included)")
    max_attempts: int = 3
    next_attempt_at: UTCDatetime | None = Field(None, description="Queued for an automatic retry not before this")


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


HealthStatus = Literal["ok", "degraded", "down", "idle", "inactive"]


class TopologyCheck(BaseModel):
    label: str
    value: str
    status: HealthStatus | None = None


class TopologyError(BaseModel):
    at: UTCDatetime | None = None
    source: str
    message: str


class TopologyNode(BaseModel):
    id: str
    label: str
    role: str
    pipelines: list[Literal["ingestion", "query"]]
    optional: bool
    status: HealthStatus
    summary: str
    checks: list[TopologyCheck]
    errors: list[TopologyError]


class TopologyEdge(BaseModel):
    id: str
    source: str
    target: str
    label: str
    pipeline: Literal["ingestion", "query"]
    enabled: bool
    traffic: int = Field(description="Flows observed over this connection in the window")
    note: str | None = None


class ServiceTopology(BaseModel):
    """Runtime health of every component and the data flows between them (smartdocs_ai.health)."""
    generated_at: UTCDatetime
    window_hours: int
    refresh_seconds: int
    nodes: list[TopologyNode]
    edges: list[TopologyEdge]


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
    ingestion_mode: Literal["worker", "inline"] = Field(
        description="'worker': uploads are queued and processed by a background worker; "
                    "'inline': the request processes them before returning")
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
    source: ClassificationEditSourceValue = "manual"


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
    all_domains: bool = Field(description="Explicit grant: may read every document of the workspace")
    permissions: list[str]
    memberships: list[MembershipRef]
    expires_at: UTCDatetime


class SwitchTenantRequest(BaseModel):
    tenant_id: str


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


# --------------------------------------------------------------------------- members and access


class MemberOut(BaseModel):
    membership_id: str
    user_id: str
    email: str
    display_name: str
    role: RoleValue
    status: Literal["active", "disabled", "pending"] = Field(description="pending: an access request awaiting approval")
    all_domains: bool = Field(description="Explicit grant: may read every document of the workspace")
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


class AccessRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    display_name: str | None = Field(None, max_length=120)


class AccessRequestReceived(BaseModel):
    message: str


class MemberApproval(BaseModel):
    role: RoleValue = "member"
    all_domains: bool = False


class ActivityMember(BaseModel):
    user_id: str
    membership_id: str
    email: str
    display_name: str
    role: RoleValue
    status: Literal["active", "disabled", "pending"]
    last_active_at: UTCDatetime | None
    questions: int
    failed_questions: int
    uploads: int
    sign_ins: int
    document_changes: int


class ActivityMemberList(BaseModel):
    days: int
    members: list[ActivityMember]


class ActivityEvent(BaseModel):
    at: UTCDatetime
    kind: Literal["question", "sign_in", "sign_out", "upload", "document", "admin", "access"]
    title: str
    detail: str | None = None
    status: Literal["ok", "error"] = "ok"
    conversation_id: str | None = None
    document_id: str | None = None


class ActivityTimeline(BaseModel):
    member: ActivityMember
    events: list[ActivityEvent]
    next_before: UTCDatetime | None = Field(None, description="Pass as `before` for the next (older) page")


class PasswordReset(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class DocumentPermissionIn(BaseModel):
    membership_id: str
    effect: Literal["allow", "deny"]
    note: str | None = Field(None, max_length=500)


class DocumentPermissionsUpdate(BaseModel):
    entries: list[DocumentPermissionIn] = Field(max_length=500)


class DocumentAccessEntry(BaseModel):
    membership_id: str
    email: str
    display_name: str
    role: RoleValue
    status: Literal["active", "disabled"]
    override: Literal["allow", "deny"] | None
    can_read: bool
    reason: Literal["tenant_admin", "owner", "denied_override", "all_domains", "allowed_override", "not_shared"]


class DocumentAccessOut(BaseModel):
    document_id: str
    policy: str = Field(description="How document access is decided")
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


class ConversationOut(BaseModel):
    id: str
    title: str
    created_at: UTCDatetime
    updated_at: UTCDatetime
    turn_count: int


class ConversationList(BaseModel):
    conversations: list[ConversationOut]
    total: int
    limit: int
    offset: int


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ConversationTurn(AskResponse):
    asked_at: UTCDatetime
    k: int
    status: Literal["ok", "error"]
    error_code: str | None = None


class ConversationDetail(ConversationOut):
    turns: list[ConversationTurn] = Field(description="Oldest first. Passages are re-read from the live index with "
                                                      "the reader's current access; deleted ones are marked unavailable.")


AskResponse.model_rebuild()
ConversationTurn.model_rebuild()


# =========================================================================== retrieval evaluation


class EvalDatasetInfo(BaseModel):
    name: str
    valid: bool
    error: str | None = Field(None, description="Why the dataset cannot be used (when not valid)")
    version: str | None = None
    purpose: Literal["smoke_test", "benchmark"] | None = None
    description: str | None = None
    mode: Literal["corpus", "live"] | None = Field(
        None, description="corpus: brings its own documents (evaluation tenant); live: runs on this workspace")
    query_count: int | None = None
    categories: dict[str, int] | None = None
    corpus_documents: int | None = None
    labels_verified: bool | None = None
    unverified_queries: int | None = None
    sha256: str | None = None


class EvalDatasetList(BaseModel):
    datasets: list[EvalDatasetInfo]


class EvaluationRunRequest(BaseModel):
    dataset: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    allow_unverified: bool = Field(
        False, description="Run even if some relevance labels are not verified (the run is marked preliminary)")


class MetricValue(BaseModel):
    mean: float | None = Field(description="Mean over the queries where the metric is defined")
    n: int = Field(description="Number of queries the mean is over")


class EvaluationRunSummary(ORM):
    id: str
    status: Literal["running", "succeeded", "failed"]
    error: str | None
    actor: str
    dataset_name: str
    dataset_version: str
    dataset_sha256: str
    dataset_purpose: Literal["smoke_test", "benchmark"]
    labels_verified: bool
    preliminary: bool = Field(description="Smoke-test dataset or unverified labels: not a meaningful baseline")
    mode: Literal["corpus", "live"]
    embedding_model: str
    index_version: str
    collection_name: str
    retrieval_config: dict[str, Any]
    query_count: int
    scored_query_count: int
    invalid_query_count: int
    overall: dict[str, MetricValue] | None = Field(None, description="Aggregate metrics over scored queries")
    started_at: UTCDatetime
    finished_at: UTCDatetime | None
    duration_ms: int | None


class EvaluationRunList(BaseModel):
    runs: list[EvaluationRunSummary]
    total: int
    limit: int
    offset: int


class ExpectedPassage(BaseModel):
    key: str
    document: str
    quote: str
    grade: int = Field(description="3 directly answers, 2 relevant, 1 partially relevant")
    note: str | None = None
    matching_chunk_ids: list[str] = Field(description="Chunks of the document containing the quote")
    found_at_rank: int | None = Field(description="Rank at which it was first retrieved (None: not in the top 10)")


class RetrievedPassage(BaseModel):
    rank: int
    chunk_id: str
    document_id: str
    document: str = Field(description="Corpus key (corpus mode) or filename")
    filename: str
    page: int | None = None
    section_title: str | None = None
    distance: float
    grade: int = Field(description="Best grade of the expected passages this chunk contains; 0 = not relevant")
    judgments: list[str]
    text: str = Field(description="Snapshot of the chunk text when the run executed")
    truncated: bool
    retrieval: dict[str, Any] | None = Field(
        None, description="Strategy used for the query and this passage's dense / keyword rank")


class EvaluationQueryOut(ORM):
    query_id: str
    category: str
    query: str
    status: Literal["scored", "unanswerable", "invalid_labels"]
    error: str | None
    expected: list[ExpectedPassage]
    retrieved: list[RetrievedPassage]
    metrics: dict[str, float | None]
    first_relevant_rank: int | None
    top_distance: float | None
    latency_ms: int | None


class EvaluationRunDetail(EvaluationRunSummary):
    metrics: dict[str, Any] | None = Field(
        None, description="overall, by_category, unanswerable (top distances), answerable_top_distance, missed_queries")
    results: list[EvaluationQueryOut]
