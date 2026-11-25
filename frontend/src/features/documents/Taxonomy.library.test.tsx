import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { makeDoc, mockApi, renderRoute, SHELL, TAXONOMY } from "@/test/utils";

const VERSION = {
  id: "ver1", version_number: 1, status: "indexed", content_hash: "a".repeat(64), size_bytes: 1200,
  original_filename: "policy.md", file_type: "md", chunking_strategy: "parent_child:parent=2000", page_count: null,
  char_count: 1100, chunk_count: 3, parent_chunk_count: 2, error: null, created_at: "2026-11-20T10:00:00Z", indexed_at: "2026-11-20T10:00:01Z",
};

describe("Document library classification", () => {
  it("shows domains, type and classification state, and sends taxonomy filters to the server", async () => {
    const calls = mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /documents": {
        body: {
          documents: [makeDoc({
            filename: "auth-architecture.md", classification_status: "classified", external_id: "ARC-12",
            document_type: { id: "type-runbook", key: "runbook", name: "Runbook" },
            domains: [
              { domain_id: "dom-sec", key: "security_and_compliance", name: "Security & Compliance", role: "secondary", parent_id: null },
              { domain_id: "dom-arch", key: "architectural", name: "Architectural", role: "primary", parent_id: null },
            ],
          })],
          total: 1, limit: 25, offset: 0,
        },
      },
    });
    renderRoute("/documents?domain=dom-arch&classification=needs_classification&type=type-runbook");
    const table = await screen.findByRole("table", { name: "Documents" });
    const row = within(table).getAllByRole("row")[1];
    expect(within(row).getByText(/Runbook/)).toBeInTheDocument();
    expect(within(row).getByText("ARC-12")).toBeInTheDocument();
    const chips = within(row).getAllByText(/Architectural|Security & Compliance/);
    expect(chips[0]).toHaveTextContent("Architectural"); // primary first
    expect(within(row).getByLabelText("Primary")).toBeInTheDocument();
    expect(within(row).getByText("Classified")).toBeInTheDocument();
    const last = calls.filter((c) => c.url.pathname.endsWith("/documents")).at(-1)!;
    expect(last.url.searchParams.get("domain_id")).toBe("dom-arch");
    expect(last.url.searchParams.get("classification")).toBe("needs_classification");
    expect(last.url.searchParams.get("document_type_id")).toBe("type-runbook");
  });
});

describe("Parent-child inspection", () => {
  it("lists sections and loads a section's passages on demand", async () => {
    const calls = mockApi({
      ...SHELL,
      "GET /documents/:id": { body: { ...makeDoc({ file_type: "md" }), current_version: VERSION, versions: [VERSION], index_metadata_stale: false } },
      "GET /documents/:id/parents": {
        body: {
          document_id: "doc1", document_version_id: "ver1", version_number: 1, chunking_strategy: "parent_child", total: 2, limit: 10, offset: 0,
          parents: [
            { id: "p0", parent_index: 0, text: "# Access control\nEvery employee receives a unique account.", char_count: 60, token_count: 12, start_index: 0, end_index: 60, page_start: null, page_end: null, row_start: null, row_end: null, section_title: "Access control", child_count: 2 },
            { id: "p1", parent_index: 1, text: "# Deployment\nReleases go out on Tuesdays.", char_count: 40, token_count: 9, start_index: 62, end_index: 102, page_start: 3, page_end: 4, row_start: null, row_end: null, section_title: "Deployment", child_count: 1 },
          ],
        },
      },
      "GET /documents/:id/chunks": (url) => ({
        body: {
          document_id: "doc1", document_version_id: "ver1", version_number: 1, total: 2, limit: 200, offset: 0,
          chunks: url.searchParams.get("parent_id") === "p0" ? [
            { id: "c0", chunk_index: 0, text: "Every employee receives a unique account.", char_count: 41, start_index: 17, end_index: 58, page: null, row: null, chunk_level: "child", parent_chunk_id: "p0", position_in_parent: 0, page_end: null, token_count: 7, section_title: "Access control" },
          ] : [],
        },
      }),
    });
    renderRoute("/documents/doc1?tab=content");
    const sections = await screen.findByRole("list", { name: "Sections" });
    expect(within(sections).getByText("Section #0")).toBeInTheDocument();
    expect(within(sections).getByText("Access control")).toBeInTheDocument();
    expect(within(sections).getByText("Pages 3–4")).toBeInTheDocument();
    expect(within(sections).getByText("2 passages")).toBeInTheDocument();
    await userEvent.click(within(sections).getAllByRole("button", { name: /Show passages/ })[0]);
    const passages = await screen.findByRole("list", { name: "Passages in this section" });
    expect(within(passages).getByText("Every employee receives a unique account.")).toBeInTheDocument();
    expect(within(passages).getByText("chars 17–58")).toBeInTheDocument();
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("parent_id") === "p0")).toBe(true));
    // The flat passage list is one click away.
    await userEvent.click(screen.getByRole("tab", { name: "Passages" }));
    await waitFor(() => expect(screen.queryByRole("list", { name: "Sections" })).not.toBeInTheDocument());
  });

  it("shows section counts in the version history", async () => {
    mockApi({
      ...SHELL,
      "GET /documents/:id": { body: { ...makeDoc(), current_version: VERSION, versions: [VERSION, { ...VERSION, id: "v0", version_number: 0, parent_chunk_count: null, status: "superseded" }], index_metadata_stale: false } },
    });
    renderRoute("/documents/doc1?tab=versions");
    const table = await screen.findByRole("table", { name: "Version history" });
    const rows = within(table).getAllByRole("row");
    expect(within(rows[1]).getAllByText("2").length).toBeGreaterThan(0);
    expect(within(rows[2]).getByTitle("Flat chunking")).toBeInTheDocument();
  });
});
