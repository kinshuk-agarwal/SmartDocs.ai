import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { DOMAINS, makeDoc, mockApi, renderRoute, SHELL, TAXONOMY } from "@/test/utils";

const member = (overrides: Record<string, unknown> = {}) => ({
  membership_id: "m-mia", user_id: "u-mia", email: "mia@example.com", display_name: "Mia", role: "member",
  status: "active", all_domains: false, scopes: [], last_login_at: null, created_at: "2026-11-20T10:00:00Z", ...overrides,
});
const MEMBERS = {
  members: [
    member({ membership_id: "m-ada", user_id: "u1", email: "tenant_admin@example.com", display_name: "Ada Admin", role: "tenant_admin", all_domains: true }),
    member({ scopes: [{ domain_id: "dom-arch", name: "Architectural", path: ["Architectural"], include_subdomains: true }] }),
  ],
};

describe("Members", () => {
  it("lists members with roles and knowledge access", async () => {
    mockApi({ ...SHELL, ...TAXONOMY, "GET /admin/members": { body: MEMBERS } });
    renderRoute("/members");
    const table = await screen.findByRole("table", { name: "Members" });
    const rows = within(table).getAllByRole("row");
    expect(within(rows[1]).getByText("(you)")).toBeInTheDocument();
    expect(within(rows[1]).getByText("All knowledge domains")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Architectural")).toBeInTheDocument();
  });

  it("adds a member with an initial password and domain grants", async () => {
    let created: Record<string, unknown> = {};
    let scopes: unknown;
    mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /admin/members": { body: MEMBERS },
      "POST /admin/members": (_url, init) => {
        created = JSON.parse(String(init?.body));
        return { status: 201, body: member({ membership_id: "m-new", email: created.email, display_name: "Noor" }) };
      },
      "PUT /admin/members/:id/scopes": (_url, init) => {
        scopes = JSON.parse(String(init?.body));
        return { body: member({ membership_id: "m-new" }) };
      },
    });
    renderRoute("/members");
    await userEvent.click(await screen.findByRole("button", { name: /Add member/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("E-mail"), "noor@example.com");
    await userEvent.type(within(dialog).getByLabelText("Initial password"), "a long initial password");
    const tree = within(dialog).getByRole("list", { name: "Domain access" });
    await userEvent.click(within(tree).getByRole("checkbox", { name: "Security & Compliance" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Add member" }));
    await waitFor(() => expect(scopes).toBeDefined());
    expect(created).toMatchObject({ email: "noor@example.com", role: "member", password: "a long initial password", all_domains: false });
    expect(scopes).toEqual({ scopes: [{ domain_id: "dom-sec", include_subdomains: true }] });
    expect(await screen.findByText("Added Noor")).toBeInTheDocument();
  });

  it("shows the last-admin guard from the server", async () => {
    mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /admin/members": { body: MEMBERS },
      "PATCH /admin/members/:id": { status: 409, body: { detail: "A workspace needs at least one active tenant admin", code: "last_admin" } },
    });
    renderRoute("/members");
    await userEvent.click(await screen.findByRole("button", { name: "Actions for Ada Admin" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Disable/ }));
    expect(await screen.findByText(/at least one active tenant admin/)).toBeInTheDocument();
  });
});

describe("Document access", () => {
  it("explains who can read a document and saves overrides", async () => {
    let entries: unknown;
    const access = {
      document_id: "doc1", policy: "Every domain must be granted.",
      members: [
        { membership_id: "m-ada", email: "a@example.com", display_name: "Ada", role: "tenant_admin", status: "active", override: null, can_read: true, reason: "tenant_admin", missing_domains: [] },
        { membership_id: "m-mia", email: "mia@example.com", display_name: "Mia", role: "member", status: "active", override: null, can_read: false, reason: "missing_domains", missing_domains: [{ domain_id: "dom-sec", name: "Security & Compliance" }] },
      ],
    };
    mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /documents/:id": { body: { ...makeDoc(), current_version: null, versions: [], index_metadata_stale: false } },
      "GET /documents/:id/access": { body: access },
      "PUT /documents/:id/access": (_url, init) => {
        entries = JSON.parse(String(init?.body));
        return { body: access };
      },
    });
    renderRoute("/documents/doc1?tab=access");
    const table = await screen.findByRole("table", { name: "Document access" });
    expect(within(table).getByText(/Missing domain access: Security & Compliance/)).toBeInTheDocument();
    expect(within(table).getByText("Not applicable")).toBeInTheDocument(); // admins have no override
    await userEvent.click(within(table).getByRole("combobox", { name: "Override for Mia" }));
    await userEvent.click(await screen.findByRole("option", { name: "Allow" }));
    await userEvent.click(screen.getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(entries).toEqual({ entries: [{ membership_id: "m-mia", effect: "allow" }] }));
  });
});

describe("Query history", () => {
  it("lists my questions and opens one with its trace", async () => {
    const calls = mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /queries": { body: { queries: [{ id: "q1", actor: "a@example.com", query: "How do we rotate keys?", k: 3, status: "ok", error_code: null, source_count: 2, latency_ms: 420, created_at: "2026-11-20T10:00:00Z" }], total: 1, limit: 20, offset: 0 } },
      "GET /queries/:id": { body: { id: "q1", actor: "a@example.com", query: "How do we rotate keys?", k: 3, status: "ok", error_code: null, source_count: 1, latency_ms: 420, created_at: "2026-11-20T10:00:00Z", answer: "Every thirty days [1].", citations: [1], sources: [{ rank: 1, document_id: "d1", source: "keys.txt", section_title: "Rotation", page: null }], knowledge_areas: { detected: [], sources: [{ domain_id: "dom-sec", key: "security_and_compliance", name: "Security & Compliance", path: ["Security & Compliance"], excerpts: 1 }], scope: null }, trace: { search_ms: 12, total_ms: 420, retrieved: 5, authorized: 2, excerpts: 1 }, scope: null } },
    });
    renderRoute("/history");
    await userEvent.click(await screen.findByRole("button", { name: /How do we rotate keys/ }));
    expect(await screen.findByText("Every thirty days [1].")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "keys.txt" })).toHaveAttribute("href", "/documents/d1");
    expect(screen.getByText("5 / 2")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Everyone" }));
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("scope") === "all")).toBe(true));
    expect(DOMAINS.length).toBeGreaterThan(0);
  });
});
