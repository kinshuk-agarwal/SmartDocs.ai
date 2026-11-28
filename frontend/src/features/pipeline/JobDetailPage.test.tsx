import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockApi, renderRoute, SHELL } from "@/test/utils";

const metrics = {
  documents_received: 2, documents_processed: 1, documents_duplicate: 0, documents_failed: 1,
  pages_processed: 0, text_chars_extracted: 1907, chunks_generated: 8, chunks_accepted: 8, chunks_rejected: 0,
  chunks_persisted: 8, embedding_attempts: 8, embedding_successes: 8, embedding_failures: 0,
  vectors_written: 8, vectors_verified: 8, embedding_model: "sentence-transformers/all-MiniLM-L6-v2",
  embedding_dimensions: 384, index_version: "v2", collection_name: "smartdocs_chunks_v2", duration_ms: 1700, retry_count: 0,
};
const stage = (id: string, item: string, name: string, status: string, error: string | null = null) => ({
  id, job_item_id: item, document_version_id: "v", stage: name, status, attempts: 1, input_count: 1, output_count: status === "failed" ? null : 1,
  failed_count: null, started_at: "2026-11-20T10:00:00Z", finished_at: "2026-11-20T10:00:01Z", duration_ms: 12, error, details: null,
});
const JOB = {
  id: "job1234567890", job_type: "upload", status: "partially_failed", parent_job_id: null, retry_count: 0, error: null,
  created_at: "2026-11-20T10:00:00Z", started_at: "2026-11-20T10:00:00Z", finished_at: "2026-11-20T10:00:02Z", duration_ms: 1700,
  metrics,
  items: [
    { id: "i1", position: 0, filename: "good.txt", document_id: "d1", document_version_id: "v1", status: "succeeded", outcome: "created", error_code: null, error: null, finished_at: null },
    { id: "i2", position: 1, filename: "scan.pdf", document_id: "d2", document_version_id: "v2", status: "failed", outcome: "created", error_code: "parse_failed", error: "Could not read scan.pdf: the file appears to be corrupt", finished_at: null },
  ],
  stages: [
    ...["store", "parse", "chunk", "persist_chunks", "embed", "index", "verify"].map((s, n) => stage(`s${n}`, "i1", s, "succeeded")),
    stage("f1", "i2", "store", "succeeded"),
    stage("f2", "i2", "parse", "failed", "Could not read scan.pdf: the file appears to be corrupt"),
  ],
};

describe("Job detail while the worker has it", () => {
  const live = (overrides: Record<string, unknown>) => ({
    ...JOB, status: "running", finished_at: null, duration_ms: null, attempts: 1, max_attempts: 3, next_attempt_at: null,
    items: [{ ...JOB.items[0], status: "running", current_stage: "embed" }], stages: [stage("s0", "i1", "store", "succeeded")],
    ...overrides,
  });

  it("shows the running stage and the attempt, refreshing until the job finishes", async () => {
    let calls = 0;
    mockApi({ ...SHELL, "GET /ingestion/jobs/:id": () => ({ body: ++calls < 2 ? live({}) : { ...JOB, attempts: 1, max_attempts: 3 } }) });
    renderRoute("/pipeline/jobs/job1234567890");
    expect(await screen.findByText("Processing \u00b7 attempt 1 of 3")).toBeInTheDocument();
    expect(screen.getByText("Now: Embed\u2026")).toBeInTheDocument();
    // Polled again automatically: the finished state replaces the live banner.
    expect(await screen.findByText("Partially failed", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByText(/Processing \u00b7 attempt/)).not.toBeInTheDocument();
  });

  it("explains a queued job: waiting for a worker, or an automatic retry", async () => {
    mockApi({ ...SHELL, "GET /ingestion/jobs/:id": { body: live({ status: "queued", attempts: 0, items: [{ ...JOB.items[0], status: "queued" }] }) } });
    renderRoute("/pipeline/jobs/job1234567890");
    expect(await screen.findByText(/Waiting for the ingestion worker/)).toHaveTextContent("python -m smartdocs_ai.worker");
  });

  it("shows when an automatic retry will run", async () => {
    mockApi({ ...SHELL, "GET /ingestion/jobs/:id": { body: live({ status: "queued", attempts: 1, next_attempt_at: "2026-11-20T10:05:00Z", error: "Attempt 1 of 3 failed for 1 file(s); retrying automatically" }) } });
    renderRoute("/pipeline/jobs/job1234567890");
    expect(await screen.findByText("Automatic retry scheduled")).toBeInTheDocument();
    expect(screen.getByText(/Attempt 2 of 3 starts after/)).toBeInTheDocument();
  });
});

describe("Job detail", () => {
  it("shows recorded counters, per-file stages and errors", async () => {
    mockApi({ ...SHELL, "GET /ingestion/jobs/:id": { body: JOB } });
    renderRoute("/pipeline/jobs/job1234567890");
    expect(await screen.findByRole("heading", { name: "Upload job" })).toBeInTheDocument();
    expect(screen.getByText("Characters").nextSibling).toHaveTextContent("1,907");
    expect(screen.getAllByText("Failed").length).toBeGreaterThan(0);

    const rails = screen.getAllByRole("list", { name: "Pipeline stages" });
    expect(within(rails[0]).getAllByText("Succeeded", { selector: ".sr-only" })).toHaveLength(7);
    expect(within(rails[1]).getByText("Failed", { selector: ".sr-only" })).toBeInTheDocument();
    expect(within(rails[1]).getAllByText("not run", { selector: ".sr-only" })).toHaveLength(5);
    expect(screen.getByText("parse_failed")).toBeInTheDocument();
  });

  it("retries failed jobs and moves to the new job", async () => {
    const calls = mockApi({
      ...SHELL,
      "GET /ingestion/jobs/:id": (url) => ({ body: url.pathname.endsWith("job1234567890") ? JOB : { ...JOB, id: "retry999", job_type: "retry", status: "succeeded", parent_job_id: "job1234567890" } }),
      "POST /ingestion/jobs/:id/retry": { body: { ...JOB, id: "retry999", job_type: "retry", status: "succeeded", parent_job_id: "job1234567890" } },
    });
    const { router } = renderRoute("/pipeline/jobs/job1234567890");
    await userEvent.click(await screen.findByRole("button", { name: /Retry failed items/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/pipeline/jobs/retry999"));
    expect(calls.some((c) => c.method === "POST" && c.url.pathname.endsWith("/retry"))).toBe(true);
    expect(await screen.findByRole("heading", { name: "Retry job" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Retry failed items/ })).toBeNull();
  });

  it("explains why a retry was refused", async () => {
    mockApi({
      ...SHELL,
      "GET /ingestion/jobs/:id": { body: JOB },
      "POST /ingestion/jobs/:id/retry": { status: 409, body: { detail: "Job job1234567890 has no retryable items", code: "conflict", skipped: ["scan.pdf"] } },
    });
    renderRoute("/pipeline/jobs/job1234567890");
    await userEvent.click(await screen.findByRole("button", { name: /Retry failed items/ }));
    expect(await screen.findByText(/has no retryable items/)).toBeInTheDocument();
    expect(screen.getByText(/Not retryable: scan.pdf/)).toBeInTheDocument();
  });

  it("shows a not-found state for unknown jobs", async () => {
    mockApi({ ...SHELL, "GET /ingestion/jobs/:id": { status: 404, body: { detail: "Ingestion job nope not found", code: "not_found" } } });
    renderRoute("/pipeline/jobs/nope");
    expect(await screen.findByText("This job doesn't exist in this workspace")).toBeInTheDocument();
  });
});
