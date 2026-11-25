import { describe, expect, it, vi } from "vitest";

import { ApiError, buildUrl, describeFieldErrors, errorFromBody, interpretUploadResponse, request } from "./client";

describe("errorFromBody", () => {
  it("maps the backend {detail, code, ...context} shape", () => {
    const err = errorFromBody(409, JSON.stringify({ detail: "Job x is succeeded", code: "conflict", job_id: "j1" }));
    expect(err).toBeInstanceOf(ApiError);
    expect([err.status, err.code, err.detail]).toEqual([409, "conflict", "Job x is succeeded"]);
    expect(err.jobId).toBe("j1");
  });

  it("keeps 422 field errors", () => {
    const body = {
      detail: "Invalid request: query.limit: Input should be greater than or equal to 1",
      code: "validation_error",
      errors: [{ loc: ["query", "limit"], msg: "Input should be greater than or equal to 1", type: "greater_than_equal" }],
    };
    const err = errorFromBody(422, JSON.stringify(body));
    expect(err.code).toBe("validation_error");
    expect(err.fieldErrors).toHaveLength(1);
    expect(describeFieldErrors(err.fieldErrors)).toBe("limit: Input should be greater than or equal to 1");
  });

  it("understands the pre-hardening FastAPI list shape", () => {
    const err = errorFromBody(422, JSON.stringify({ detail: [{ loc: ["query", "k"], msg: "bad", type: "x" }] }));
    expect([err.code, err.detail]).toEqual(["validation_error", "k: bad"]);
  });

  it("never surfaces raw non-JSON bodies (proxy pages, stack traces)", () => {
    const err = errorFromBody(500, "<html>Traceback (most recent call last) C:\\secret\\path</html>");
    expect(err.detail).toBe("Request failed with status 500");
    expect(err.detail).not.toContain("secret");
    expect(errorFromBody(502, "Bad gateway").code).toBe("network_error");
  });

  it("exposes per-file results attached to an all-failed upload", () => {
    const err = errorFromBody(400, JSON.stringify({
      detail: "Could not read a.pdf", code: "parse_failed", job_id: "j9",
      documents: [{ filename: "a.pdf", status: "failed", outcome: "created", document_id: "d", document_version_id: "v", error: "x", error_code: "parse_failed" }],
    }));
    expect(err.uploadItems?.[0].filename).toBe("a.pdf");
    expect(err.jobId).toBe("j9");
  });
});

describe("buildUrl", () => {
  it("drops empty values and encodes the rest", () => {
    expect(buildUrl("/documents", { limit: 25, offset: 0, q: "a b&c", status: undefined, include_deleted: null }))
      .toBe("/api/documents?limit=25&offset=0&q=a+b%26c");
  });

  it("sends arrays as repeated parameters", () => {
    expect(buildUrl("/ask", { query: "q", document_id: ["a", "", "b"] })).toBe("/api/ask?query=q&document_id=a&document_id=b");
    expect(buildUrl("/ask", { query: "q", document_id: [] })).toBe("/api/ask?query=q");
  });
});

describe("request", () => {
  it("turns a connection failure into a network ApiError", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    }));
    const err = (await request("/system/info").catch((e) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.isNetworkError).toBe(true);
    expect(err.code).toBe("network_error");
  });

  it("parses JSON success bodies", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ vectors: 3 }), { status: 200 })));
    await expect(request("/store_info")).resolves.toEqual({ vectors: 3 });
  });
});

describe("interpretUploadResponse", () => {
  it("returns partial-failure responses as data, not errors", () => {
    const body = { uploaded: ["a.txt"], failed: ["b.pdf"], job_id: "j", job_status: "partially_failed", documents: [] };
    expect(interpretUploadResponse(200, JSON.stringify(body)).job_status).toBe("partially_failed");
  });

  it("raises request-level rejections (nothing stored)", () => {
    const err = (() => {
      try {
        interpretUploadResponse(413, JSON.stringify({ detail: "File too large", code: "file_too_large" }));
      } catch (e) {
        return e as ApiError;
      }
    })();
    expect(err?.code).toBe("file_too_large");
    expect(err?.uploadItems).toBeUndefined();
  });
});
