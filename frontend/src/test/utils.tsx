import { render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";

import { Providers, routes } from "@/App";
import { createQueryClient } from "@/lib/hooks";

export interface MockResponse {
  status?: number;
  body?: unknown;
}

type Handler = (url: URL, init?: RequestInit) => MockResponse | Promise<MockResponse>;

/**
 * Stub `fetch` with handlers keyed by "METHOD /path" (the `/api` prefix is stripped).
 * Unhandled requests fail the test loudly. Returns the list of requested URLs.
 */
export function mockApi(handlers: Record<string, Handler | MockResponse>) {
  const calls: { method: string; url: URL }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const path = url.pathname.replace(/^\/api/, "");
    calls.push({ method, url });
    const key = Object.keys(handlers).find((k) => {
      const [m, pattern] = k.split(" ");
      if (m !== method) return false;
      const re = new RegExp(`^${pattern.replace(/:[a-z_]+/gi, "[^/]+")}$`);
      return re.test(path);
    });
    if (!key) throw new Error(`Unmocked request: ${method} ${path}`);
    const handler = handlers[key];
    const res = typeof handler === "function" ? await handler(url, init) : handler;
    const status = res.status ?? 200;
    // 204/304 responses may not carry a body (the Response constructor rejects one).
    const noBody = status === 204 || status === 304;
    return new Response(noBody ? null : res.body === undefined ? "" : JSON.stringify(res.body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

export function renderRoute(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const client = createQueryClient();
  client.setDefaultOptions({ queries: { ...client.getDefaultOptions().queries, retry: false } });
  const utils = render(
    <Providers client={client}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { ...utils, router };
}

// --------------------------------------------------------------------------- fixtures

export const SYSTEM_INFO = {
  app_version: "0.2.0",
  tenant_id: "default",
  index_version: "v2",
  collection: "smartdocs_chunks_v2",
  embedding_provider: "huggingface",
  embedding_model: "sentence-transformers/all-MiniLM-L6-v2",
  llm_provider: "ollama",
  llm_model: "llama3",
  chunking_strategy: "recursive_character:size=1000:overlap=100",
  ingestion_mode: "inline",
  limits: {
    max_upload_bytes: 1024,
    max_files_per_request: 3,
    supported_extensions: [".csv", ".md", ".pdf", ".txt"],
    max_top_k: 8,
    default_top_k: 3,
    documents_page_max: 200,
    jobs_page_max: 500,
  },
  chunking: {
    mode: "parent_child",
    parent_tokens: 2000,
    parent_overlap_tokens: 0,
    child_tokens: 400,
    child_overlap_tokens: 50,
    flat_chunk_size: 1000,
    flat_chunk_overlap: 100,
    token_estimator: "approx_v1",
  },
  viewer: {
    actor: "admin@example.com", display_name: "Ada Admin", role: "tenant_admin", tenant_name: "Default",
    all_domains: true, permissions: [] as string[],
  },
};

export const ALL_PERMISSIONS = [
  "classify_documents", "manage_access", "manage_documents", "manage_taxonomy", "manage_taxonomy_content",
  "manage_users", "read_documents", "use_assistant", "view_all_queries", "view_analytics", "view_ingestion",
  "view_own_history",
];
export const MANAGER_PERMISSIONS = [
  "classify_documents", "manage_documents", "manage_taxonomy_content", "read_documents", "use_assistant",
  "view_ingestion", "view_own_history",
];
export const MEMBER_PERMISSIONS = ["read_documents", "use_assistant", "view_own_history"];

export function makeSession(role: "tenant_admin" | "knowledge_manager" | "member" = "tenant_admin", overrides: Record<string, unknown> = {}) {
  const permissions = role === "tenant_admin" ? ALL_PERMISSIONS : role === "knowledge_manager" ? MANAGER_PERMISSIONS : MEMBER_PERMISSIONS;
  return {
    user: { id: "u1", email: `${role}@example.com`, display_name: role === "member" ? "Mia Member" : role === "knowledge_manager" ? "Kim Manager" : "Ada Admin" },
    tenant_id: "default",
    tenant_name: "Default",
    role,
    all_domains: role === "tenant_admin",
    permissions,
    memberships: [{ tenant_id: "default", tenant_name: "Default", role }],
    expires_at: "2030-01-01T00:00:00Z",
    ...overrides,
  };
}

/** Shell handlers for a non-admin role: the session and system info both reflect it. */
export function shellAs(role: "tenant_admin" | "knowledge_manager" | "member", overrides: Record<string, unknown> = {}) {
  const session = makeSession(role, overrides);
  return {
    "GET /auth/session": { body: session },
    "GET /system/info": { body: { ...SYSTEM_INFO, viewer: { ...SYSTEM_INFO.viewer, role, permissions: session.permissions } } },
    "GET /index/stats": { body: INDEX_STATS },
  };
}

export const INDEX_STATS = {
  collection: "smartdocs_chunks_v2",
  index_version: "v2",
  embedding_model: "sentence-transformers/all-MiniLM-L6-v2",
  embedding_models: [{ model: "sentence-transformers/all-MiniLM-L6-v2", dimensions: 384, vectors: 12 }],
  documents_by_status: { indexed: 2, failed: 1 },
  sql_chunks: 12,
  sql_index_records_by_status: { indexed: 12 },
  sql_indexed_vectors: 12,
  served_vectors: 12,
  chroma_vectors: 12,
  consistent: true,
};

export function makeDoc(overrides: Record<string, unknown> = {}) {
  return {
    id: "doc1",
    tenant_id: "default",
    filename: "policy.txt",
    file_type: "txt",
    status: "indexed",
    current_version_id: "ver1",
    latest_version_number: 1,
    created_at: "2026-11-20T10:00:00Z",
    updated_at: "2026-11-20T10:00:00Z",
    deleted_at: null,
    chunk_count: 4,
    indexed_chunk_count: 4,
    classification_status: "unclassified",
    document_type_id: null,
    external_id: null,
    domains: [],
    document_type: null,
    ...overrides,
  };
}

export function makeDomain(overrides: Record<string, unknown> = {}) {
  return {
    id: "dom-arch",
    key: "architectural",
    name: "Architectural",
    description: "How systems are designed.",
    aliases: ["architecture"],
    parent_id: null,
    enabled: true,
    effective_enabled: true,
    position: 0,
    depth: 1,
    path: ["Architectural"],
    template_key: "architectural",
    external_id: null,
    document_count: 0,
    subdomain_count: 0,
    created_at: "2026-11-20T10:00:00Z",
    updated_at: "2026-11-20T10:00:00Z",
    ...overrides,
  };
}

export const DOMAINS = [
  makeDomain({ subdomain_count: 1, document_count: 2 }),
  makeDomain({ id: "dom-apis", key: "architectural.apis_and_integrations", name: "APIs and integrations", parent_id: "dom-arch", depth: 2, path: ["Architectural", "APIs and integrations"], aliases: ["api"], position: 0 }),
  makeDomain({ id: "dom-sec", key: "security_and_compliance", name: "Security & Compliance", aliases: ["security", "compliance"], position: 1, template_key: "security_and_compliance" }),
  makeDomain({ id: "dom-old", key: "legacy", name: "Legacy", aliases: [], enabled: false, effective_enabled: false, position: 2, template_key: null }),
];

export const DOCUMENT_TYPES = [
  { id: "type-runbook", key: "runbook", name: "Runbook", description: null, aliases: [], enabled: true, position: 0, template_key: "runbook", external_id: null, document_count: 0, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" },
];

export const METADATA_FIELDS = [
  { id: "f-owner", key: "owner", label: "Owner", description: null, field_type: "string", options: null, enabled: true, position: 0, document_count: 0, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" },
  { id: "f-tier", key: "criticality", label: "Criticality", description: null, field_type: "enum", options: ["low", "high"], enabled: true, position: 1, document_count: 0, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" },
];

/** Taxonomy reads used by the document library and the classification editor. */
export const TAXONOMY = {
  "GET /taxonomy/domains": { body: { domains: DOMAINS, max_depth: 5 } },
  "GET /taxonomy/document-types": { body: { document_types: DOCUMENT_TYPES } },
  "GET /taxonomy/metadata-fields": { body: { fields: METADATA_FIELDS } },
};

/** Handlers every page needs (shell: workspace pill, index health card). */
/** Handlers every page needs, signed in as a tenant admin. */
export const SHELL = {
  "GET /auth/session": { body: makeSession("tenant_admin") },
  "GET /system/info": { body: { ...SYSTEM_INFO, viewer: { ...SYSTEM_INFO.viewer, permissions: ALL_PERMISSIONS } } },
  "GET /index/stats": { body: INDEX_STATS },
  "GET /conversations": { body: { conversations: [], total: 0, limit: 100, offset: 0 } },
};
