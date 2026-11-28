import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { INDEX_STATS, mockApi, renderRoute, SHELL } from "@/test/utils";

const node = (id: string, label: string, status: string, extra: Record<string, unknown> = {}) => ({
  id, label, role: `${label} role`, pipelines: ["ingestion", "query"], optional: false, status,
  summary: `${label} summary`, checks: [], errors: [], ...extra,
});
const edge = (id: string, source: string, target: string, label: string, extra: Record<string, unknown> = {}) => ({
  id, source, target, label, pipeline: id.startsWith("i:") ? "ingestion" : "query", enabled: true, traffic: 0, note: null, ...extra,
});

function topology(llmStatus: "down" | "ok") {
  return {
    generated_at: "2026-11-27T10:00:00Z", window_hours: 24, refresh_seconds: 1,
    nodes: [
      node("frontend", "React frontend", "ok"),
      node("api", "FastAPI backend", "ok"),
      node("auth", "Authentication", "ok"),
      node("worker", "Ingestion worker", "inactive", { optional: true, pipelines: ["ingestion"], summary: "Not used: ingestion runs inside the API process (INGESTION_MODE=inline)" }),
      node("extraction", "Extraction & chunking", "ok", { pipelines: ["ingestion"] }),
      node("chroma", "Chroma", "ok", { checks: [{ label: "SQL and Chroma agree", value: "yes", status: "ok" }] }),
      node("orchestration", "Query orchestration", "ok", { pipelines: ["query"] }),
      node("answer", "Answer generation", "ok", { pipelines: ["query"] }),
      node("llm", "LLM", llmStatus, {
        pipelines: ["query"],
        summary: llmStatus === "down" ? "Ollama server unreachable (URLError)" : "1 use(s) in 24 h, 0 failed",
        checks: [{ label: "Live probe", value: llmStatus === "down" ? "Ollama server unreachable" : "Ollama reachable", status: llmStatus }],
        errors: llmStatus === "down" ? [{ at: "2026-11-27T09:59:00Z", source: "question", message: "llm_provider_error in rag_pipeline.generate_answer (RuntimeError)" }] : [],
      }),
    ],
    edges: [
      edge("i:frontend-api", "frontend", "api", "upload", { traffic: 3 }),
      edge("i:api-worker", "api", "worker", "job via SQL queue", { enabled: false, note: "INGESTION_MODE=inline: the API runs the pipeline itself" }),
      edge("i:api-extraction", "api", "extraction", "inline pipeline", { traffic: 3 }),
      edge("q:frontend-api", "frontend", "api", "question", { traffic: 5 }),
      edge("q:auth-orchestration", "auth", "orchestration", "authorized scope", { traffic: 5 }),
      edge("q:answer-llm", "answer", "llm", "prompt with excerpts", { traffic: 4 }),
    ],
  };
}

describe("System health topology", () => {
  it("draws both pipelines from live statuses, highlights the failed component and refreshes itself", async () => {
    let calls = 0;
    mockApi({ ...SHELL, "GET /system/topology": () => ({ body: topology(++calls < 2 ? "down" : "ok") }) });
    renderRoute("/system");

    expect(await screen.findByRole("group", { name: "Ingestion pipeline topology" })).toBeInTheDocument();
    const query = screen.getByRole("group", { name: "Query pipeline topology" });
    const llm = within(query).getByRole("button", { name: /^LLM: Failed/ });
    expect(llm).toHaveAttribute("data-status", "down");
    expect(screen.getByRole("alert")).toHaveTextContent("1 component failed");

    // Optional and turned off: grey "Inactive (optional)", not a failure; its connection is marked not in use.
    const ingestion = screen.getByRole("group", { name: "Ingestion pipeline topology" });
    expect(within(ingestion).getByRole("button", { name: /^Ingestion worker: Inactive \(optional\)/ })).toHaveAttribute("data-status", "inactive");
    expect(ingestion.querySelector('[data-edge="i:api-worker"]')).toHaveAttribute("data-enabled", "false");
    // Only reported connections are drawn: the worker is not in the query pipeline.
    expect(within(query).queryByRole("button", { name: /Ingestion worker/ })).not.toBeInTheDocument();

    // Refreshed automatically at the server's interval: the LLM recovers.
    await waitFor(() => expect(within(screen.getByRole("group", { name: "Query pipeline topology" }))
      .getByRole("button", { name: /^LLM: Healthy/ })).toBeInTheDocument(), { timeout: 4000 });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("inspects a component: checks, dependencies and recent errors", async () => {
    mockApi({ ...SHELL, "GET /system/topology": { body: { ...topology("down"), refresh_seconds: 600 } } });
    renderRoute("/system");
    const query = await screen.findByRole("group", { name: "Query pipeline topology" });
    await userEvent.click(within(query).getByRole("button", { name: /^LLM: Failed/ }));

    const panel = screen.getByRole("region", { name: "LLM details" });
    expect(within(panel).getByText("Ollama server unreachable")).toBeInTheDocument();
    expect(within(panel).getByText("llm_provider_error in rag_pipeline.generate_answer (RuntimeError)")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: /Answer generation/ })).toHaveTextContent("query: prompt with excerpts · 4 in 24 h");

    // Following a dependency selects that component.
    await userEvent.click(within(panel).getByRole("button", { name: /Answer generation/ }));
    expect(screen.getByRole("region", { name: "Answer generation details" })).toBeInTheDocument();
  });

  it("keeps the index consistency check and full verification in the Chroma inspector", async () => {
    mockApi({
      ...SHELL,
      "GET /system/topology": { body: { ...topology("ok"), refresh_seconds: 600 } },
      "GET /index/stats": (url) => ({ body: url.searchParams.get("verify") === "true"
        ? { ...INDEX_STATS, missing_in_chroma_count: 0, orphaned_in_chroma_count: 0, missing_in_chroma: [], orphaned_in_chroma: [] }
        : INDEX_STATS }),
    });
    renderRoute("/index"); // the old address opens Chroma in System health
    const panel = await screen.findByRole("region", { name: "Chroma details" });
    await userEvent.click(within(panel).getByRole("button", { name: "Run full verification" }));
    expect(await within(panel).findByText("Missing in Chroma")).toBeInTheDocument();
    expect(within(panel).getByText("Orphaned in Chroma")).toBeInTheDocument();
  });
});
