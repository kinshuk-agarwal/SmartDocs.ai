import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { makeDoc, mockApi, renderRoute, SHELL } from "@/test/utils";

const page = (count: number, total: number, offset = 0) => ({
  documents: Array.from({ length: count }, (_, i) => makeDoc({ id: `d${offset + i}`, filename: `file-${offset + i}.txt` })),
  total, limit: 25, offset,
});

describe("Document library", () => {
  it("lists documents with status and searchable chunk counts", async () => {
    mockApi({
      ...SHELL,
      "GET /documents": { body: { documents: [makeDoc(), makeDoc({ id: "d2", filename: "broken.pdf", file_type: "pdf", status: "failed", chunk_count: 0, indexed_chunk_count: 0 })], total: 2, limit: 25, offset: 0 } },
    });
    renderRoute("/documents");
    const table = await screen.findByRole("table", { name: "Documents" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText("policy.txt")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Indexed")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText(/Showing/)).toHaveTextContent("Showing 1–2 of 2 documents");
  });

  it("renders hostile filenames as text", async () => {
    mockApi({ ...SHELL, "GET /documents": { body: { documents: [makeDoc({ filename: "<img src=x onerror=alert(1)>.txt" })], total: 1, limit: 25, offset: 0 } } });
    const { container } = renderRoute("/documents");
    expect(await screen.findByText("<img src=x onerror=alert(1)>.txt")).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });

  it("paginates on the server with limit/offset and shows the real total", async () => {
    const calls = mockApi({
      ...SHELL,
      "GET /documents": (url) => {
        const offset = Number(url.searchParams.get("offset") ?? 0);
        return { body: offset === 0 ? page(25, 30) : page(5, 30, 25) };
      },
    });
    renderRoute("/documents");
    await screen.findByText("file-0.txt");
    expect(screen.getByText(/Showing/)).toHaveTextContent("Showing 1–25 of 30 documents");
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    await screen.findByText("file-25.txt");
    expect(screen.getByText(/Showing/)).toHaveTextContent("Showing 26–30 of 30 documents");
    const docCalls = calls.filter((c) => c.url.pathname.endsWith("/documents"));
    expect(docCalls.at(-1)!.url.searchParams.get("offset")).toBe("25");
    expect(docCalls.at(-1)!.url.searchParams.get("limit")).toBe("25");
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
  });

  it("sends search and status filters to the server", async () => {
    const calls = mockApi({ ...SHELL, "GET /documents": { body: page(0, 0) } });
    renderRoute("/documents?status=failed");
    await screen.findByText("No matching documents");
    await userEvent.type(screen.getByRole("textbox", { name: "Search by filename" }), "vendor");
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("q") === "vendor")).toBe(true));
    const last = calls.filter((c) => c.url.pathname.endsWith("/documents")).at(-1)!;
    expect(last.url.searchParams.get("status")).toBe("failed");
  });

  it("shows the backend's error detail and code", async () => {
    mockApi({ ...SHELL, "GET /documents": { status: 500, body: { detail: "Internal server error", code: "internal_error" } } });
    renderRoute("/documents");
    expect(await screen.findByText("Internal server error")).toBeInTheDocument();
    expect(screen.getByText("internal_error")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Try again/ })).toBeInTheDocument();
  });

  it("shows an honest empty state", async () => {
    mockApi({ ...SHELL, "GET /documents": { body: page(0, 0) } });
    renderRoute("/documents");
    expect(await screen.findByText("No documents yet")).toBeInTheDocument();
  });
});

describe("Delete flow", () => {
  it("confirms, deletes and reports what was removed", async () => {
    const calls = mockApi({
      ...SHELL,
      "GET /documents/:id": { body: { ...makeDoc(), current_version: null, versions: [] } },
      "DELETE /documents/:id": { body: { document_id: "doc1", deleted: true, vectors_removed: 4, chunks_removed: 4, files_removed: 1 } },
      "GET /documents": { body: page(0, 0) },
    });
    const { router } = renderRoute("/documents/doc1");
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("policy.txt")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete document" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/documents"));
    expect(calls.some((c) => c.method === "DELETE")).toBe(true);
    expect(await screen.findByText(/4 vectors, 4 chunks and 1 stored file removed/)).toBeInTheDocument();
  });

  it("keeps the dialog open with a retry when the delete fails", async () => {
    mockApi({
      ...SHELL,
      "GET /documents/:id": { body: { ...makeDoc(), current_version: null, versions: [] } },
      "DELETE /documents/:id": { status: 502, body: { detail: "Vector index operation failed while deleting document doc1", code: "vector_index_error", document_id: "doc1" } },
    });
    renderRoute("/documents/doc1");
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete document" }));
    const dialog = screen.getByRole("alertdialog");
    expect(await within(dialog).findByText(/Vector index operation failed/)).toBeInTheDocument();
    expect(within(dialog).getByText("vector_index_error")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Retry delete" })).toBeInTheDocument();
  });
});
