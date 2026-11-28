import { request, uploadDocuments } from "./client";
import type {
  AskResponse,
  ChunkList,
  ChunkListParams,
  ClassificationHistory,
  ClassificationOut,
  ClassificationUpdate,
  ClassificationUpdateResult,
  ClusterSummary,
  DeleteResponse,
  DocumentDetail,
  DocumentList,
  DocumentListParams,
  DocumentTypeCreate,
  DocumentTypeList,
  DocumentTypeOut,
  DocumentTypeUpdate,
  DomainCreate,
  DomainList,
  DomainOut,
  DomainTemplateList,
  DomainUpdate,
  IndexStats,
  ServiceTopology,
  ConversationDetail,
  ConversationList,
  ConversationOut,
  IndexSyncOut,
  JobDetail,
  JobList,
  JobListParams,
  MetadataFieldCreate,
  MetadataFieldList,
  MetadataFieldOut,
  MetadataFieldUpdate,
  ParentChunkList,
  ParentListParams,
  PipelineMetrics,
  StoreInfo,
  SystemInfo,
  TemplateApplyResult,
  DocumentAccessOut,
  DocumentPermissionIn,
  MemberCreate,
  MemberList,
  MemberOut,
  ActivityMemberList,
  ActivityTimeline,
  ActivityKind,
  MemberUpdate,
  QueryLogDetail,
  QueryLogList,
  SessionInfo,
  EvalDatasetList,
  EvaluationRunDetail,
  EvaluationRunList,
} from "./types";

const enc = encodeURIComponent;

