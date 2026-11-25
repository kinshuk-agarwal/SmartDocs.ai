import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { DOMAINS, makeDomain, mockApi, renderRoute, SHELL, shellAs, TAXONOMY } from "@/test/utils";

const TEMPLATES = {
  templates: [
    { key: "architectural", name: "Architectural", description: "Systems.", aliases: [], subdomains: [{ key: "architectural.apis", name: "APIs and integrations", description: "" }], nodes_total: 2, nodes_present: 2, status: "applied" },
    { key: "business", name: "Business", description: "Why and for whom.", aliases: [], subdomains: [{ key: "business.processes", name: "Business processes", description: "" }], nodes_total: 2, nodes_present: 0, status: "not_applied" },
  ],
};

describe("Taxonomy admin", () => {
  it("shows the domain tree with nesting, aliases and disabled domains", async () => {
    mockApi({ ...SHELL, ...TAXONOMY });
    renderRoute("/taxonomy");
    const list = await screen.findByRole("list", { name: "Knowledge domains" });
    const items = within(list).getAllByRole("listitem");
    expect(items.map((li) => li.querySelector("span.text-\\[13\\.5px\\]")?.textContent)).toEqual([
      "Architectural", "APIs and integrations", "Security & Compliance", "Legacy",
    ]);
    expect(within(items[0]).getByText("Also known as: architecture")).toBeInTheDocument();
    expect(within(items[3]).getByText("Disabled")).toBeInTheDocument();
    expect(within(items[0]).getByText("2 documents")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Taxonomy" })).toBeInTheDocument(); // admin sees the nav entry
  });

  it("adds a subdomain under the chosen parent", async () => {
    const calls = mockApi({
      ...SHELL, ...TAXONOMY,
      "POST /taxonomy/domains": (_url, init) => ({ status: 201, body: makeDomain({ id: "new", name: JSON.parse(String(init?.body)).name, parent_id: "dom-arch", depth: 2 }) }),
    });
    renderRoute("/taxonomy");
    await userEvent.click(await screen.findByRole("button", { name: "Actions for Architectural" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Add subdomain/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Add a subdomain to Architectural")).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Event streaming");
    await userEvent.type(within(dialog).getByLabelText("Aliases"), "kafka, streams");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add domain" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(await screen.findByText("Added Event streaming")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("sends the parent and aliases it was given", async () => {
    let body: Record<string, unknown> = {};
    mockApi({
      ...SHELL, ...TAXONOMY,
      "POST /taxonomy/domains": (_url, init) => {
        body = JSON.parse(String(init?.body));
        return { status: 201, body: makeDomain({ id: "x", name: "X" }) };
      },
    });
    renderRoute("/taxonomy");
    await userEvent.click(await screen.findByRole("button", { name: "Actions for Security & Compliance" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Add subdomain/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Name"), "Privacy");
    await userEvent.type(within(dialog).getByLabelText("Aliases"), "gdpr, , dpa");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add domain" }));
    await waitFor(() => expect(body.name).toBe("Privacy"));
    expect(body).toMatchObject({ parent_id: "dom-sec", aliases: ["gdpr", "dpa"], key: null, enabled: true });
  });

  it("shows the server's reason when a domain in use can't be deleted", async () => {
    mockApi({
      ...SHELL, ...TAXONOMY,
      "DELETE /taxonomy/domains/:id": { status: 409, body: { detail: "Domain 'Architectural' is assigned to 2 document(s); reclassify them or disable the domain instead", code: "domain_in_use", documents: 2 } },
    });
    renderRoute("/taxonomy");
    await userEvent.click(await screen.findByRole("button", { name: "Actions for Architectural" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Delete/ }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await within(dialog).findByText(/assigned to 2 document/)).toBeInTheDocument();
    expect(within(dialog).getByText("domain_in_use")).toBeInTheDocument();
  });

  it("disables a domain without deleting it", async () => {
    let body: unknown;
    mockApi({
      ...SHELL, ...TAXONOMY,
      "PATCH /taxonomy/domains/:id": (_url, init) => {
        body = JSON.parse(String(init?.body));
        return { body: { ...DOMAINS[2], enabled: false } };
      },
    });
    renderRoute("/taxonomy");
    await userEvent.click(await screen.findByRole("button", { name: "Actions for Security & Compliance" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Disable" }));
    await waitFor(() => expect(body).toEqual({ enabled: false }));
  });

  it("applies a starter template", async () => {
    const calls = mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /taxonomy/templates": { body: TEMPLATES },
      "POST /taxonomy/templates/apply": { body: { created: [makeDomain({ id: "b", name: "Business" }), makeDomain({ id: "bp", name: "Business processes" })], skipped: [] } },
    });
    renderRoute("/taxonomy?tab=templates");
    expect(await screen.findByText("In use")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Applied" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Apply template" }));
    expect(await screen.findByText("Business: 2 domains added")).toBeInTheDocument();
    const apply = calls.find((c) => c.method === "POST")!;
    expect(apply.url.pathname).toBe("/api/taxonomy/templates/apply");
  });

  it("is not available to members", async () => {
    mockApi({ ...shellAs("member"), ...TAXONOMY });
    renderRoute("/taxonomy");
    expect(await screen.findByText("Your role doesn't include this page")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Taxonomy" })).not.toBeInTheDocument();
  });

  it("is read-only for knowledge managers", async () => {
    mockApi({ ...shellAs("knowledge_manager"), ...TAXONOMY });
    renderRoute("/taxonomy");
    await screen.findByRole("list", { name: "Knowledge domains" });
    expect(await screen.findByText("Read-only")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add domain/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Actions for/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /Templates/ })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Taxonomy" })).toBeInTheDocument();
  });

  it("manages custom metadata fields", async () => {
    let body: Record<string, unknown> = {};
    mockApi({
      ...SHELL, ...TAXONOMY,
      "POST /taxonomy/metadata-fields": (_url, init) => {
        body = JSON.parse(String(init?.body));
        return { status: 201, body: { id: "f", key: "review_date", label: "Review date", description: null, field_type: "date", options: null, enabled: true, position: 2, document_count: 0, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" } };
      },
    });
    renderRoute("/taxonomy?tab=fields");
    const table = await screen.findByRole("table", { name: "Metadata fields" });
    expect(within(table).getByText("low · high")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Add field/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Label"), "Review date");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add field" }));
    await waitFor(() => expect(body.label).toBe("Review date"));
    expect(body).toMatchObject({ field_type: "string", options: null, enabled: true });
  });
});
