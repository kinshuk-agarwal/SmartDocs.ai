import { keepPreviousData, QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as React from "react";

import { ApiError } from "./api/client";
import { api, CLASSIFICATION_QUERY_ROOTS, CONTENT_QUERY_ROOTS, qk } from "./api/endpoints";
import { ACTIVE_JOB_STATUSES } from "./status";
import type {
  ChunkListParams, ClassificationUpdate, DocumentListParams, JobListParams, ParentListParams,
} from "./api/types";

export function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 15_000,
        // Retry only transient failures; a 404 or 422 will not fix itself.
        retry: (count, error) => error instanceof ApiError && (error.isNetworkError || error.status >= 500) && count < 1,
        refetchOnWindowFocus: true,
      },
      mutations: { retry: false },
    },
  });
}

export function useSystemInfo() {
  return useQuery({ queryKey: qk.system, queryFn: ({ signal }) => api.systemInfo(signal), staleTime: 5 * 60_000 });
}

export function useDocuments(params: DocumentListParams) {
  return useQuery({
    queryKey: qk.documents(params),
    queryFn: ({ signal }) => api.listDocuments(params, signal),
    placeholderData: keepPreviousData,
  });
}

export function useDocument(id: string) {
  return useQuery({ queryKey: qk.document(id), queryFn: ({ signal }) => api.getDocument(id, signal) });
}

export function useChunks(id: string, params: ChunkListParams, enabled = true) {
  return useQuery({
    queryKey: qk.chunks(id, params),
    queryFn: ({ signal }) => api.listChunks(id, params, signal),
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useJobs(params: JobListParams) {
  return useQuery({ queryKey: qk.jobs(params), queryFn: ({ signal }) => api.listJobs(params, signal), placeholderData: keepPreviousData });
}

/** One job. While it is queued or running it is re-fetched every 1.5 s, so progress shows live. */
export function useJob(id: string) {
  return useQuery({
    queryKey: qk.job(id),
    queryFn: ({ signal }) => api.getJob(id, signal),
    refetchInterval: (query) => (query.state.data && ACTIVE_JOB_STATUSES.has(query.state.data.status) ? 1500 : false),
  });
}

export function useMetrics() {
  return useQuery({ queryKey: qk.metrics, queryFn: ({ signal }) => api.metrics(signal) });
}

export function useIndexStats(verify = false, enabled = true) {
  // Tenant-level statistics are only for viewers allowed to see analytics.
  const allowed = useViewer().canViewAnalytics;
  enabled = enabled && allowed;
  return useQuery({
    queryKey: qk.indexStats(verify),
    queryFn: ({ signal }) => api.indexStats(verify, signal),
    enabled,
    staleTime: verify ? 0 : 15_000,
  });
}

/** Live service topology; refreshes itself at the interval the server suggests (15 s). */
export function useTopology() {
  const allowed = useViewer().canViewAnalytics;
  return useQuery({
    queryKey: qk.topology,
    queryFn: ({ signal }) => api.systemTopology(signal),
    enabled: allowed,
    staleTime: 0,
    refetchInterval: (query) => (query.state.data?.refresh_seconds ?? 15) * 1000,
    refetchIntervalInBackground: false,
  });
}

export function useClusters(k: number, labels: number) {
  return useQuery({ queryKey: qk.clusters(k, labels), queryFn: ({ signal }) => api.clusters(k, labels, signal) });
}

/** Invalidate everything derived from documents/jobs after a write. */
export function useInvalidateContent() {
  const client = useQueryClient();
  return React.useCallback(
    () => Promise.all(CONTENT_QUERY_ROOTS.map((root) => client.invalidateQueries({ queryKey: [root] }))),
    [client],
  );
}

export function useReindexDocument() {
  const invalidate = useInvalidateContent();
  return useMutation({ mutationFn: (id: string) => api.reindexDocument(id), onSettled: invalidate });
}

export function useDeleteDocument() {
  const invalidate = useInvalidateContent();
  return useMutation({ mutationFn: (id: string) => api.deleteDocument(id), onSettled: invalidate });
}

export function useRetryJob() {
  const invalidate = useInvalidateContent();
  return useMutation({ mutationFn: (id: string) => api.retryJob(id), onSettled: invalidate });
}

export function useEvalDatasets() {
  return useQuery({ queryKey: qk.evalDatasets, queryFn: ({ signal }) => api.evalDatasets(signal) });
}

export function useEvaluations(limit: number, offset: number) {
  return useQuery({
    queryKey: qk.evaluations(limit, offset),
    queryFn: ({ signal }) => api.listEvaluations(limit, offset, signal),
    placeholderData: keepPreviousData,
  });
}

export function useEvaluation(id: string | null) {
  return useQuery({
    queryKey: qk.evaluation(id ?? ""),
    queryFn: ({ signal }) => api.getEvaluation(id!, signal),
    enabled: !!id,
  });
}

/** Runs a dataset synchronously; the result is the finished run. A failed run is stored too. */
export function useRunEvaluation() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ dataset, allowUnverified }: { dataset: string; allowUnverified: boolean }) =>
      api.runEvaluation(dataset, allowUnverified),
    onSuccess: (run) => client.setQueryData(qk.evaluation(run.id), run),
    onSettled: () => client.invalidateQueries({ queryKey: ["evaluation", "runs"] }),
  });
}

/** The signed-in session (user, active workspace, role, permissions). 401 => not signed in. */
export function useSession() {
  return useQuery({
    queryKey: qk.session,
    queryFn: ({ signal }) => api.session(signal),
    staleTime: 60_000,
    retry: false,
    refetchOnWindowFocus: true,
  });
}

