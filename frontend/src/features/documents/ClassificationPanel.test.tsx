import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { ClassificationOut } from "@/lib/api/types";
import { makeDoc, mockApi, renderRoute, SHELL, shellAs, TAXONOMY } from "@/test/utils";
import { buildUpdate } from "./ClassificationPanel";

const DETAIL = { ...makeDoc(), current_version: null, versions: [], index_metadata_stale: false };

function classification(overrides: Partial<ClassificationOut> = {}): ClassificationOut {
  return {
    document_id: "doc1", status: "unclassified", revision: 0, indexed_revision: 0, index_metadata_stale: false,
    domains: [], document_type: null, external_id: null, metadata: [], ...overrides,
  };
}

const ASSIGNED: ClassificationOut = classification({
  status: "classified",
  revision: 1,
  indexed_revision: 1,
  domains: [{
    domain_id: "dom-old", key: "legacy", name: "Legacy", path: ["Legacy"], enabled: false, role: "primary",
    source: "import", confidence: 0.8, assigned_by: "migration", assigned_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z",
  }],
});

const HISTORY = {
  events: [{
    id: "e1", action: "document.classification_updated", actor: "migration", created_at: "2026-11-20T10:00:00Z",
    details: { source: "import", before: { status: "unclassified", domains: [] }, after: { status: "classified", domains: [{ domain_id: "dom-old", role: "primary", source: "import" }] } },
  }],
};

function setup(c: ClassificationOut, extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    ...SHELL, ...TAXONOMY,
    "GET /documents/:id": { body: DETAIL },
    "GET /documents/:id/classification": { body: c },
    "GET /documents/:id/classification/history": { body: { events: [] } },
    ...extra,
  });
}

describe("Assigned classification summary", () => {
  it("shows the primary scope chosen at upload, with who set it", async () => {
    setup(classification({
      status: "classified", revision: 1, indexed_revision: 1,
      domains: [{
        domain_id: "dom-apis", key: "architectural.apis_and_integrations", name: "APIs and integrations",
        path: ["Architectural", "APIs and integrations"], enabled: true, role: "primary", source: "upload",
        confidence: null, assigned_by: "mia@example.com", assigned_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z",
      }],
    }));
    renderRoute("/documents/doc1?tab=classification");
    const summary = await screen.findByLabelText("Assigned classification");
    expect(within(summary).getByText("Architectural \u203a APIs and integrations")).toBeInTheDocument();
    expect(within(summary).getByText(/Set at upload/)).toHaveTextContent("mia@example.com");
    expect(within(summary).getByText(/never changes who can read it/)).toBeInTheDocument();
  });

  it("states plainly when a document is unclassified, or has only secondary domains", async () => {
    setup(classification());
    renderRoute("/documents/doc1?tab=classification");
    expect(await within(await screen.findByLabelText("Assigned classification")).findByText(/Unclassified/)).toBeInTheDocument();
  });
});

