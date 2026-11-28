import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockApi, renderRoute, SHELL, TAXONOMY } from "@/test/utils";

const NOT_SIGNED_IN = { status: 401, body: { detail: "Sign in to continue", code: "not_authenticated" } };
const member = (overrides: Record<string, unknown> = {}) => ({
  membership_id: "m-mia", user_id: "u-mia", email: "mia@example.com", display_name: "Mia", role: "member",
  status: "active", all_domains: false, last_login_at: null, created_at: "2026-11-20T10:00:00Z", ...overrides,
});

describe("Sign-up with admin approval", () => {
  it("requests access from the sign-in page", async () => {
    let sent: Record<string, unknown> | undefined;
    mockApi({
      ...SHELL, "GET /auth/session": NOT_SIGNED_IN,
      "POST /auth/register": (_url, init) => {
        sent = JSON.parse(String(init?.body));
        return { status: 202, body: { message: "Thanks. A workspace administrator will review it." } };
      },
    });
    renderRoute("/login");
    await userEvent.click(await screen.findByRole("button", { name: "Request access" }));
    await userEvent.type(screen.getByLabelText("Name"), "Noor");
    await userEvent.type(screen.getByLabelText("Work e-mail"), "noor@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "a long enough password");
    await userEvent.type(screen.getByLabelText("Confirm password"), "a long enough passwor");
    expect(screen.getByText("The passwords don't match.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Confirm password"), "d");
    await userEvent.click(screen.getByRole("button", { name: /Request access/ }));
    expect(await screen.findByText("Waiting for approval")).toBeInTheDocument();
    expect(sent).toEqual({ email: "noor@example.com", password: "a long enough password", display_name: "Noor" });
  });

  it("lets an admin approve a request with a role, separately from active members", async () => {
    const calls = mockApi({
      ...SHELL, ...TAXONOMY,
      "GET /admin/members": { body: { members: [member(), member({ membership_id: "m-noor", user_id: "u-noor", email: "noor@example.com", display_name: "Noor", status: "pending" })] } },
      "POST /admin/members/:id/approve": { body: member({ membership_id: "m-noor", status: "active", role: "knowledge_manager" }) },
    });
    renderRoute("/members");
    const requests = await screen.findByRole("list", { name: "Access requests" });
    expect(within(requests).getByText("Noor")).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Members" })).queryByText("Noor")).not.toBeInTheDocument();
    await userEvent.click(within(requests).getByRole("combobox", { name: "Role for Noor" }));
    await userEvent.click(await screen.findByRole("option", { name: "Knowledge manager" }));
    await userEvent.click(within(requests).getByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(calls.some((c) => c.url.pathname.endsWith("/m-noor/approve"))).toBe(true));
  });
});

describe("Activity", () => {
  it("shows each member's actions, filterable, for admins", async () => {
    const people = [
      { user_id: "u-mia", membership_id: "m-mia", email: "mia@example.com", display_name: "Mia", role: "member", status: "active",
        last_active_at: "2026-11-28T10:00:00Z", questions: 4, failed_questions: 1, uploads: 2, sign_ins: 3, document_changes: 0 },
    ];
    const events = [
      { at: "2026-11-28T10:00:00Z", kind: "question", title: "Who owns INT-004?", detail: "answered from 3 passage(s)", status: "ok" },
      { at: "2026-11-28T09:58:00Z", kind: "upload", title: "Uploaded notes.md", detail: "notes.md · succeeded", status: "ok" },
      { at: "2026-11-28T09:55:00Z", kind: "sign_in", title: "Signed in", detail: null, status: "ok" },
    ];
    const calls = mockApi({
      ...SHELL,
      "GET /admin/activity": { body: { days: 30, members: people } },
      "GET /admin/activity/:id": (url) => ({ body: {
        member: people[0], next_before: null,
        events: url.searchParams.getAll("kind").length ? events.filter((e) => url.searchParams.getAll("kind").includes(e.kind)) : events,
      } }),
    });
    renderRoute("/activity");
    expect(await screen.findByText("Who owns INT-004?")).toBeInTheDocument();
    expect(screen.getByText("Uploaded notes.md")).toBeInTheDocument();
    expect(screen.getByText(/1 questions failed/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Questions" }));
    await waitFor(() => expect(screen.queryByText("Uploaded notes.md")).not.toBeInTheDocument());
    expect(calls.some((c) => c.url.searchParams.getAll("kind").join() === "question")).toBe(true);
  });
});