export type PermissionName =
  | "use_assistant" | "read_documents" | "view_own_history" | "manage_documents" | "classify_documents"
  | "view_ingestion" | "manage_taxonomy_content" | "view_analytics" | "manage_taxonomy" | "manage_users"
  | "manage_access" | "view_all_queries";

/** What the signed-in user may do. Unknown until the session has loaded: nothing is allowed. */
export function useViewer() {
  const session = useSession();
  const data = session.data;
  const permissions = React.useMemo(() => new Set<string>(data?.permissions ?? []), [data]);
  const can = React.useCallback((p: PermissionName) => permissions.has(p), [permissions]);
  const isAdmin = data?.role === "tenant_admin";
  /** Reindex / replace / delete: only the uploader and tenant admins. */
  const canChangeDocument = React.useCallback(
    (doc: { owner_user_id?: string | null }) =>
      permissions.has("manage_documents") && (isAdmin || doc.owner_user_id === data?.user.id),
    [permissions, isAdmin, data],
  );
  return {
    session: data,
    loading: session.isLoading,
    can,
    canManageTaxonomy: permissions.has("manage_taxonomy"),
    canEditTaxonomyContent: permissions.has("manage_taxonomy_content"),
    canClassify: permissions.has("classify_documents"),
    canManageDocuments: permissions.has("manage_documents"),
    canManageAccess: permissions.has("manage_access"),
    canViewAnalytics: permissions.has("view_analytics"),
    canChangeDocument,
  };
}

export function useMembers(enabled = true) {
  return useQuery({ queryKey: qk.members, queryFn: ({ signal }) => api.listMembers(signal), enabled });
}

export function useDocumentAccess(id: string, enabled = true) {
  return useQuery({ queryKey: qk.documentAccess(id), queryFn: ({ signal }) => api.documentAccess(id, signal), enabled });
}

export function useQueryHistory(scope: "mine" | "all", limit: number, offset: number) {
  return useQuery({
    queryKey: qk.queries(scope, limit, offset),
    queryFn: ({ signal }) => api.listQueries(scope, limit, offset, signal),
    placeholderData: keepPreviousData,
  });
}

export function useQueryDetail(id: string | null) {
  return useQuery({ queryKey: qk.query(id ?? ""), queryFn: ({ signal }) => api.getQuery(id!, signal), enabled: !!id });
}

/** Writes to members and access rules; these change what everyone can see. */
export function useAdminMutation<TArgs, TResult>(fn: (args: TArgs) => Promise<TResult>) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => Promise.all(["members", "document-access", "documents", "document", "session"]
      .map((root) => client.invalidateQueries({ queryKey: [root] }))),
  });
}

export function useParents(id: string, params: ParentListParams, enabled = true) {
  return useQuery({
    queryKey: qk.parents(id, params),
    queryFn: ({ signal }) => api.listParents(id, params, signal),
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useClassification(id: string, enabled = true) {
  return useQuery({ queryKey: qk.classification(id), queryFn: ({ signal }) => api.getClassification(id, signal), enabled });
}

export function useClassificationHistory(id: string, enabled = true) {
  return useQuery({
    queryKey: qk.classificationHistory(id),
    queryFn: ({ signal }) => api.classificationHistory(id, signal),
    enabled,
  });
}

function useInvalidateRoots(roots: readonly string[]) {
  const client = useQueryClient();
  return React.useCallback(
    () => Promise.all(roots.map((root) => client.invalidateQueries({ queryKey: [root] }))),
    [client, roots],
  );
}

export function useUpdateClassification(id: string) {
  const invalidate = useInvalidateRoots(CLASSIFICATION_QUERY_ROOTS);
  return useMutation({ mutationFn: (body: ClassificationUpdate) => api.updateClassification(id, body), onSettled: invalidate });
}

export function useSyncClassification(id: string) {
  const invalidate = useInvalidateRoots(CLASSIFICATION_QUERY_ROOTS);
  return useMutation({ mutationFn: () => api.syncClassification(id), onSettled: invalidate });
}

export function useDomains() {
  return useQuery({ queryKey: qk.domains, queryFn: ({ signal }) => api.listDomains(signal), staleTime: 60_000 });
}

export function useTemplates(enabled = true) {
  return useQuery({ queryKey: qk.templates, queryFn: ({ signal }) => api.listTemplates(signal), enabled });
}

export function useDocumentTypes() {
  return useQuery({ queryKey: qk.documentTypes, queryFn: ({ signal }) => api.listDocumentTypes(signal), staleTime: 60_000 });
}

export function useMetadataFields() {
  return useQuery({ queryKey: qk.metadataFields, queryFn: ({ signal }) => api.listMetadataFields(signal), staleTime: 60_000 });
}

/**
 * A taxonomy write. Taxonomy changes show up in document lists (domain and type names) as well,
 * so both families are refreshed afterwards.
 */
export function useTaxonomyMutation<TArgs, TResult>(fn: (args: TArgs) => Promise<TResult>) {
  const invalidate = useInvalidateRoots(["taxonomy", "documents", "document", "classification"]);
  return useMutation({ mutationFn: fn, onSettled: invalidate });
}

export function useDebouncedValue<T>(value: T, delay = 300): T {
  const [debounced, setDebounced] = React.useState(value);
  React.useEffect(() => {
    const t = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(t);
  }, [value, delay]);
  return debounced;
}
