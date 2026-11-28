import type { UploadItem, UploadResponse, ValidationErrorItem } from "./types";

/** Base URL of the FastAPI backend. In dev/preview Vite proxies `/api` to it. */
export const API_BASE = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "/api").replace(/\/+$/, "");

/**
 * Every failed request becomes an ApiError mirroring the backend's `{detail, code, ...context}`.
 * `status` is 0 when the server could not be reached at all.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  /** Present for 422 validation failures. */
  readonly fieldErrors: ValidationErrorItem[];
  /** Extra context fields from the error body, e.g. `job_id`, `document_id`, `documents`. */
  readonly context: Record<string, unknown>;

  constructor(status: number, code: string, detail: string, context: Record<string, unknown> = {},
    fieldErrors: ValidationErrorItem[] = []) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.context = context;
    this.fieldErrors = fieldErrors;
  }

  get isNetworkError() {
    return this.status === 0;
  }

  get isServerError() {
    return this.status >= 500;
  }

  /** Job created by a request that failed as a whole (e.g. every uploaded file failed). */
  get jobId(): string | undefined {
    return typeof this.context.job_id === "string" ? this.context.job_id : undefined;
  }

  /** Per-file results attached to a failed upload. */
  get uploadItems(): UploadItem[] | undefined {
    return Array.isArray(this.context.documents) ? (this.context.documents as UploadItem[]) : undefined;
  }
}

/** Sent with every request. The API refuses state changes without it (CSRF protection). */
export const CLIENT_HEADER = { "X-SmartDocs-Client": "web" } as const;

/** Fired on any 401 so the app can return to the sign-in screen. */
export const UNAUTHORIZED_EVENT = "smartdocs:unauthorized";

function notifyUnauthorized(status: number, url: string) {
  if (status === 401 && !url.includes("/auth/")) window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
}

export const NETWORK_ERROR_MESSAGE =
  "Can't reach the SmartDocs API. Check that the backend is running and try again.";

/** Turn a non-2xx response body into an ApiError. Tolerates non-JSON bodies (e.g. a proxy error page). */
export function errorFromBody(status: number, bodyText: string): ApiError {
  let body: unknown = undefined;
  try {
    body = bodyText ? JSON.parse(bodyText) : undefined;
  } catch {
    body = undefined;
  }
  if (body && typeof body === "object" && !Array.isArray(body)) {
    const { detail, code, errors, ...context } = body as Record<string, unknown>;
    const fieldErrors = Array.isArray(errors) ? (errors as ValidationErrorItem[]) : [];
    if (typeof detail === "string") {
      return new ApiError(status, typeof code === "string" ? code : fallbackCode(status), detail, context, fieldErrors);
    }
    // Pre-hardening FastAPI shape ({"detail": [...]}) - keep it readable if a proxy/old server sends it.
    if (Array.isArray(detail)) {
      const items = detail as ValidationErrorItem[];
      return new ApiError(status, "validation_error", describeFieldErrors(items), context, items);
    }
  }
  if (status === 502 || status === 503 || status === 504) {
    return new ApiError(status, "network_error", NETWORK_ERROR_MESSAGE);
  }
  return new ApiError(status, fallbackCode(status), `Request failed with status ${status}`);
}

function fallbackCode(status: number) {
  if (status === 404) return "not_found";
  if (status === 422) return "validation_error";
  if (status >= 500) return "internal_error";
  return "http_error";
}

export function describeFieldErrors(errors: ValidationErrorItem[]): string {
  if (!errors.length) return "Invalid request";
  return errors
    .map((e) => {
      const field = e.loc.filter((p) => p !== "query" && p !== "body" && p !== "path").join(".");
      return field ? `${field}: ${e.msg}` : e.msg;
    })
    .join("; ");
}

export type QueryScalar = string | number | boolean | null | undefined;
/** An array is sent as a repeated parameter: `{ id: ["a", "b"] }` → `?id=a&id=b`. */
export type QueryValue = QueryScalar | readonly QueryScalar[];

