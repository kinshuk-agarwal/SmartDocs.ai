import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";

import { mockApi, renderRoute, SHELL } from "@/test/utils";

const DOCS = { "GET /documents": { body: { documents: [], total: 0, limit: 200, offset: 0 } } };
const source = (rank: number, content: string, extra: Record<string, unknown> = {}) => ({
  rank, content, distance: 0.3,
  metadata: { source: "integrations.md", file_type: "md", document_id: "d1", chunk_id: `c${rank}`, ...extra },
});
const answer = (query: string, text: string, extra: Record<string, unknown> = {}) => ({
  query, answer: text, citations: [1], sources: ["integrations.md"], source_documents: [source(1, "INT-004 carries card payments.")],
  conversation_id: "conv1", ...extra,
});

async function ask(text: string) {
  const box = await screen.findByLabelText("Question");
  await userEvent.type(box, text);
  await userEvent.keyboard("{Enter}");
}

describe("Ask as a chat", () => {
  beforeAll(async () => {
    await import("./AskPage");
  }, 60_000);
  beforeEach(() => window.sessionStorage.clear());

  it("keeps the conversation and sends follow-ups in it, showing how they were understood", async () => {
    const calls = mockApi({
      ...SHELL, ...DOCS,
      "GET /ask": (url) => ({
        body: url.searchParams.get("conversation_id")
          ? answer("tell me more", "INT-004 is the card payments interface owned by the Revenue Systems Team [1].", {
            follow_up: { resolved_query: "What is interface INT-004?", method: "rule", reason: "asks for more detail on the previous answer", document_ids: ["d1"] },
          })
          : answer("What is interface INT-004?", "Card payments [1]."),
      }),
    });
    renderRoute("/ask");
    await ask("What is interface INT-004?");
    expect(await screen.findByText(/Card payments/)).toBeInTheDocument();
    expect(await screen.findByPlaceholderText("Ask a follow-up, or anything else…")).toBeInTheDocument();

    await ask("tell me more");
    expect(await screen.findByText(/owned by the Revenue Systems Team/)).toBeInTheDocument();
    const asks = calls.filter((c) => c.url.pathname.endsWith("/ask"));
    expect(asks[0].url.searchParams.get("new_conversation")).toBe("true");
    expect(asks[1].url.searchParams.get("conversation_id")).toBe("conv1");
    // Both turns stay on screen, oldest first, and the follow-up says what it was read as.
    const log = screen.getByRole("log", { name: "Conversation" });
    const questions = within(log).getAllByText(/^(What is interface INT-004\?|tell me more)$/, { selector: "p" }).map((n) => n.textContent);
    expect(questions).toEqual(["What is interface INT-004?", "tell me more"]);
    expect(within(log).getByText(/Understood as a follow-up/)).toHaveTextContent("What is interface INT-004?");
  });

  it("reopens a saved conversation from the list, marking passages that are no longer available", async () => {
    const turn = (query: string, text: string, src: ReturnType<typeof source>) => ({
      ...answer(query, text), source_documents: [src], asked_at: "2026-11-28T10:00:00Z", k: 4, status: "ok", query_id: query,
    });
    mockApi({
      ...SHELL, ...DOCS,
      "GET /conversations": { body: { conversations: [{ id: "conv1", title: "Card payments", created_at: "2026-11-28T10:00:00Z", updated_at: "2026-11-28T10:01:00Z", turn_count: 2 }], total: 1, limit: 100, offset: 0 } },
      "GET /conversations/:id": { body: {
        id: "conv1", title: "Card payments", created_at: "2026-11-28T10:00:00Z", updated_at: "2026-11-28T10:01:00Z", turn_count: 2,
        turns: [
          turn("What is interface INT-004?", "Card payments [1].", source(1, "INT-004 carries card payments.")),
          turn("Who owns it?", "The Revenue Systems Team [1].", source(1, "", { unavailable: true })),
        ],
      } },
    });
    renderRoute("/ask");
    await userEvent.click(await screen.findByRole("button", { name: /^Card payments/ }));
    const log = await screen.findByRole("log", { name: "Conversation" });
    expect(within(log).getByText("Who owns it?")).toBeInTheDocument();
    const toggles = within(log).getAllByRole("button", { name: /^Sources/ });
    await userEvent.click(toggles[toggles.length - 1]);
    const rows = within(log).getAllByRole("button", { name: "Show passage" });
    await userEvent.click(rows[rows.length - 1]);
    expect(within(log).getByText(/This passage is no longer available/)).toBeInTheDocument();
  });
});
