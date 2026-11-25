import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { mockApi, renderRoute, SHELL } from "@/test/utils";

const ANSWER = {
  query: "What does onboarding require?",
  answer: "Vendors must complete the registration form [1] and get approval above ten thousand dollars [2].",
  sources: ["Vendor_Onboarding_Guide.md", "Procurement_Policy.txt"],
  source_documents: [
    { rank: 1, content: "Vendor onboarding requires completion of the registration form.", distance: 0.3241,
      metadata: { source: "Vendor_Onboarding_Guide.md", file_type: "md", document_id: "d1", version_number: 2, chunk_index: 0, index_version: "v2", embedding_model: "sentence-transformers/all-MiniLM-L6-v2" } },
    { rank: 2, content: "Purchases above ten thousand dollars require approval.", distance: 0.61,
      metadata: { source: "Procurement_Policy.txt", file_type: "txt", document_id: "d2", version_number: 1, chunk_index: 3, page: 5, index_version: "v2", embedding_model: "sentence-transformers/all-MiniLM-L6-v2" } },
  ],
};

const doc = (id: string, filename: string) => ({
  id, filename, file_type: filename.split(".").pop(), status: "indexed", chunk_count: 3, indexed_chunk_count: 3,
  latest_version_number: 1, current_version_id: `${id}-v1`, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z", deleted_at: null,
});
const AREAS = {
  "GET /taxonomy/domains": {
    body: {
      max_depth: 5,
      domains: [
        { id: "dom-arch", key: "architectural", name: "Architectural", description: null, aliases: [], parent_id: null, enabled: true, effective_enabled: true, position: 0, depth: 1, path: ["Architectural"], template_key: null, external_id: null, document_count: 3, subdomain_count: 0, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" },
        { id: "dom-sec", key: "security_and_compliance", name: "Security & Compliance", description: null, aliases: ["security"], parent_id: null, enabled: true, effective_enabled: true, position: 1, depth: 1, path: ["Security & Compliance"], template_key: null, external_id: null, document_count: 1, subdomain_count: 0, created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" },
      ],
    },
  },
};
const DOCS = { "GET /documents": { body: { documents: [doc("d1", "Resume.pdf"), doc("d2", "Neuron_Paper.pdf")], total: 2, limit: 200, offset: 0 } } };

async function ask(question: string) {
  await userEvent.type(await screen.findByRole("textbox", { name: "Question" }), question);
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
}

describe("Ask workspace", () => {
  it("shows the answer with citations, sources, passages and real retrieval details", async () => {
    const calls = mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: ANSWER } });
    renderRoute("/ask");
    await ask("What does onboarding require?");
    expect(await screen.findByText("Searched all documents")).toBeInTheDocument();

    expect(await screen.findByRole("button", { name: /Citation 1: Vendor_Onboarding_Guide\.md/ })).toBeInTheDocument();
    const askCall = calls.find((c) => c.url.pathname.endsWith("/ask"))!;
    expect(askCall.url.searchParams.get("query")).toBe("What does onboarding require?");
    expect(askCall.url.searchParams.get("k")).toBe("3");

    const sources = screen.getAllByRole("listitem").filter((li) => li.id.startsWith("source-"));
    expect(sources).toHaveLength(2);
    expect(within(sources[1]).getByText("v1 · p. 5 · chunk #3")).toBeInTheDocument();
    expect(within(sources[0]).getByText("0.324")).toBeInTheDocument();
    expect(within(sources[0]).getByRole("link", { name: "Vendor_Onboarding_Guide.md" })).toHaveAttribute("href", "/documents/d1");
    // Distances are labelled as distances, never as confidence or similarity scores.
    expect(screen.queryByText(/confidence/i)).toBeNull();
    expect(screen.queryByText(/similarity/i)).toBeNull();

    // Retrieval rail is computed from the response + system info + index stats.
    expect(screen.getByText("Passages retrieved").nextSibling).toHaveTextContent("2");
    expect(screen.getByText("Embedding dimensions").nextSibling).toHaveTextContent("384");

    await userEvent.click(screen.getByRole("tab", { name: /Key passages/ }));
    expect(screen.getByText("Purchases above ten thousand dollars require approval.")).toBeInTheDocument();
  });

  it("shows the server-measured trace of the answer", async () => {
    const traced = { ...ANSWER, query_id: "q1", trace: { embed_ms: 4, search_ms: 7, hydrate_ms: 2, generate_ms: 310, total_ms: 330, retrieved: 6, authorized: 2, excerpts: 1, answer_context: "parent" } };
    mockApi({ ...SHELL, ...DOCS, ...AREAS, "GET /ask": { body: traced } });
    renderRoute("/ask");
    await userEvent.click(await screen.findByRole("tab", { name: /Trace/ }));
    expect(screen.getByText("Ask a question to see how it was answered.")).toBeInTheDocument();
    await ask("how?");
    await screen.findByText(/Answer draws on|Vector search|Model output/);
    await userEvent.click(screen.getByRole("tab", { name: /Trace/ }));
    expect(await screen.findByText("Vector search")).toBeInTheDocument();
    expect(screen.getByText("310 ms")).toBeInTheDocument();
    expect(screen.getByText("Passages you may read").nextElementSibling).toHaveTextContent("2");
    expect(screen.getByText("Sections (parent chunks)")).toBeInTheDocument();
  });

  it("shows the knowledge areas of the question and answer, and scopes by area", async () => {
    const withAreas = {
      ...ANSWER, query_id: "q2",
      knowledge_areas: {
        detected: [{ domain_id: "dom-sec", key: "security_and_compliance", name: "Security & Compliance", path: ["Security & Compliance"], matched: "security" }],
        sources: [{ domain_id: "dom-arch", key: "architectural", name: "Architectural", path: ["Architectural"], excerpts: 1 }],
        scope: null,
      },
    };
    const calls = mockApi({ ...SHELL, ...DOCS, ...AREAS, "GET /ask": { body: withAreas } });
    renderRoute("/ask");
    expect(await screen.findByText("Your knowledge areas")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Architectural.*3 docs/ })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: /Security & Compliance/ }));
    await ask("what is our security policy?");
    const chips = await screen.findByLabelText("Knowledge areas");
    expect(chips).toHaveTextContent("Question mentions");
    expect(chips).toHaveTextContent("Security & Compliance");
    expect(chips).toHaveTextContent("Answer draws on");
    const askCall = calls.find((c) => c.url.pathname.endsWith("/ask"))!;
    expect(askCall.url.searchParams.get("domain_id")).toBe("dom-sec");
  });

  it("explains provider failures with the backend code and an actionable hint", async () => {
    mockApi({ ...SHELL, ...DOCS, "GET /ask": { status: 502, body: { detail: "LLM provider error: the language model failed to generate an answer", code: "llm_provider_error" } } });
    renderRoute("/ask");
    await ask("anything");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("LLM provider error");
    expect(alert).toHaveTextContent("Check that Ollama is running");
    expect(alert).toHaveTextContent("llm_provider_error");
  });

  it("says plainly when nothing was retrieved", async () => {
    mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: { query: "x", answer: "I couldn't find any relevant information in the uploaded documents.", sources: [], source_documents: [] } } });
    renderRoute("/ask");
    await ask("x");
    expect(await screen.findByText(/No passage you have access to matched this question/)).toBeInTheDocument();
  });

  it("renders untrusted passage content as text", async () => {
    const hostile = { ...ANSWER, source_documents: [{ ...ANSWER.source_documents[0], content: "<script>alert(1)</script><img src=x onerror=alert(2)>" }] };
    mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: hostile } });
    const { container } = renderRoute("/ask");
    await ask("q");
    await userEvent.click(await screen.findByRole("button", { name: "Show passage" }));
    expect(screen.getByText("<script>alert(1)</script><img src=x onerror=alert(2)>")).toBeInTheDocument();
    expect(container.querySelector("img, script")).toBeNull();
  });

  it("restricts the question to the documents picked in the composer", async () => {
    const calls = mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: { ...ANSWER, document_ids: ["d1"] } } });
    renderRoute("/ask");
    await userEvent.click(await screen.findByRole("button", { name: "Documents to search: All documents" }));
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: /Resume\.pdf/ }));
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Documents to search: Resume.pdf" })).toBeInTheDocument();

    await ask("Summarize this document");
    await screen.findByRole("button", { name: /Citation 1/ });
    const askCall = calls.find((c) => c.url.pathname.endsWith("/ask"))!;
    expect(askCall.url.searchParams.getAll("document_id")).toEqual(["d1"]);
    expect(screen.getByText("Searched only")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Resume.pdf" })).toHaveAttribute("href", "/documents/d1");

    // Clearing the scope searches everything again.
    await userEvent.click(screen.getByRole("button", { name: "Search all documents" }));
    expect(screen.getByRole("button", { name: "Documents to search: All documents" })).toBeInTheDocument();
  });

  it("preselects documents from the link and drops ones that are not indexed", async () => {
    const calls = mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: ANSWER } });
    renderRoute("/ask?document=d2&document=gone");
    expect(await screen.findByRole("button", { name: "Documents to search: Neuron_Paper.pdf" })).toBeInTheDocument();
    await ask("What is this paper about?");
    await screen.findByRole("button", { name: /Citation 1/ });
    expect(calls.find((c) => c.url.pathname.endsWith("/ask"))!.url.searchParams.getAll("document_id")).toEqual(["d2"]);
  });

  it("marks which sources the answer actually cites", async () => {
    mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: { ...ANSWER, answer: "Registration is required [1].", citations: [1] } } });
    renderRoute("/ask");
    await ask("q");
    await screen.findByRole("button", { name: /Citation 1/ });
    const sources = screen.getAllByRole("listitem").filter((li) => li.id.startsWith("source-"));
    expect(within(sources[0]).getByText("Cited")).toBeInTheDocument();
    expect(within(sources[1]).getByText("Not cited")).toBeInTheDocument();
    expect(screen.getByText("Passages cited").nextSibling).toHaveTextContent("1");
  });

  it("says so when the model cited nothing, without inventing citations", async () => {
    mockApi({ ...SHELL, ...DOCS, "GET /ask": { body: { ...ANSWER, answer: "Registration is required.", citations: [] } } });
    renderRoute("/ask");
    await ask("q");
    expect(await screen.findByText(/didn't cite specific passages/)).toBeInTheDocument();
    expect(screen.queryByText("Cited")).toBeNull();
    expect(screen.getAllByText("Not cited")).toHaveLength(2);
  });
});