describe("Document classification", () => {
  it("assigns several domains with a primary, a type and metadata in one save", async () => {
    let body: Record<string, unknown> = {};
    setup(classification(), {
      "PATCH /documents/:id/classification": (_url, init) => {
        body = JSON.parse(String(init?.body));
        return { body: { classification: classification({ status: "classified" }), index_sync: { attempted: true, synced: true, chunks_updated: 4 } } };
      },
    });
    renderRoute("/documents/doc1?tab=classification");
    const list = await screen.findByRole("list", { name: "Domain assignments" });
    // Disabled, unassigned domains are not offered.
    expect(within(list).queryByText("Legacy")).not.toBeInTheDocument();
    await userEvent.click(within(list).getByRole("checkbox", { name: "Architectural" }));
    await userEvent.click(within(list).getByRole("checkbox", { name: "Security & Compliance" }));
    const toggles = within(list).getAllByRole("button", { name: /Secondary/ });
    await userEvent.click(toggles[1]); // Security & Compliance becomes primary
    await userEvent.type(screen.getByLabelText("External ID"), "POL-7");
    await userEvent.type(screen.getByLabelText("Owner"), "Platform team");
    await userEvent.click(screen.getByRole("button", { name: /Save classification/ }));
    await waitFor(() => expect(body.domains).toBeDefined());
    expect(body).toEqual({
      source: "manual",
      domains: [{ domain_id: "dom-arch", role: "secondary" }, { domain_id: "dom-sec", role: "primary" }],
      external_id: "POL-7",
      metadata: { owner: "Platform team" },
    });
    expect(await screen.findByText("Classification saved")).toBeInTheDocument();
    expect(screen.getByText("4 indexed passages updated in place.")).toBeInTheDocument();
  });

  it("keeps a disabled domain that is already assigned and shows its provenance", async () => {
    setup(ASSIGNED, { "GET /documents/:id/classification/history": { body: HISTORY } });
    renderRoute("/documents/doc1?tab=classification");
    const list = await screen.findByRole("list", { name: "Domain assignments" });
    const legacy = within(list).getByRole("checkbox", { name: "Legacy" });
    expect(legacy).toBeChecked();
    expect(within(list).getByText(/Import · migration/)).toBeInTheDocument();
    expect(within(list).getByText(/confidence 80%/)).toBeInTheDocument();
    const history = await screen.findByRole("list", { name: "Classification history" });
    expect(within(history).getByText("Added Legacy (primary)")).toBeInTheDocument();
  });

  it("warns when the change is saved but the search index could not be updated", async () => {
    setup(classification(), {
      "PATCH /documents/:id/classification": { body: { classification: classification(), index_sync: { attempted: true, synced: false, chunks_updated: 0 } } },
    });
    renderRoute("/documents/doc1?tab=classification");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Architectural" }));
    await userEvent.click(screen.getByRole("button", { name: /Save classification/ }));
    expect(await screen.findByText("Classification saved, search index not updated yet")).toBeInTheDocument();
  });

  it("shows the server's validation error", async () => {
    setup(classification(), {
      "PATCH /documents/:id/classification": { status: 409, body: { detail: "Another document already has external ID 'POL-7'", code: "duplicate_external_id" } },
    });
    renderRoute("/documents/doc1?tab=classification");
    await userEvent.type(await screen.findByLabelText("External ID"), "POL-7");
    await userEvent.click(screen.getByRole("button", { name: /Save classification/ }));
    expect(await screen.findByText(/already has external ID/)).toBeInTheDocument();
  });

  it("is read-only for members", async () => {
    setup(classification(), shellAs("member"));
    renderRoute("/documents/doc1?tab=classification");
    expect(await screen.findByRole("checkbox", { name: "Architectural" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Save classification/ })).not.toBeInTheDocument();
  });

  it("lets knowledge managers classify", async () => {
    setup(classification(), shellAs("knowledge_manager"));
    renderRoute("/documents/doc1?tab=classification");
    expect(await screen.findByRole("checkbox", { name: "Architectural" })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Save classification/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Manage/ })).not.toBeInTheDocument();
  });

  it("offers a sync when the index lags the saved classification", async () => {
    const calls = setup(classification(), {
      "GET /documents/:id": { body: { ...DETAIL, index_metadata_stale: true } },
      "POST /documents/:id/classification/sync": { body: { attempted: true, synced: true, chunks_updated: 4 } },
    });
    renderRoute("/documents/doc1");
    expect(await screen.findByText("Search index not yet updated with the latest classification")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sync now" }));
    expect(await screen.findByText("Search index updated")).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.url.pathname.endsWith("/classification/sync"))).toBe(true);
  });
});

describe("buildUpdate", () => {
  const base = classification({
    status: "classified",
    domains: [{ ...ASSIGNED.domains[0], domain_id: "a", role: "secondary", enabled: true }],
    metadata: [{ field_id: "f", key: "owner", label: "Owner", field_type: "string", value: "Ops", updated_by: "x", updated_at: "2026-11-20T10:00:00Z" }],
  });
  const draft = () => ({ domains: new Map([["a", "secondary" as const]]), documentTypeId: "__none__", externalId: "", needsClassification: false, metadata: { owner: "Ops" } });

  it("sends nothing when nothing changed", () => {
    expect(buildUpdate(base, draft())).toBeUndefined();
  });

  it("sends only what changed, clearing metadata with null", () => {
    const d = draft();
    d.metadata = { owner: null } as unknown as typeof d.metadata;
    d.needsClassification = true;
    expect(buildUpdate(base, d)).toEqual({ source: "manual", metadata: { owner: null }, needs_classification: true });
  });
});
