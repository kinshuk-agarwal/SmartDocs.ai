import { AlertTriangle, ChevronDown, ChevronRight, FlaskConical, Loader2, Play } from "lucide-react";
import * as React from "react";
import { useSearchParams } from "react-router";

import {
  ApiErrorText, Banner, EmptyState, ErrorState, KeyValueList, PageHeader, SectionCard, StatTile, Timestamp,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/overlays";
import { Badge, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type {
  EvaluationQueryOut, EvaluationRunDetail, EvaluationRunSummary, ExpectedPassage, MetricValue, RetrievedPassage,
} from "@/lib/api/types";
import { formatDuration } from "@/lib/format";
import { useEvalDatasets, useEvaluation, useEvaluations, useRunEvaluation } from "@/lib/hooks";
import { cn } from "@/lib/utils";

const METRICS = [
  { key: "recall@5", label: "Recall@5" },
  { key: "recall@10", label: "Recall@10" },
  { key: "precision@5", label: "Precision@5" },
  { key: "precision@10", label: "Precision@10" },
  { key: "mrr", label: "MRR" },
  { key: "ndcg@10", label: "nDCG@10" },
] as const;

const GRADE_LABEL: Record<number, string> = { 3: "Answers", 2: "Relevant", 1: "Partial", 0: "Not relevant" };

const fmt = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toFixed(3));

export function EvaluationPage() {
  const [params, setParams] = useSearchParams();
  const selectedId = params.get("run");
  const runs = useEvaluations(20, 0);
  const selected = useEvaluation(selectedId ?? runs.data?.runs[0]?.id ?? null);

  return (
    <>
      <PageHeader
        title="Evaluation"
        description="Measures the dense retrieval step against labelled questions. Separate from Ask: no answers are generated and nothing is added to query history."
      />
      <RunPanel onRan={(id) => setParams({ run: id })} />

      <SectionCard title="Runs" description="Most recent first. Select a run to see its metrics and passages." className="mb-6" flush>
        {runs.isError ? <div className="px-5 pb-5"><ErrorState compact error={runs.error} onRetry={() => runs.refetch()} /></div>
          : !runs.data ? <div className="px-5 pb-5"><Skeleton className="h-24" /></div>
          : runs.data.runs.length === 0 ? <EmptyState icon={<FlaskConical />} title="No evaluation runs yet" description="Choose a dataset above and run it." />
          : <RunTable runs={runs.data.runs} selectedId={selected.data?.id ?? null} onSelect={(id) => setParams({ run: id })} />}
      </SectionCard>

      {selected.isError ? <ErrorState error={selected.error} onRetry={() => selected.refetch()} />
        : selected.data ? <RunDetail run={selected.data} /> : selected.isLoading ? <Skeleton className="h-72" /> : null}
    </>
  );
}

function RunPanel({ onRan }: { onRan: (id: string) => void }) {
  const datasets = useEvalDatasets();
  const run = useRunEvaluation();
  const valid = (datasets.data?.datasets ?? []).filter((d) => d.valid);
  const invalid = (datasets.data?.datasets ?? []).filter((d) => !d.valid);
  const [name, setName] = React.useState<string>("");
  const [allowUnverified, setAllowUnverified] = React.useState(false);
  const current = valid.find((d) => d.name === name) ?? valid[0];
  const needsOverride = !!current && current.labels_verified === false;

  return (
    <SectionCard title="Run an evaluation" className="mb-6">
      {datasets.isError ? <ErrorState compact error={datasets.error} onRetry={() => datasets.refetch()} />
        : !datasets.data ? <Skeleton className="h-10" />
        : valid.length === 0 ? <p className="text-[13px] text-ink-muted">No valid dataset found on the server (evaluation/datasets).</p>
        : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-3">
              <Select
                ariaLabel="Dataset"
                prefix="Dataset"
                value={current?.name ?? ""}
                onValueChange={(v) => { setName(v); setAllowUnverified(false); }}
                options={valid.map((d) => ({ value: d.name, label: `${d.name} v${d.version}` }))}
              />
              {needsOverride && (
                <label className="flex items-center gap-2 text-[13px] text-ink-secondary">
                  <input type="checkbox" checked={allowUnverified} onChange={(e) => setAllowUnverified(e.target.checked)} />
                  Run with unverified labels (result is preliminary)
                </label>
              )}
              <Button
                onClick={() => current && run.mutate({ dataset: current.name, allowUnverified }, { onSuccess: (r) => onRan(r.id) })}
                disabled={!current || run.isPending || (needsOverride && !allowUnverified)}
              >
                {run.isPending ? <><Loader2 className="animate-spin" /> Running…</> : <><Play /> Run evaluation</>}
              </Button>
            </div>
            {current && (
              <p className="text-[12.5px] text-ink-muted">
                {current.query_count} queries · {current.mode === "corpus" ? `own corpus of ${current.corpus_documents} documents (never your uploads)` : "runs on this workspace's documents"}
                {" · "}{current.purpose === "smoke_test" ? "smoke test" : "benchmark"}
                {current.unverified_queries ? ` · ${current.unverified_queries} queries with unverified labels` : " · labels verified"}
                {current.description && <><br />{current.description}</>}
              </p>
            )}
            {run.isError && <Banner tone="bad" title="The evaluation could not run"><ApiErrorText error={run.error} /></Banner>}
            {invalid.map((d) => <Banner key={d.name} tone="warn" title={`Dataset ${d.name} is invalid`}>{d.error}</Banner>)}
          </div>
        )}
    </SectionCard>
  );
}