export const api = {
  // Authentication (session cookie; the tenant always comes from the session)
  session: (signal?: AbortSignal) => request<SessionInfo>("/auth/session", { signal }),
  login: (email: string, password: string) =>
    request<SessionInfo>("/auth/login", { method: "POST", body: { email, password } }),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  /** Self sign-up: the account stays pending until a workspace admin approves it. */
  register: (body: { email: string; password: string; display_name?: string }) =>
    request<{ message: string }>("/auth/register", { method: "POST", body }),
  switchTenant: (tenantId: string) =>
    request<SessionInfo>("/auth/switch-tenant", { method: "POST", body: { tenant_id: tenantId } }),
  changePassword: (current: string, next: string) =>
    request<void>("/auth/password", { method: "POST", body: { current_password: current, new_password: next } }),

  // Members (tenant admins)
  listMembers: (signal?: AbortSignal) => request<MemberList>("/admin/members", { signal }),
  addMember: (body: MemberCreate) => request<MemberOut>("/admin/members", { method: "POST", body }),
  updateMember: (id: string, body: MemberUpdate) =>
    request<MemberOut>(`/admin/members/${enc(id)}`, { method: "PATCH", body }),
  removeMember: (id: string) => request<void>(`/admin/members/${enc(id)}`, { method: "DELETE" }),
  approveMember: (id: string, role: MemberOut["role"]) =>
    request<MemberOut>(`/admin/members/${enc(id)}/approve`, { method: "POST", body: { role } }),
  rejectMember: (id: string) => request<void>(`/admin/members/${enc(id)}/reject`, { method: "POST" }),
  activityMembers: (days: number, signal?: AbortSignal) =>
    request<ActivityMemberList>("/admin/activity", { query: { days }, signal }),
  activityTimeline: (userId: string, opts: { before?: string | null; kinds?: ActivityKind[] } = {}, signal?: AbortSignal) =>
    request<ActivityTimeline>(`/admin/activity/${enc(userId)}`, {
      query: { before: opts.before ?? undefined, kind: opts.kinds ?? [], limit: 50 }, signal,
    }),
  resetMemberPassword: (id: string, password: string) =>
    request<void>(`/admin/members/${enc(id)}/password`, { method: "POST", body: { password } }),
  documentAccess: (id: string, signal?: AbortSignal) =>
    request<DocumentAccessOut>(`/documents/${enc(id)}/access`, { signal }),
  setDocumentAccess: (id: string, entries: DocumentPermissionIn[]) =>
    request<DocumentAccessOut>(`/documents/${enc(id)}/access`, { method: "PUT", body: { entries } }),

  // Query history
  listQueries: (scope: "mine" | "all", limit: number, offset: number, signal?: AbortSignal) =>
    request<QueryLogList>("/queries", { query: { scope, limit, offset }, signal }),
  getQuery: (id: string, signal?: AbortSignal) => request<QueryLogDetail>(`/queries/${enc(id)}`, { signal }),

  systemInfo: (signal?: AbortSignal) => request<SystemInfo>("/system/info", { signal }),
  systemTopology: (signal?: AbortSignal) => request<ServiceTopology>("/system/topology", { signal }),
  storeInfo: (signal?: AbortSignal) => request<StoreInfo>("/store_info", { signal }),

  listDocuments: (params: DocumentListParams = {}, signal?: AbortSignal) =>
    request<DocumentList>("/documents", { query: { ...params }, signal }),
  getDocument: (id: string, signal?: AbortSignal) => request<DocumentDetail>(`/documents/${enc(id)}`, { signal }),
  listChunks: (id: string, params: ChunkListParams = {}, signal?: AbortSignal) =>
    request<ChunkList>(`/documents/${enc(id)}/chunks`, { query: { ...params }, signal }),
  listParents: (id: string, params: ParentListParams = {}, signal?: AbortSignal) =>
    request<ParentChunkList>(`/documents/${enc(id)}/parents`, { query: { ...params }, signal }),
  deleteDocument: (id: string) => request<DeleteResponse>(`/documents/${enc(id)}`, { method: "DELETE" }),
  reindexDocument: (id: string) => request<JobDetail>(`/documents/${enc(id)}/reindex`, { method: "POST" }),
  upload: uploadDocuments,

  getClassification: (id: string, signal?: AbortSignal) =>
    request<ClassificationOut>(`/documents/${enc(id)}/classification`, { signal }),
  updateClassification: (id: string, body: ClassificationUpdate) =>
    request<ClassificationUpdateResult>(`/documents/${enc(id)}/classification`, { method: "PATCH", body }),
  syncClassification: (id: string) =>
    request<IndexSyncOut>(`/documents/${enc(id)}/classification/sync`, { method: "POST" }),
  classificationHistory: (id: string, signal?: AbortSignal) =>
    request<ClassificationHistory>(`/documents/${enc(id)}/classification/history`, { signal }),

  listJobs: (params: JobListParams = {}, signal?: AbortSignal) =>
    request<JobList>("/ingestion/jobs", { query: { ...params }, signal }),
  getJob: (id: string, signal?: AbortSignal) => request<JobDetail>(`/ingestion/jobs/${enc(id)}`, { signal }),
  retryJob: (id: string) => request<JobDetail>(`/ingestion/jobs/${enc(id)}/retry`, { method: "POST" }),
  metrics: (signal?: AbortSignal) => request<PipelineMetrics>("/ingestion/metrics", { signal }),

  indexStats: (verify = false, signal?: AbortSignal) =>
    request<IndexStats>("/index/stats", { query: { verify }, signal }),
  clusters: (k = 5, labels = 5, signal?: AbortSignal) =>
    request<ClusterSummary>("/cluster_summary", { query: { k, labels }, signal }),

  /** `documentIds` restricts retrieval to those documents; empty or omitted searches every document.
   *  `chat`: continue a conversation (`conversationId`) or start one (`newConversation`). */
  ask: (query: string, k: number, documentIds: readonly string[] = [], domainId?: string | null,
    chat?: { conversationId?: string | null; newConversation?: boolean }, signal?: AbortSignal) =>
    request<AskResponse>("/ask", {
      query: {
        query, k, document_id: documentIds, domain_id: domainId ?? undefined,
        conversation_id: chat?.conversationId ?? undefined, new_conversation: chat?.newConversation ? true : undefined,
      },
      signal,
    }),

  // Chat conversations (each user's own)
  listConversations: (signal?: AbortSignal) => request<ConversationList>("/conversations", { query: { limit: 100 }, signal }),
  getConversation: (id: string, signal?: AbortSignal) => request<ConversationDetail>(`/conversations/${enc(id)}`, { signal }),
  renameConversation: (id: string, title: string) =>
    request<ConversationOut>(`/conversations/${enc(id)}`, { method: "PATCH", body: { title } }),
  deleteConversation: (id: string) => request<void>(`/conversations/${enc(id)}`, { method: "DELETE" }),

  // Taxonomy (writes require the admin role)
  listDomains: (signal?: AbortSignal) => request<DomainList>("/taxonomy/domains", { signal }),
  createDomain: (body: DomainCreate) => request<DomainOut>("/taxonomy/domains", { method: "POST", body }),
  updateDomain: (id: string, body: DomainUpdate) =>
    request<DomainOut>(`/taxonomy/domains/${enc(id)}`, { method: "PATCH", body }),
  deleteDomain: (id: string) => request<void>(`/taxonomy/domains/${enc(id)}`, { method: "DELETE" }),
  reorderDomains: (parentId: string | null, orderedIds: string[]) =>
    request<DomainList>("/taxonomy/domains/reorder", {
      method: "POST", body: { parent_id: parentId, ordered_ids: orderedIds },
    }),
  listTemplates: (signal?: AbortSignal) => request<DomainTemplateList>("/taxonomy/templates", { signal }),
  applyTemplates: (keys: string[]) =>
    request<TemplateApplyResult>("/taxonomy/templates/apply", { method: "POST", body: { template_keys: keys } }),
  listDocumentTypes: (signal?: AbortSignal) => request<DocumentTypeList>("/taxonomy/document-types", { signal }),
  createDocumentType: (body: DocumentTypeCreate) =>
    request<DocumentTypeOut>("/taxonomy/document-types", { method: "POST", body }),
  updateDocumentType: (id: string, body: DocumentTypeUpdate) =>
    request<DocumentTypeOut>(`/taxonomy/document-types/${enc(id)}`, { method: "PATCH", body }),
  deleteDocumentType: (id: string) => request<void>(`/taxonomy/document-types/${enc(id)}`, { method: "DELETE" }),
  listMetadataFields: (signal?: AbortSignal) => request<MetadataFieldList>("/taxonomy/metadata-fields", { signal }),
  createMetadataField: (body: MetadataFieldCreate) =>
    request<MetadataFieldOut>("/taxonomy/metadata-fields", { method: "POST", body }),
  updateMetadataField: (id: string, body: MetadataFieldUpdate) =>
    request<MetadataFieldOut>(`/taxonomy/metadata-fields/${enc(id)}`, { method: "PATCH", body }),
  deleteMetadataField: (id: string) => request<void>(`/taxonomy/metadata-fields/${enc(id)}`, { method: "DELETE" }),

  // Retrieval evaluation (tenant admins)
  evalDatasets: (signal?: AbortSignal) => request<EvalDatasetList>("/evaluations/datasets", { signal }),
  listEvaluations: (limit: number, offset: number, signal?: AbortSignal) =>
    request<EvaluationRunList>(`/evaluations?limit=${limit}&offset=${offset}`, { signal }),
  getEvaluation: (id: string, signal?: AbortSignal) => request<EvaluationRunDetail>(`/evaluations/${enc(id)}`, { signal }),
  runEvaluation: (dataset: string, allowUnverified: boolean) =>
    request<EvaluationRunDetail>("/evaluations", { method: "POST", body: { dataset, allow_unverified: allowUnverified } }),
};

