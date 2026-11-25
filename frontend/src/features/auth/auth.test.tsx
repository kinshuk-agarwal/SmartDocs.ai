import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { makeDoc, makeSession, mockApi, renderRoute, SHELL, shellAs } from "@/test/utils";
import { safeNext } from "./LoginPage";

const NOT_SIGNED_IN = { status: 401, body: { detail: "Sign in to continue", code: "not_authenticated" } };
const EMPTY_DOCS = { "GET /documents": { body: { documents: [], total: 0, limit: 25, offset: 0 } } };

describe("Sign-in and route protection", () => {
  it("sends signed-out visitors to the login page and back afterwards", async () => {
    let signedIn = false;
    const calls = mockApi({
      ...SHELL, ...EMPTY_DOCS,
      "GET /auth/session": () => (signedIn ? { body: makeSession("tenant_admin") } : NOT_SIGNED_IN),
      "POST /auth/login": (_url, init) => {
        const body = JSON.parse(String(init?.body));
        if (body.password !== "correct horse battery") return { status: 401, body: { detail: "Invalid e-mail or password", code: "invalid_credentials" } };
        signedIn = true;
        return { body: makeSession("tenant_admin") };
      },
    });
    const { router } = renderRoute("/documents?status=failed");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");

    await userEvent.type(screen.getByLabelText("E-mail"), "ada@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "wrong password");
    await userEvent.click(screen.getByRole("button", { name: /Sign in/ }));
    expect(await screen.findByText("Invalid e-mail or password")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toHaveValue("");

    await userEvent.type(screen.getByLabelText("Password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: /Sign in/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/documents"));
    expect(router.state.location.search).toBe("?status=failed");
    const login = calls.find((c) => c.method === "POST")!;
    expect(login.url.pathname).toBe("/api/auth/login");
  });

  it("returns to the login page when the session ends mid-use", async () => {
    let expired = false;
    mockApi({
      ...SHELL,
      "GET /auth/session": () => (expired ? NOT_SIGNED_IN : { body: makeSession("tenant_admin") }),
      "GET /documents": () => {
        expired = true;
        return { status: 401, body: { detail: "Your session has expired. Sign in again.", code: "session_expired" } };
      },
    });
    const { router } = renderRoute("/documents");
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    expect(await screen.findByText("Your session ended")).toBeInTheDocument();
  });

  it("only follows same-app paths after sign-in", () => {
    expect(safeNext("/documents?q=1")).toBe("/documents?q=1");
    expect(safeNext("https://evil.example")).toBe("/");
    expect(safeNext("//evil.example/path")).toBe("/");
    expect(safeNext("/login?next=/x")).toBe("/");
    expect(safeNext(null)).toBe("/");
  });

  it("shows members only what their role allows", async () => {
    mockApi({ ...shellAs("member"), ...EMPTY_DOCS, "GET /taxonomy/domains": { body: { domains: [], max_depth: 5 } } });
    const { router } = renderRoute("/");
    await waitFor(() => expect(router.state.location.pathname).toBe("/ask")); // no analytics overview
    const nav = within(screen.getByRole("navigation", { name: "Workspace" }));
    expect(nav.getByRole("link", { name: "Ask" })).toBeInTheDocument();
    expect(nav.getByRole("link", { name: "History" })).toBeInTheDocument();
    expect(nav.getByRole("link", { name: "Documents" })).toBeInTheDocument();
    for (const hidden of ["Overview", "Pipeline", "Index & Storage", "Taxonomy", "Members"]) {
      expect(nav.queryByRole("link", { name: hidden })).not.toBeInTheDocument();
    }
    expect(screen.queryByText("Index health")).not.toBeInTheDocument();
  });

  it("blocks admin pages for members even by direct URL", async () => {
    mockApi({ ...shellAs("member") });
    renderRoute("/members");
    expect(await screen.findByText("Your role doesn't include this page")).toBeInTheDocument();
  });

  it("hides document management from members", async () => {
    mockApi({ ...shellAs("member"), "GET /documents": { body: { documents: [makeDoc()], total: 1, limit: 25, offset: 0 } }, "GET /taxonomy/domains": { body: { domains: [], max_depth: 5 } }, "GET /taxonomy/document-types": { body: { document_types: [] } } });
    renderRoute("/documents");
    await screen.findByText("policy.txt");
    expect(screen.queryByRole("button", { name: /Upload documents/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Actions for policy.txt" }));
    expect(await screen.findByRole("menuitem", { name: /Open details/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Reindex/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Delete/ })).not.toBeInTheDocument();
  });

  it("owner mode: members upload and manage only their own documents", async () => {
    const permissions = [...makeSession("member").permissions, "manage_documents", "view_ingestion"];
    const docs = [
      makeDoc({ id: "mine", filename: "mine.txt", owner_user_id: "u1", uploaded_by: "member@example.com" }),
      makeDoc({ id: "shared", filename: "shared.txt", owner_user_id: "u9", uploaded_by: "someone@example.com" }),
    ];
    mockApi({
      ...shellAs("member", { document_visibility: "owner", permissions }),
      "GET /documents": { body: { documents: docs, total: 2, limit: 25, offset: 0 } },
      "GET /taxonomy/domains": { body: { domains: [], max_depth: 5 } },
      "GET /taxonomy/document-types": { body: { document_types: [] } },
    });
    renderRoute("/documents");
    await screen.findByText("mine.txt");
    expect(screen.getAllByRole("button", { name: /Upload documents/ }).length).toBeGreaterThan(0);
    expect(screen.getByText(/Uploaded by someone@example.com/)).toBeInTheDocument();
    expect(screen.queryByText(/Uploaded by member@example.com/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Actions for mine.txt" }));
    expect(await screen.findByRole("menuitem", { name: /Delete/ })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: "Actions for shared.txt" }));
    expect(await screen.findByRole("menuitem", { name: /Open details/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Delete/ })).not.toBeInTheDocument();
  });

  it("the password field can be revealed and hidden", async () => {
    mockApi({ ...SHELL, "GET /auth/session": NOT_SIGNED_IN });
    renderRoute("/login");
    const field = await screen.findByLabelText("Password");
    expect(field).toHaveAttribute("type", "password");
    await userEvent.click(screen.getByRole("button", { name: "Show password" }));
    expect(field).toHaveAttribute("type", "text");
    await userEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect(field).toHaveAttribute("type", "password");
  });

  it("switches between workspaces from the account menu", async () => {
    const two = makeSession("tenant_admin", {
      memberships: [{ tenant_id: "default", tenant_name: "Default", role: "tenant_admin" }, { tenant_id: "globex", tenant_name: "Globex", role: "member" }],
    });
    let body: unknown;
    mockApi({
      ...SHELL, ...EMPTY_DOCS,
      "GET /auth/session": { body: two },
      "POST /auth/switch-tenant": (_url, init) => {
        body = JSON.parse(String(init?.body));
        return { body: makeSession("member", { tenant_id: "globex", tenant_name: "Globex" }) };
      },
      "GET /taxonomy/domains": { body: { domains: [], max_depth: 5 } },
    });
    renderRoute("/documents");
    await userEvent.click(await screen.findByRole("button", { name: "Account and workspace" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Globex/ }));
    await waitFor(() => expect(body).toEqual({ tenant_id: "globex" }));
    expect(await screen.findByText("Switched to Globex")).toBeInTheDocument();
  });

  it("signs out", async () => {
    let out = false;
    const calls = mockApi({
      ...SHELL, ...EMPTY_DOCS,
      "GET /auth/session": () => (out ? NOT_SIGNED_IN : { body: makeSession("tenant_admin") }),
      "POST /auth/logout": () => {
        out = true;
        return { status: 204 };
      },
    });
    const { router } = renderRoute("/documents");
    await userEvent.click(await screen.findByRole("button", { name: "Account and workspace" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: /Sign out/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
    const logout = calls.find((c) => c.method === "POST")!;
    expect(logout.url.pathname).toBe("/api/auth/logout");
  });
});