function RunTable({ runs, selectedId, onSelect }: { runs: EvaluationRunSummary[]; selectedId: string | null; onSelect: (id: string) => void }) {
  return (
    <Table aria-label="Evaluation runs">
      <TableHeader>
        <TableRow>
          <TableHead>Started</TableHead><TableHead>Dataset</TableHead><TableHead>Status</TableHead>
          <TableHead className="text-right">Recall@10</TableHead><TableHead className="text-right">MRR</TableHead>
          <TableHead className="text-right">nDCG@10</TableHead><TableHead className="text-right">Duration</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {runs.map((r) => (
          <TableRow key={r.id} data-state={r.id === selectedId ? "selected" : undefined} className="cursor-pointer" onClick={() => onSelect(r.id)}>
            <TableCell>
              <button type="button" className="text-left hover:underline" onClick={() => onSelect(r.id)} aria-label={`Open run ${r.id}`}>
                <Timestamp value={r.started_at} />
              </button>
            </TableCell>
            <TableCell>
              {r.dataset_name} <span className="text-ink-muted">v{r.dataset_version}</span>
              {r.preliminary && <Badge variant="muted" size="sm" className="ml-2">Preliminary</Badge>}
            </TableCell>
            <TableCell><RunStatus status={r.status} /></TableCell>
            <TableCell className="text-right tabular">{fmt(r.overall?.["recall@10"]?.mean)}</TableCell>
            <TableCell className="text-right tabular">{fmt(r.overall?.mrr?.mean)}</TableCell>
            <TableCell className="text-right tabular">{fmt(r.overall?.["ndcg@10"]?.mean)}</TableCell>
            <TableCell className="text-right tabular">{formatDuration(r.duration_ms)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function RunStatus({ status }: { status: string }) {
  const variant = status === "succeeded" ? "brand" : "outline";
  return <Badge variant={variant} size="sm" className={cn(status === "failed" && "text-bad-ink")}>{status}</Badge>;
}

function RunDetail({ run }: { run: EvaluationRunDetail }) {
  const metrics = run.metrics as RunMetrics | null | undefined;
  return (
    <div className="space-y-6">
      {run.preliminary && (
        <Banner tone="warn" icon={<AlertTriangle />} title="Preliminary result: not a retrieval baseline">
          {run.dataset_purpose === "smoke_test" ? "This dataset only smoke-tests the evaluation pipeline. " : ""}
          {!run.labels_verified ? "Some relevance labels were not verified when this run executed." : ""}
        </Banner>
      )}
      {run.status === "failed" && <Banner tone="bad" title="This run failed">{run.error}</Banner>}

      <div role="group" aria-label="Aggregate metrics" className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        {METRICS.map((m) => {
          const v = run.overall?.[m.key] as MetricValue | undefined;
          return <StatTile key={m.key} label={m.label} value={fmt(v?.mean)} hint={v ? `over ${v.n} quer${v.n === 1 ? "y" : "ies"}` : undefined} />;
        })}
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <SectionCard title="What was measured">
          <KeyValueList items={[
            { label: "Dataset", value: `${run.dataset_name} v${run.dataset_version} (${run.dataset_purpose === "smoke_test" ? "smoke test" : "benchmark"})` },
            { label: "Dataset sha256", value: run.dataset_sha256.slice(0, 16), mono: true },
            { label: "Mode", value: run.mode === "corpus" ? "Dataset corpus (evaluation tenant)" : "This workspace" },
            { label: "Embedding model", value: run.embedding_model, mono: true },
            { label: "Index version", value: run.index_version },
            { label: "Collection", value: run.collection_name, mono: true },
            { label: "Retrieval", value: `${String(run.retrieval_config.strategy)}, top ${String(run.retrieval_config.depth)}` },
            { label: "Chunking", value: String(run.retrieval_config.chunking_strategy ?? "—"), mono: true },
            { label: "Queries", value: `${run.query_count} (${run.scored_query_count} scored, ${run.invalid_query_count} with label errors)` },
            { label: "Ran by", value: run.actor },
            { label: "Duration", value: formatDuration(run.duration_ms) },
          ]} />
        </SectionCard>
        <SectionCard title="By category" flush>
          {metrics && Object.keys(metrics.by_category).length > 0 ? (
            <Table>
              <TableHeader><TableRow>
                <TableHead>Category</TableHead><TableHead className="text-right">Queries</TableHead>
                <TableHead className="text-right">Recall@10</TableHead><TableHead className="text-right">MRR</TableHead><TableHead className="text-right">nDCG@10</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {Object.entries(metrics.by_category).map(([category, c]) => (
                  <TableRow key={category}>
                    <TableCell>{category.replace("_", " ")}</TableCell>
                    <TableCell className="text-right tabular">{c.queries}</TableCell>
                    <TableCell className="text-right tabular">{fmt(c.metrics["recall@10"]?.mean)}</TableCell>
                    <TableCell className="text-right tabular">{fmt(c.metrics.mrr?.mean)}</TableCell>
                    <TableCell className="text-right tabular">{fmt(c.metrics["ndcg@10"]?.mean)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : <p className="px-5 pb-5 text-[13px] text-ink-muted">No scored queries.</p>}
          {metrics && metrics.unanswerable.queries > 0 && (
            <p className="border-t border-border px-5 py-3 text-[12.5px] text-ink-muted">
              Unanswerable: results were returned for {metrics.unanswerable.returned_results} of {metrics.unanswerable.queries} (dense retrieval does not abstain).
              Top distance {fmt(metrics.unanswerable.top_distance.mean)} on average, vs {fmt(metrics.answerable_top_distance.mean)} for answerable queries.
            </p>
          )}
        </SectionCard>
      </div>

      <SectionCard title="Queries" description="Expected passages (from the labels) next to what retrieval returned, with each passage's relevance grade." flush>
        <ul className="divide-y divide-border">
          {run.results.map((q) => <QueryRow key={q.query_id} q={q} />)}
        </ul>
      </SectionCard>
    </div>
  );
}

interface RunMetrics {
  by_category: Record<string, { queries: number; metrics: Record<string, MetricValue> }>;
  unanswerable: { queries: number; returned_results: number; top_distance: { mean: number | null } };
  answerable_top_distance: { mean: number | null };
}

function QueryRow({ q }: { q: EvaluationQueryOut }) {
  const [open, setOpen] = React.useState(false);
  const statusLabel = q.status === "scored" ? (q.first_relevant_rank ? `first relevant at #${q.first_relevant_rank}` : "no relevant passage in top 10")
    : q.status === "unanswerable" ? "unanswerable (no metrics)" : "label error";
  return (
    <li>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex w-full items-start gap-3 px-5 py-3 text-left hover:bg-subtle/60">
        {open ? <ChevronDown className="mt-0.5 size-4 shrink-0 text-ink-muted" /> : <ChevronRight className="mt-0.5 size-4 shrink-0 text-ink-muted" />}
        <span className="min-w-0 flex-1">
          <span className="block text-[13.5px] text-ink">{q.query}</span>
          <span className="mt-0.5 block text-[12px] text-ink-muted">
            {q.query_id} · {q.category.replace("_", " ")} · {statusLabel}
          </span>
        </span>
        <span className="shrink-0 text-right text-[12px] tabular text-ink-secondary">
          {q.status === "scored" && <>R@10 {fmt(q.metrics["recall@10"])} · nDCG {fmt(q.metrics["ndcg@10"])}</>}
          {q.status === "invalid_labels" && <Badge variant="outline" size="sm" className="text-warn-ink">Label error</Badge>}
        </span>
      </button>
      {open && (
        <div className="grid gap-4 px-5 pb-5 lg:grid-cols-2">
          {q.error && <div className="lg:col-span-2"><Banner tone="warn" title="Labels could not be resolved">{q.error}</Banner></div>}
          <div>
            <h3 className="mb-2 text-[12.5px] font-semibold text-ink-secondary">Expected passages</h3>
            {q.expected.length === 0 ? <p className="text-[13px] text-ink-muted">None: no document should answer this question.</p> : (
              <ol className="space-y-2">{q.expected.map((e) => <ExpectedItem key={e.key} e={e} />)}</ol>
            )}
          </div>
          <div>
            <h3 className="mb-2 text-[12.5px] font-semibold text-ink-secondary">Retrieved (top {q.retrieved.length})</h3>
            <ol className="space-y-2">{q.retrieved.map((p) => <RetrievedItem key={`${p.rank}-${p.chunk_id}`} p={p} />)}</ol>
          </div>
        </div>
      )}
    </li>
  );
}

function GradeBadge({ grade }: { grade: number }) {
  return <Badge size="sm" variant={grade >= 2 ? "brand" : grade === 1 ? "outline" : "muted"}>{GRADE_LABEL[grade] ?? grade}</Badge>;
}

function ExpectedItem({ e }: { e: ExpectedPassage }) {
  return (
    <li className="rounded-md border border-border px-3 py-2 text-[13px]">
      <div className="mb-1 flex flex-wrap items-center gap-2 text-[12px] text-ink-muted">
        <GradeBadge grade={e.grade} /> <span>{e.document}</span>
        <span className={cn("ml-auto", e.found_at_rank ? "text-good-ink" : "text-bad-ink")}>
          {e.found_at_rank ? `retrieved at #${e.found_at_rank}` : "not retrieved"}
        </span>
      </div>
      <q className="text-ink">{e.quote}</q>
    </li>
  );
}

function RetrievedItem({ p }: { p: RetrievedPassage }) {
  return (
    <li className={cn("rounded-md border px-3 py-2 text-[13px]", p.grade > 0 ? "border-brand/30" : "border-border")}>
      <div className="mb-1 flex flex-wrap items-center gap-2 text-[12px] text-ink-muted">
        <span className="font-semibold text-ink">#{p.rank}</span> <GradeBadge grade={p.grade} />
        <span className="truncate">{p.document}{p.page ? ` · p. ${p.page}` : ""}{p.section_title ? ` · ${p.section_title}` : ""}</span>
        <span className="ml-auto tabular">distance {p.distance.toFixed(3)}</span>
      </div>
      <p className="line-clamp-3 text-ink-secondary">{p.text}{p.truncated ? "…" : ""}</p>
    </li>
  );
}
