import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { Providers } from "@/App";
import { createQueryClient } from "@/lib/hooks";
import { mockApi, SHELL, TAXONOMY } from "@/test/utils";
import { UploadDialog, UploadResults } from "./UploadDialog";

/** Uploads use XMLHttpRequest (for byte progress): capture the form and answer like the API. */
function stubUploadXhr(respond: (form: FormData) => { status: number; body: unknown }) {
  const sent: FormData[] = [];
  class FakeXhr {
    status = 0;
    responseText = "";
    upload: { onprogress?: unknown; onload?: () => void } = {};
    onload?: () => void;
    onerror?: () => void;
    onabort?: () => void;
    open() {}
    setRequestHeader() {}
    abort() {}
    send(form: FormData) {
      sent.push(form);
      const { status, body } = respond(form);
      setTimeout(() => {
        this.upload.onload?.();
        this.status = status;
        this.responseText = JSON.stringify(body);
        this.onload?.();
      }, 0);
    }
  }
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  return sent;
}

const ITEM = { filename: "ok.txt", outcome: "created", status: "succeeded", document_id: "d1", document_version_id: "v1", version_number: 1, error: null, error_code: null };
const UNCLASSIFIED = "Unclassified \u2014 I'm not sure";

async function pickFile() {
  const input = await screen.findByTestId("upload-input");
  await screen.findByText(/up to 1.0 KB each/);
  await userEvent.upload(input, [new File(["hello"], "ok.txt")], { applyAccept: false });
}

async function choose(label: string, option: string) {
  await userEvent.click(screen.getByRole("combobox", { name: label }));
  await userEvent.click(await screen.findByRole("option", { name: option }));
}

function renderDialog() {
  return render(
    <Providers client={createQueryClient()}>
      <MemoryRouter><UploadDialog open onOpenChange={() => {}} /></MemoryRouter>
    </Providers>,
  );
}

describe("UploadDialog", () => {
  it("blocks files the server would reject, before anything is sent", async () => {
    const calls = mockApi({ ...SHELL, ...TAXONOMY });
    renderDialog();
    const input = await screen.findByTestId("upload-input");
    await screen.findByText(/up to 1.0 KB each/);
    await userEvent.upload(input, [
      new File(["hello"], "ok.txt"),
      new File(["MZ"], "tool.exe"),
      new File(["x".repeat(2048)], "huge.pdf"),
    ], { applyAccept: false });
    const list = screen.getByRole("list", { name: "Selected files" });
    expect(within(list).getByText(/Unsupported type \(.exe\)/)).toBeInTheDocument();
    expect(within(list).getByText(/Larger than the 1.0 KB limit/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Upload and index/ })).toBeDisabled();
    expect(calls.some((c) => c.url.pathname.endsWith("/add_docs"))).toBe(false);

    await userEvent.click(screen.getByRole("button", { name: "Remove tool.exe" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove huge.pdf" }));
    // Valid files, but no scope decision yet: the uploader must pick a domain or "Unclassified".
    expect(screen.getByRole("button", { name: /Upload and index/ })).toBeDisabled();
    expect(screen.getByRole("note")).toHaveTextContent(/Choose the knowledge domain/);
    await choose("Primary knowledge domain", UNCLASSIFIED);
    expect(screen.getByRole("button", { name: /Upload and index/ })).toBeEnabled();
  });

  it("offers the tenant's own domains, then the chosen domain's subdomains, and sends both", async () => {
    mockApi({ ...SHELL, ...TAXONOMY });
    const sent = stubUploadXhr(() => ({ status: 200, body: {
      uploaded: ["ok.txt"], failed: [], job_id: "job1", job_status: "succeeded", scope_domain_id: "dom-apis",
      documents: [{ ...ITEM, classification: "applied" }],
    } }));
    renderDialog();
    await pickFile();
    await userEvent.click(await screen.findByRole("combobox", { name: "Primary knowledge domain" }));
    const options = (await screen.findAllByRole("option")).map((o) => o.textContent);
    // Top-level, enabled domains from the API (no subdomains, no disabled "Legacy"), plus "Unclassified".
    expect(options).toEqual(["Choose a knowledge domain\u2026", UNCLASSIFIED, "Architectural", "Security & Compliance"]);
    await userEvent.click(screen.getByRole("option", { name: "Architectural" }));
    await choose("Subdomain (optional)", "APIs and integrations");
    await userEvent.click(screen.getByRole("button", { name: /Upload and index/ }));

    await screen.findByText("Classified under Architectural \u203a APIs and integrations");
    expect(sent[0].get("primary_domain_id")).toBe("dom-arch");
    expect(sent[0].get("subdomain_id")).toBe("dom-apis");
  });

  it("uploads unclassified when the uploader says they are not sure", async () => {
    mockApi({ ...SHELL, ...TAXONOMY });
    const sent = stubUploadXhr(() => ({ status: 200, body: {
      uploaded: ["ok.txt"], failed: [], job_id: "job1", job_status: "succeeded", scope_domain_id: null,
      documents: [{ ...ITEM, classification: null }],
    } }));
    renderDialog();
    await pickFile();
    await choose("Primary knowledge domain", UNCLASSIFIED);
    expect(screen.queryByRole("combobox", { name: "Subdomain (optional)" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Upload and index/ }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].has("primary_domain_id")).toBe(false);
    expect(sent[0].has("subdomain_id")).toBe(false);
    expect(await screen.findByText("Unclassified")).toBeInTheDocument();
  });

  it("shows the server's validation error and keeps the selection", async () => {
    mockApi({ ...SHELL, ...TAXONOMY });
    stubUploadXhr(() => ({ status: 400, body: { detail: "Knowledge domain 'Security & Compliance' is disabled", code: "domain_disabled" } }));
    renderDialog();
    await pickFile();
    await choose("Primary knowledge domain", "Security & Compliance");
    await userEvent.click(screen.getByRole("button", { name: /Upload and index/ }));
    expect(await screen.findByText(/Upload rejected/)).toBeInTheDocument();
    expect(screen.getByText(/is disabled/)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Primary knowledge domain" })).toHaveTextContent("Security & Compliance");
  });

  it("lets the uploader continue unclassified when the taxonomy cannot be loaded", async () => {
    mockApi({ ...SHELL, "GET /taxonomy/domains": { status: 500, body: { detail: "Internal server error", code: "internal_error" } } });
    renderDialog();
    await pickFile();
    expect(await screen.findByText("Couldn't load knowledge domains")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeInTheDocument();
    await choose("Primary knowledge domain", UNCLASSIFIED);
    expect(screen.getByRole("button", { name: /Upload and index/ })).toBeEnabled();
  });

  it("follows a queued upload through the worker's stages to the final result", async () => {
    let polls = 0;
    const jobItem = (status: string, current_stage: string | null) => ({
      id: "i1", position: 0, filename: "ok.txt", document_id: "d1", document_version_id: "v1", status, outcome: "created",
      error_code: null, error: null, finished_at: null, current_stage,
    });
    const job = (status: string, item: ReturnType<typeof jobItem>) => ({
      id: "job1", job_type: "upload", status, parent_job_id: null, retry_count: 0, error: null, created_at: "2026-11-20T10:00:00Z",
      started_at: null, finished_at: null, duration_ms: null, attempts: status === "queued" ? 0 : 1, max_attempts: 3, next_attempt_at: null,
      metrics: {}, items: [item], stages: [],
    });
    mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /ingestion/jobs/:id": () => {
        polls += 1;
        return { body: polls === 1 ? job("queued", jobItem("queued", null))
          : polls === 2 ? job("running", jobItem("running", "embed"))
            : job("succeeded", jobItem("succeeded", null)) };
      },
    });
    stubUploadXhr(() => ({ status: 200, body: {
      uploaded: [], failed: [], job_id: "job1", job_status: "queued", scope_domain_id: "dom-arch",
      documents: [{ ...ITEM, status: "queued", classification: "applied" }],
    } }));
    renderDialog();
    await pickFile();
    await choose("Primary knowledge domain", "Architectural");
    await userEvent.click(screen.getByRole("button", { name: /Upload and index/ }));

    expect(await screen.findByText(/Waiting for the ingestion worker/)).toBeInTheDocument();
    for (const close of screen.getAllByRole("button", { name: "Close" })) expect(close).toBeEnabled(); // safe to close: processing continues
    expect(screen.getByRole("link", { name: "View job" })).toHaveAttribute("href", "/pipeline/jobs/job1");
    expect(await screen.findByText("Embed\u2026", {}, { timeout: 4000 })).toBeInTheDocument();
    const results = await screen.findByRole("list", { name: "Upload results" }, { timeout: 4000 });
    expect(within(results).getByText("Classified under Architectural")).toBeInTheDocument(); // kept from the upload response
    expect(screen.getByText("1 indexed")).toBeInTheDocument();
  });

  it("does not ask for a domain when the workspace has no taxonomy", async () => {
    mockApi({ ...SHELL, "GET /taxonomy/domains": { body: { domains: [], max_depth: 5 } } });
    renderDialog();
    await pickFile();
    expect(await screen.findByText(/No knowledge domains are configured yet/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: /Upload and index/ })).toBeEnabled());
  });
});

