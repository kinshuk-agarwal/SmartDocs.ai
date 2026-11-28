/**
 * Friendly names for the backend's response schemas.
 *
 * Everything here is derived from `schema.d.ts`, which is generated from the FastAPI app's
 * own OpenAPI document (`npm run gen:api`). A backend test fails if the two drift apart.
 */
import type { components, operations } from "./schema";

type S = components["schemas"];

export type SystemInfo = S["SystemInfo"];
export type StoreInfo = S["StoreInfo"];
export type DocumentSummary = S["DocumentSummary"];
export type DocumentList = S["DocumentList"];
export type DocumentDetail = S["DocumentDetail"];
export type VersionOut = S["VersionOut"];
export type ChunkOut = S["ChunkOut"];
export type ChunkList = S["ChunkList"];
export type DeleteResponse = S["DeleteResponse"];
export type UploadItem = S["UploadItem"];
export type UploadResponse = S["UploadResponse"];
export type AskResponse = S["AskResponse"];
export type SourceDocument = S["SourceDocument"];
export type JobSummary = S["JobSummary"];
export type JobDetail = S["JobDetail"];
export type JobList = S["JobList"];
export type JobMetrics = S["JobMetrics"];
export type JobItemOut = S["JobItemOut"];
export type StageOut = S["StageOut"];
export type PipelineMetrics = S["PipelineMetrics"];
export type IndexStats = S["IndexStats"];
export type ServiceTopology = S["ServiceTopology"];
export type ConversationOut = S["ConversationOut"];
export type ConversationList = S["ConversationList"];
export type ConversationDetail = S["ConversationDetail"];
export type ConversationTurn = S["ConversationTurn"];
export type TopologyNode = S["TopologyNode"];
export type TopologyEdge = S["TopologyEdge"];
export type HealthStatus = TopologyNode["status"];
export type ClusterSummary = S["ClusterSummary"];
export type Cluster = S["Cluster"];
export type ErrorResponse = S["ErrorResponse"];
export type ValidationErrorItem = S["ValidationErrorItem"];
export type Viewer = S["Viewer"];
export type ChunkingConfig = S["ChunkingConfig"];
export type ParentChunkOut = S["ParentChunkOut"];
export type ParentChunkList = S["ParentChunkList"];
export type DomainRef = S["DomainRef"];
export type DocumentTypeRef = S["DocumentTypeRef"];

// Taxonomy
export type DomainOut = S["DomainOut"];
export type DomainList = S["DomainList"];
export type DomainCreate = S["DomainCreate"];
export type DomainUpdate = S["DomainUpdate"];
export type DomainTemplate = S["DomainTemplateOut"];
export type DomainTemplateList = S["DomainTemplateList"];
export type TemplateApplyResult = S["TemplateApplyResult"];
export type DocumentTypeOut = S["DocumentTypeOut"];
export type DocumentTypeList = S["DocumentTypeList"];
export type DocumentTypeCreate = S["DocumentTypeCreate"];
export type DocumentTypeUpdate = S["DocumentTypeUpdate"];
export type MetadataFieldOut = S["MetadataFieldOut"];
export type MetadataFieldList = S["MetadataFieldList"];
export type MetadataFieldCreate = S["MetadataFieldCreate"];
export type MetadataFieldUpdate = S["MetadataFieldUpdate"];
export type MetadataFieldType = MetadataFieldOut["field_type"];

// Classification
export type ClassificationOut = S["ClassificationOut"];
export type ClassificationDomain = S["ClassificationDomainOut"];
export type ClassificationUpdate = S["ClassificationUpdate"];
export type ClassificationUpdateResult = S["ClassificationUpdateResult"];
export type ClassificationHistory = S["ClassificationHistory"];
export type ClassificationEvent = S["ClassificationEvent"];
export type IndexSyncOut = S["IndexSyncOut"];
export type ClassificationStatus = ClassificationOut["status"];
export type ClassificationRole = ClassificationDomain["role"];

export type DocumentListParams = NonNullable<operations["list_documents_documents_get"]["parameters"]["query"]>;
export type JobListParams = NonNullable<operations["list_jobs_ingestion_jobs_get"]["parameters"]["query"]>;
export type ChunkListParams = NonNullable<
  operations["list_document_chunks_documents__document_id__chunks_get"]["parameters"]["query"]
>;
export type ParentListParams = NonNullable<
  operations["list_document_parents_documents__document_id__parents_get"]["parameters"]["query"]
>;

/** Status vocabularies (the backend serialises these as plain strings). */
export type DocumentStatus = NonNullable<DocumentListParams["status"]>;
export type JobStatus = NonNullable<JobListParams["status"]>;
export type VersionStatus = "pending" | "processing" | "indexed" | "failed" | "superseded" | "deleted";
export type ItemStatus = "running" | "succeeded" | "duplicate" | "failed";
export type ItemOutcome = "created" | "new_version" | "duplicate" | "reindex" | "retry";
export type StageStatus = "succeeded" | "partial" | "failed";
export const STAGE_ORDER = ["store", "parse", "chunk", "persist_chunks", "embed", "index", "verify"] as const;

/** Metadata keys the backend puts on every retrieved source (rag_pipeline.RetrievedChunk.metadata). */
export interface SourceMetadata {
  source?: string;
  original_filename?: string;
  file_type?: string;
  document_id?: string;
  document_version_id?: string;
  version_number?: number;
  chunk_id?: string;
  chunk_index?: number;
  chunk_level?: string;
  parent_chunk_id?: string;
  section_title?: string;
  start_index?: number;
  end_index?: number;
  page?: number;
  page_end?: number;
  document_type_id?: string;
  external_id?: string;
  domain_ids?: string[];
  total_pages?: number;
  row?: number;
  tenant_id?: string;
  index_version?: string;
  embedding_model?: string;
}

export function sourceMetadata(source: SourceDocument): SourceMetadata {
  return source.metadata as SourceMetadata;
}

// Authentication, members and access
export type SessionInfo = S["SessionInfo"];
export type MembershipRef = S["MembershipRef"];
export type Role = SessionInfo["role"];
export type MemberOut = S["MemberOut"];
export type ActivityMember = S["ActivityMember"];
export type ActivityMemberList = S["ActivityMemberList"];
export type ActivityEvent = S["ActivityEvent"];
export type ActivityTimeline = S["ActivityTimeline"];
export type ActivityKind = ActivityEvent["kind"];
export type MemberList = S["MemberList"];
export type MemberCreate = S["MemberCreate"];
export type MemberUpdate = S["MemberUpdate"];
export type DocumentAccessOut = S["DocumentAccessOut"];
export type DocumentAccessEntry = S["DocumentAccessEntry"];
export type DocumentPermissionIn = S["DocumentPermissionIn"];

// Query history and knowledge areas
export type QueryLogList = S["QueryLogList"];
export type QueryLogSummary = S["QueryLogSummary"];
export type QueryLogDetail = S["QueryLogDetail"];
export type KnowledgeAreas = S["KnowledgeAreas"];
export type KnowledgeAreaRef = S["KnowledgeAreaRef"];

export type EvalDatasetInfo = S["EvalDatasetInfo"];
export type EvalDatasetList = S["EvalDatasetList"];
export type EvaluationRunSummary = S["EvaluationRunSummary"];
export type EvaluationRunList = S["EvaluationRunList"];
export type EvaluationRunDetail = S["EvaluationRunDetail"];
export type EvaluationQueryOut = S["EvaluationQueryOut"];
export type ExpectedPassage = S["ExpectedPassage"];
export type RetrievedPassage = S["RetrievedPassage"];
export type MetricValue = S["MetricValue"];
