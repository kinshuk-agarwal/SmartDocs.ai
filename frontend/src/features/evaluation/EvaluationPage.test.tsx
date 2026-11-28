import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it } from "vitest";

import { mockApi, renderRoute, SHELL, shellAs } from "@/test/utils";

const metric = (mean: number | null, n = 1) => ({ mean, n });
const OVERALL = {
  "recall@5": metric(0.5, 2), "recall@10": metric(0.75, 2), "precision@5": metric(0.2, 2),
  "precision@10": metric(0.15, 2), mrr: metric(0.6667, 2), "ndcg@10": metric(0.7, 2),
};
const RUN = {
  id: "run1", status: "succeeded", error: null, actor: "admin@example.com", dataset_name: "seed", dataset_version: "0.1.0",
  dataset_sha256: "a".repeat(64), dataset_purpose: "smoke_test", labels_verified: false, preliminary: true, mode: "corpus",
  embedding_model: "sentence-transformers/all-MiniLM-L6-v2", index_version: "v2", collection_name: "smartdocs_chunks_v2",
  retrieval_config: { strategy: "dense", depth: 10, chunking_strategy: "parent_child:test" },
  query_count: 3, scored_query_count: 2, invalid_query_count: 0, overall: OVERALL,
  started_at: "2026-11-27T10:00:00Z", finished_at: "2026-11-27T10:00:03Z", duration_ms: 3100,
};
const RESULTS = [
  {
    query_id: "q-ack", category: "factual", query: "How quickly must a SEV1 incident be acknowledged?", status: "scored", error: null,
    expected: [{ key: "q-ack#0", document: "runbook", quote: "acknowledged within 5 minutes", grade: 3, note: null, matching_chunk_ids: ["c1"], found_at_rank: 2 }],
    retrieved: [
      { rank: 1, chunk_id: "c9", document_id: "d2", document: "policy", filename: "policy.md", page: null, section_title: "Schedule", distance: 0.41, grade: 0, judgments: [], text: "Audit logs are kept for one year.", truncated: false },
      { rank: 2, chunk_id: "c1", document_id: "d1", document: "runbook", filename: "runbook.md", page: null, section_title: "Severity", distance: 0.45, grade: 3, judgments: ["q-ack#0"], text: "A SEV1 incident must be acknowledged within 5 minutes.", truncated: false },
    ],
    metrics: { "recall@5": 1, "recall@10": 1, "precision@5": 0.2, "precision@10": 0.1, mrr: 0.5, "ndcg@10": 0.63 },
    first_relevant_rank: 2, top_distance: 0.41, latency_ms: 12,
  },
  {
    query_id: "q-none", category: "unanswerable", query: "What is the parental leave policy?", status: "unanswerable", error: null,
    expected: [], retrieved: [], metrics: { "recall@5": null, "recall@10": null, "precision@5": null, "precision@10": null, mrr: null, "ndcg@10": null },
    first_relevant_rank: null, top_distance: 0.9, latency_ms: 9,
  },
];
const DETAIL = {
  ...RUN, results: RESULTS,
  metrics: {
    overall: OVERALL,
    by_category: { factual: { queries: 2, metrics: OVERALL } },
    unanswerable: { queries: 1, returned_results: 1, top_distance: { n: 1, min: 0.9, mean: 0.9, max: 0.9 } },
    answerable_top_distance: { n: 2, min: 0.41, mean: 0.43, max: 0.45 },
    missed_queries: [],
  },
};
const DATASETS = {
  datasets: [
    { name: "seed", valid: true, error: null, version: "0.1.0", purpose: "smoke_test", description: "Smoke test only.", mode: "corpus",
      query_count: 8, categories: { factual: 2 }, corpus_documents: 3, labels_verified: false, unverified_queries: 8, sha256: "a".repeat(64) },
    { name: "broken", valid: false, error: "dataset.json is invalid: queries: field required" },
  ],
};
const API = {
  ...SHELL,
  "GET /evaluations/datasets": { body: DATASETS },
  "GET /evaluations": { body: { runs: [RUN], total: 1, limit: 20, offset: 0 } },
  "GET /evaluations/:id": { body: DETAIL },
};

describe("Evaluation page", () => {
  // Lazy route chunk: load it outside any findBy* wait (see AskPage.test.tsx).
  beforeAll(async () => {
    await import("./EvaluationPage");
  }, 60_000);

  it("shows run history, aggregate metrics and marks preliminary runs", async () => {
    mockApi(API);
    renderRoute("/evaluation");
    expect(await screen.findByText("Preliminary result: not a retrieval baseline")).toBeInTheDocument();
    const [, row] = within(screen.getByRole("table", { name: "Evaluation runs" })).getAllByRole("row");
    expect(row).toHaveTextContent("seed v0.1.0");
    expect(row).toHaveTextContent("Preliminary");
    expect(row).toHaveTextContent("succeeded");
    expect(row).toHaveTextContent("0.667"); // MRR
    const tiles = within(screen.getByRole("group", { name: "Aggregate metrics" }));
    expect(tiles.getByText("Recall@10").closest("div")!.parentElement).toHaveTextContent("0.750");
    expect(tiles.getByText("MRR").closest("div")!.parentElement).toHaveTextContent("0.667over 2 queries");
    expect(screen.getByText("sentence-transformers/all-MiniLM-L6-v2")).toBeInTheDocument();
    expect(screen.getByText(/results were returned for 1 of 1/)).toBeInTheDocument();
    expect(screen.getByText("Dataset broken is invalid")).toBeInTheDocument();
  });

  it("shows expected versus retrieved passages with their relevance", async () => {
    mockApi(API);
    renderRoute("/evaluation?run=run1");
    await userEvent.click(await screen.findByRole("button", { name: /How quickly must a SEV1 incident be acknowledged/ }));
    expect(screen.getByText("acknowledged within 5 minutes")).toBeInTheDocument();
    expect(screen.getByText("retrieved at #2")).toBeInTheDocument();
    const second = screen.getByText("A SEV1 incident must be acknowledged within 5 minutes.").closest("li")!;
    expect(within(second).getByText("#2")).toBeInTheDocument();
    expect(within(second).getByText("Answers")).toBeInTheDocument();
    const first = screen.getByText("Audit logs are kept for one year.").closest("li")!;
    expect(within(first).getByText("Not relevant")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /What is the parental leave policy/ }));
    expect(screen.getByText(/None: no document should answer this question/)).toBeInTheDocument();
  });

  it("requires an explicit opt-in to run unverified labels, then runs the dataset", async () => {
    const calls = mockApi({ ...API, "POST /evaluations": { body: DETAIL } });
    renderRoute("/evaluation");
    const run = await screen.findByRole("button", { name: /Run evaluation/ });
    expect(run).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /unverified labels/ }));
    await userEvent.click(run);
    await screen.findByRole("button", { name: /Run evaluation/ });
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.url.pathname).toMatch(/\/evaluations$/);
  });

  it("is not available to members", async () => {
    mockApi(shellAs("member"));
    renderRoute("/evaluation");
    expect(await screen.findByText("Your role doesn't include this page")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Evaluation" })).not.toBeInTheDocument();
  });
});