describe("UploadResults", () => {
  it("shows per-file outcomes for a partially failed upload", () => {
    render(
      <Providers client={createQueryClient()}>
        <MemoryRouter>
          <UploadResults
            jobId="job12345678"
            jobStatus="partially_failed"
            items={[
              { filename: "a.txt", outcome: "created", status: "succeeded", document_id: "d1", document_version_id: "v1", version_number: 1, error: null, error_code: null },
              { filename: "a-copy.txt", outcome: "duplicate", status: "duplicate", document_id: "d1", document_version_id: "v1", version_number: 1, error: null, error_code: null },
              { filename: "scan.pdf", outcome: "created", status: "failed", document_id: "d2", document_version_id: "v2", version_number: 1, error: "Could not read scan.pdf: the file appears to be corrupt", error_code: "parse_failed" },
            ]}
          />
        </MemoryRouter>
      </Providers>,
    );
    expect(screen.getByText("Partially failed")).toBeInTheDocument();
    expect(screen.getByText("1 indexed · 1 duplicate · 1 failed")).toBeInTheDocument();
    expect(screen.getByText(/the file appears to be corrupt/)).toBeInTheDocument();
    expect(screen.getByText("parse_failed")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Job job12345/ })).toHaveAttribute("href", "/pipeline/jobs/job12345678");
  });

  it("says what happened to the classification of each file", () => {
    render(
      <Providers client={createQueryClient()}>
        <MemoryRouter>
          <UploadResults
            jobId="job1" jobStatus="succeeded" scope="Security & Compliance"
            items={[
              { ...ITEM, filename: "new.txt", classification: "applied" },
              { ...ITEM, filename: "policy.txt", outcome: "new_version", version_number: 2, classification: "kept_existing" },
              { ...ITEM, filename: "copy.txt", outcome: "duplicate", status: "duplicate", classification: "not_applied" },
            ]}
          />
        </MemoryRouter>
      </Providers>,
    );
    expect(screen.getByText("Classified under Security & Compliance")).toBeInTheDocument();
    expect(screen.getByText(/existing classification was kept/)).toBeInTheDocument();
    expect(screen.getByText(/no new document was created/)).toBeInTheDocument();
  });
});
