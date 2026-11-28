/**
 * System health: a live service topology of SmartDocs (replaces the former Index & Storage page).
 * Statuses come from GET /system/topology (live probes and recorded activity) and refresh
 * automatically. Click a component to inspect its checks, dependencies and recent errors. The
 * SQL-vs-Chroma consistency check and full verification are in the Chroma inspector.
 */
import { ArrowDownLeft, ArrowUpRight, Loader2, RefreshCw, ScanSearch } from "lucide-react";
import * as React from "react";
import { useSearchParams } from "react-router";

import { Banner, ErrorState, KeyValueList, PageHeader, SectionCard, StatusBadge, Timestamp, ToneDot } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Badge, Skeleton } from "@/components/ui/primitives";
import type { ServiceTopology, TopologyEdge, TopologyNode } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import { useIndexStats, useTopology } from "@/lib/hooks";
import { humanize, TONE_CLASSES } from "@/lib/status";
import { cn } from "@/lib/utils";

import { HEALTH, TopologyDiagram } from "./TopologyDiagram";

type Pipeline = "ingestion" | "query";

export function SystemHealthPage() {
  const topo = useTopology();
  const [params, setParams] = useSearchParams();
  const selected = params.get("component");
  /** Select (or, when already selected, deselect) a component; ``from`` is the diagram clicked in. */
  const select = React.useCallback((id: string | null, from?: Pipeline) => {
    setParams((p) => {
      const next = new URLSearchParams(p);
      if (id && id !== p.get("component")) {
        next.set("component", id);
        if (from) next.set("in", from);
      } else {
        next.delete("component");
        next.delete("in");
      }
      return next;
    }, { replace: true });
  }, [setParams]);
  const data = topo.data;
  const node = data?.nodes.find((n) => n.id === selected) ?? null;
  // The inspector opens under the diagram it was selected in (else the first one showing it).
  const where: Pipeline | null = !node ? null
    : params.get("in") === "query" && node.pipelines.includes("query") ? "query"
      : params.get("in") === "ingestion" && node.pipelines.includes("ingestion") ? "ingestion"
        : node.pipelines[0] ?? "query";
  const inspector = node && data ? <Inspector node={node} data={data} onSelect={(id) => select(id, where ?? undefined)} /> : null;

  return (
    <>
      <PageHeader
        title="System health"
        description="Live service topology: every component's health from runtime probes and the last 24 hours of recorded activity. Select a component to inspect it."
        meta={data && (
          <span className="inline-flex items-center gap-1.5">
            {topo.isFetching ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
            Updated <Timestamp value={data.generated_at} /> · refreshes every {data.refresh_seconds} s
          </span>
        )}
        actions={
          <Button variant="outline" onClick={() => topo.refetch()} disabled={topo.isFetching}>
            <RefreshCw className={cn(topo.isFetching && "animate-spin")} /> Refresh now
          </Button>
        }
      />

      {topo.isError && !data ? <ErrorState error={topo.error} onRetry={() => topo.refetch()} title="System health unavailable" /> : !data ? (
        <div className="space-y-6"><Skeleton className="h-16" /><Skeleton className="h-72" /><Skeleton className="h-72" /></div>
      ) : (
        <>
          {topo.isError && (
            <Banner tone="warn" className="mb-4" title="Could not refresh">
              The API did not answer the last health request. Showing the result from <Timestamp value={data.generated_at} />.
            </Banner>
          )}
          <Overall data={data} onSelect={select} />
          <Legend />
          <div className="space-y-6">
            <SectionCard title="Ingestion pipeline" description="Upload → extraction and chunking → embeddings, vectors, chunks and the knowledge graph. Numbers on connections: flows in the last 24 h. Select a component to inspect it.">
              <TopologyDiagram pipeline="ingestion" nodes={data.nodes} edges={data.edges} selected={selected} onSelect={(id) => select(id, "ingestion")} windowHours={data.window_hours} />
            </SectionCard>
            {where === "ingestion" && inspector}
            <SectionCard title="Query pipeline" description="Question → orchestration → dense, BM25 and graph retrieval → fused passages → grounded answer.">
              <TopologyDiagram pipeline="query" nodes={data.nodes} edges={data.edges} selected={selected} onSelect={(id) => select(id, "query")} windowHours={data.window_hours} />
            </SectionCard>
            {where === "query" && inspector}
            <ComponentTable nodes={data.nodes} selected={selected} onSelect={(id) => select(id)} />
          </div>
        </>
      )}
    </>
  );
}

function Overall({ data, onSelect }: { data: ServiceTopology; onSelect: (id: string) => void }) {
  const down = data.nodes.filter((n) => n.status === "down");
  const degraded = data.nodes.filter((n) => n.status === "degraded");
  const list = (nodes: TopologyNode[]) => nodes.map((n, i) => (
    <React.Fragment key={n.id}>
      {i > 0 && ", "}
      <button type="button" className="font-medium underline underline-offset-2" onClick={() => onSelect(n.id)}>{n.label}</button>
    </React.Fragment>
  ));
  if (down.length) {
    return <Banner tone="bad" className="mb-4" title={`${down.length} component${down.length > 1 ? "s" : ""} failed`}>{list(down)}{degraded.length ? <> · degraded: {list(degraded)}</> : null}</Banner>;
  }
  if (degraded.length) {
    return <Banner tone="warn" className="mb-4" title={`${degraded.length} component${degraded.length > 1 ? "s" : ""} degraded`}>{list(degraded)}</Banner>;
  }
  return <Banner tone="good" className="mb-4" title="All active components are healthy">Idle and inactive components have no recent activity or are turned off; none has failed.</Banner>;
}

function Legend() {
  return (
    <ul className="mb-4 flex flex-wrap gap-x-5 gap-y-2 text-[12px] text-ink-muted" aria-label="Status legend">
      {(Object.keys(HEALTH) as (keyof typeof HEALTH)[]).map((k) => (
        <li key={k} className="inline-flex items-center gap-1.5" title={HEALTH[k].description}>
          <span aria-hidden className={cn("inline-block size-3 rounded-[4px] border", TONE_CLASSES[HEALTH[k].tone].badge, k === "inactive" && "border-dashed")} />
          {HEALTH[k].label}
        </li>
      ))}
      <li className="inline-flex items-center gap-1.5"><svg width="26" height="6" aria-hidden><line x1="0" y1="3" x2="26" y2="3" className="stroke-ink-muted" strokeDasharray="6 4" strokeWidth="1.4" /></svg>carried traffic</li>
      <li className="inline-flex items-center gap-1.5"><svg width="26" height="6" aria-hidden><line x1="0" y1="3" x2="26" y2="3" className="stroke-border-strong" strokeDasharray="3 3" strokeWidth="1.4" /></svg>not in use (configuration)</li>
    </ul>
  );
}

function ComponentTable({ nodes, selected, onSelect }: { nodes: TopologyNode[]; selected: string | null; onSelect: (id: string) => void }) {
  return (
    <SectionCard title="All components" flush>
      <table className="w-full text-[13px]">
        <caption className="sr-only">Component health</caption>
        <tbody className="divide-y divide-border border-t border-border">
          {nodes.map((n) => (
            <tr key={n.id} className={cn("cursor-pointer hover:bg-subtle/70", selected === n.id && "bg-subtle")} onClick={() => onSelect(n.id)}>
              <th scope="row" className="px-5 py-2.5 text-left font-medium text-ink">
                <button type="button" className="text-left hover:underline" onClick={(e) => { e.stopPropagation(); onSelect(n.id); }}>{n.label}</button>
                <span className="block text-[11.5px] font-normal text-ink-muted">{n.role}</span>
              </th>
              <td className="px-2 py-2.5"><StatusBadge meta={HEALTH[n.status]} size="sm" /></td>
              <td className="hidden px-5 py-2.5 text-ink-secondary md:table-cell">{n.summary}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </SectionCard>
  );
}

function Inspector({ node, data, onSelect }: { node: TopologyNode; data: ServiceTopology; onSelect: (id: string) => void }) {
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  const upstream = dedupe(data.edges.filter((e) => e.target === node.id), "source");
  const downstream = dedupe(data.edges.filter((e) => e.source === node.id), "target");
  return (
    <SectionCard
      title={<span className="flex items-center gap-2">{node.label}<StatusBadge meta={HEALTH[node.status]} size="sm" /></span>}
      description={node.role}
      actions={<Button variant="ghost" size="sm" onClick={() => onSelect(node.id)} aria-label="Close inspector">Close</Button>}
    >
      <div role="region" aria-label={`${node.label} details`} className="grid gap-x-8 gap-y-5 lg:grid-cols-3 [&>*:first-child]:lg:col-span-3">
        <div className={cn("rounded-lg border px-3.5 py-2.5 text-[13px]", TONE_CLASSES[HEALTH[node.status].tone].banner)}>
          {node.summary}
          {node.optional && <p className="mt-1 text-[12px] text-ink-secondary">Optional component: when inactive, SmartDocs works without it.</p>}
        </div>

        <section>
          <h3 className="mb-1 text-[12px] font-semibold tracking-wide text-ink-faint uppercase">Health checks</h3>
          {node.checks.length === 0 ? <p className="text-[13px] text-ink-muted">No checks.</p> : (
            <KeyValueList items={node.checks.map((c) => ({
              label: <span className="inline-flex items-center gap-1.5">{c.status && <ToneDot tone={HEALTH[c.status].tone} />}{c.label}</span>,
              value: c.value,
            }))} />
          )}
        </section>

        <div className="space-y-5">
          <Dependencies title="Depends on" icon={<ArrowDownLeft className="size-3.5" />} edges={upstream} other={(e) => byId.get(e.source)} onSelect={onSelect} windowHours={data.window_hours} />
          <Dependencies title="Used by" icon={<ArrowUpRight className="size-3.5" />} edges={downstream} other={(e) => byId.get(e.target)} onSelect={onSelect} windowHours={data.window_hours} />
        </div>

        <section>
          <h3 className="mb-2 text-[12px] font-semibold tracking-wide text-ink-faint uppercase">Recent errors ({data.window_hours} h)</h3>
          {node.errors.length === 0 ? <p className="text-[13px] text-ink-muted">No errors recorded.</p> : (
            <ul className="space-y-2">
              {node.errors.map((e, i) => (
                <li key={i} className="rounded-lg border border-bad/20 bg-bad-soft/50 px-3 py-2">
                  <div className="flex items-center justify-between gap-2 text-[11.5px] text-ink-muted">
                    <span>{e.source}</span><Timestamp value={e.at} />
                  </div>
                  <p className="mt-0.5 font-mono text-[11.5px] break-words text-bad-ink">{e.message}</p>
                </li>
              ))}
            </ul>
          )}
        </section>

        {node.id === "chroma" && <IndexDetails />}
      </div>
    </SectionCard>
  );
}

/** One row per neighbouring component (a pair can be linked in both pipelines). */
function dedupe(edges: TopologyEdge[], key: "source" | "target") {
  const seen = new Map<string, TopologyEdge[]>();
  for (const e of edges) seen.set(e[key], [...(seen.get(e[key]) ?? []), e]);
  return [...seen.values()];
}

function Dependencies({ title, icon, edges, other, onSelect, windowHours }: {
  title: string; icon: React.ReactNode; edges: TopologyEdge[][]; other: (e: TopologyEdge) => TopologyNode | undefined;
  onSelect: (id: string) => void; windowHours: number;
}) {
  return (
    <section>
      <h3 className="mb-2 flex items-center gap-1 text-[12px] font-semibold tracking-wide text-ink-faint uppercase">{icon}{title}</h3>
      {edges.length === 0 ? <p className="text-[13px] text-ink-muted">Nothing.</p> : (
        <ul className="space-y-1.5">
          {edges.map((group) => {
            const n = other(group[0]);
            if (!n) return null;
            const enabled = group.some((e) => e.enabled);
            return (
              <li key={n.id}>
                <button type="button" onClick={() => onSelect(n.id)}
                  className={cn("flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left text-[13px] hover:bg-subtle", !enabled && "opacity-60")}>
                  <ToneDot tone={HEALTH[n.status].tone} className="mt-1.5" />
                  <span className="min-w-0 flex-1">
                    <span className="font-medium text-ink">{n.label}</span>
                    <span className="ml-1.5 text-[11.5px] text-ink-muted">{HEALTH[n.status].label}</span>
                    {group.map((e) => (
                      <span key={e.id} className="block text-[11.5px] text-ink-muted">
                        {e.pipeline}: {e.label} · {e.enabled ? `${formatNumber(e.traffic)} in ${windowHours} h` : `not in use${e.note ? ` (${e.note})` : ""}`}
                      </span>
                    ))}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** SQL-vs-Chroma consistency and full verification (formerly the Index & Storage page). */
function IndexDetails() {
  const stats = useIndexStats();
  const [verifyRequested, setVerifyRequested] = React.useState(false);
  const verify = useIndexStats(true, verifyRequested);
  const s = stats.data;
  const v = verify.data;
  return (
    <section className="space-y-3 border-t border-border pt-4 lg:col-span-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-[12px] font-semibold tracking-wide text-ink-faint uppercase">Index and storage</h3>
        <Button size="sm" variant="outline" onClick={() => (verifyRequested ? verify.refetch() : setVerifyRequested(true))} disabled={verify.isFetching}>
          {verify.isFetching ? <><Loader2 className="animate-spin" /> Verifying…</> : <><ScanSearch /> Run full verification</>}
        </Button>
      </div>
      {stats.isError ? <ErrorState compact error={stats.error} onRetry={() => stats.refetch()} /> : !s ? <Skeleton className="h-24" /> : (
        <KeyValueList items={[
          { label: "Served vectors", value: formatNumber(s.served_vectors) },
          { label: "Stored chunks", value: formatNumber(s.sql_chunks) },
          { label: "Index version", value: <Badge variant="muted" size="sm">{s.index_version}</Badge> },
          ...s.embedding_models.map((m) => ({ label: `${String(m.model)} (${String(m.dimensions)} d)`, value: formatNumber(m.vectors as number), mono: true })),
          ...Object.entries(s.sql_index_records_by_status).map(([k, n]) => ({ label: `Records: ${humanize(k)}`, value: formatNumber(n) })),
        ]} />
      )}
      {verifyRequested && (verify.isError ? <ErrorState compact error={verify.error} onRetry={() => verify.refetch()} /> : !v ? <Skeleton className="h-16" /> : (
        <div className="grid gap-3 sm:grid-cols-2">
          <IdList title="Missing in Chroma" hint="SQL says indexed, but no vector exists" count={v.missing_in_chroma_count ?? 0} ids={v.missing_in_chroma ?? []} />
          <IdList title="Orphaned in Chroma" hint="Vector exists with no indexed SQL record" count={v.orphaned_in_chroma_count ?? 0} ids={v.orphaned_in_chroma ?? []} />
        </div>
      ))}
    </section>
  );
}

function IdList({ title, hint, count, ids }: { title: string; hint: string; count: number; ids: string[] }) {
  return (
    <div className="rounded-lg border border-border p-3">
      <div className="flex items-baseline justify-between">
        <p className="text-[13px] font-medium text-ink">{title}</p>
        <span className={count ? "font-semibold text-bad-ink tabular" : "font-semibold text-good-ink tabular"}>{formatNumber(count)}</span>
      </div>
      <p className="text-[12px] text-ink-muted">{hint}</p>
      {ids.length > 0 && (
        <ul className="mt-2 max-h-40 space-y-0.5 overflow-y-auto font-mono text-[11.5px] text-ink-secondary scrollbar-thin">
          {ids.map((id) => <li key={id} className="truncate">{id}</li>)}
          {count > ids.length && <li className="text-ink-muted">…and {formatNumber(count - ids.length)} more</li>}
        </ul>
      )}
    </div>
  );
}