/** Query keys, grouped so mutations can invalidate whole families. */
export const qk = {
  session: ["session"] as const,
  topology: ["system-topology"] as const,
  conversations: ["conversations"] as const,
  members: ["members"] as const,
  documentAccess: (id: string) => ["document-access", id] as const,
  queries: (scope: string, limit: number, offset: number) => ["queries", scope, limit, offset] as const,
  query: (id: string) => ["query", id] as const,
  system: ["system"] as const,
  storeInfo: ["store-info"] as const,
  documents: (params: DocumentListParams) => ["documents", params] as const,
  document: (id: string) => ["document", id] as const,
  chunks: (id: string, params: ChunkListParams) => ["chunks", id, params] as const,
  parents: (id: string, params: ParentListParams) => ["parents", id, params] as const,
  classification: (id: string) => ["classification", id] as const,
  classificationHistory: (id: string) => ["classification-history", id] as const,
  jobs: (params: JobListParams) => ["jobs", params] as const,
  job: (id: string) => ["job", id] as const,
  metrics: ["metrics"] as const,
  indexStats: (verify: boolean) => ["index-stats", verify] as const,
  clusters: (k: number, labels: number) => ["clusters", k, labels] as const,
  domains: ["taxonomy", "domains"] as const,
  templates: ["taxonomy", "templates"] as const,
  documentTypes: ["taxonomy", "document-types"] as const,
  metadataFields: ["taxonomy", "metadata-fields"] as const,
  evalDatasets: ["evaluation", "datasets"] as const,
  evaluations: (limit: number, offset: number) => ["evaluation", "runs", limit, offset] as const,
  evaluation: (id: string) => ["evaluation", "run", id] as const,
};

/** Everything that changes when documents are ingested, reindexed, retried or deleted. */
export const CONTENT_QUERY_ROOTS = ["documents", "document", "chunks", "parents", "classification",
  "classification-history", "jobs", "job", "metrics", "index-stats", "store-info", "clusters", "taxonomy", "document-access"] as const;

/** What changes when a document's classification changes. */
export const CLASSIFICATION_QUERY_ROOTS = ["documents", "document", "classification", "classification-history",
  "index-stats", "taxonomy"] as const;