export function buildUrl(path: string, query?: Record<string, QueryValue>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    for (const v of Array.isArray(value) ? value : [value]) {
      if (v === undefined || v === null || v === "") continue;
      params.append(key, String(v));
    }
  }
  const qs = params.toString();
  return `${API_BASE}${path}${qs ? `?${qs}` : ""}`;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  query?: Record<string, QueryValue>;
  /** Sent as JSON. */
  body?: unknown;
  signal?: AbortSignal;
}

export async function request<T>(path: string, { method = "GET", query, body, signal }: RequestOptions = {}): Promise<T> {
  let response: Response;
  const headers: Record<string, string> = { Accept: "application/json", ...CLIENT_HEADER };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    response = await fetch(buildUrl(path, query), {
      method, signal, headers, credentials: "same-origin", body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    if ((err as Error)?.name === "AbortError") throw err;
    throw new ApiError(0, "network_error", NETWORK_ERROR_MESSAGE);
  }
  const text = await response.text();
  if (!response.ok) {
    notifyUnauthorized(response.status, path);
    throw errorFromBody(response.status, text);
  }
  if (response.status === 204 || text === "") return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(response.status, "invalid_response", "The server returned an unreadable response.");
  }
}

// --------------------------------------------------------------------------- uploads

export type UploadPhase = "uploading" | "processing";

export interface UploadProgress {
  phase: UploadPhase;
  /** Bytes sent so far / total (only while uploading). */
  loaded: number;
  total: number;
}

/**
 * Interpret the final `/add_docs` response.
 * - 200: every file succeeded, was a duplicate, or some failed (`failed` lists them).
 * - 400/502 with `job_id` + `documents`: every file failed; the job and per-file results exist.
 * - other errors: the request was rejected before any job was created (bad type, too large, ...).
 */
export function interpretUploadResponse(status: number, bodyText: string): UploadResponse {
  if (status >= 200 && status < 300) {
    try {
      return JSON.parse(bodyText) as UploadResponse;
    } catch {
      throw new ApiError(status, "invalid_response", "The server returned an unreadable response.");
    }
  }
  throw status === 0 ? new ApiError(0, "network_error", NETWORK_ERROR_MESSAGE) : errorFromBody(status, bodyText);
}

/**
 * Upload files with real byte-level progress (XHR exposes upload progress; fetch does not).
 * The server stores the files and queues them (worker mode) or indexes them before answering
 * (inline mode); either way the response carries the job, whose progress can be polled.
 */
/** The uploader's knowledge scope for new documents; omit (or null) to upload unclassified. */
export interface UploadScope {
  primaryDomainId: string;
  subdomainId?: string | null;
}

export function uploadDocuments(files: File[], onProgress?: (p: UploadProgress) => void,
  signal?: AbortSignal, scope?: UploadScope | null, temporary = false): Promise<UploadResponse> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    for (const file of files) form.append("files", file, file.name);
    if (scope) {
      form.append("primary_domain_id", scope.primaryDomainId);
      if (scope.subdomainId) form.append("subdomain_id", scope.subdomainId);
    }
    if (temporary) form.append("temporary", "true");
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/add_docs`);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader("X-SmartDocs-Client", CLIENT_HEADER["X-SmartDocs-Client"]);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.({ phase: "uploading", loaded: e.loaded, total: e.total });
    };
    xhr.upload.onload = () => onProgress?.({ phase: "processing", loaded: 1, total: 1 });
    xhr.onload = () => {
      notifyUnauthorized(xhr.status, "/add_docs");
      try {
        resolve(interpretUploadResponse(xhr.status, xhr.responseText));
      } catch (err) {
        reject(err);
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "network_error", NETWORK_ERROR_MESSAGE));
    xhr.onabort = () => reject(new DOMException("Upload cancelled", "AbortError"));
    signal?.addEventListener("abort", () => xhr.abort(), { once: true });
    xhr.send(form);
  });
}
