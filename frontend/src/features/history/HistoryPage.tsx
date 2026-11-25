import { ChevronDown, ChevronRight, History, MessageSquareText } from "lucide-react";
import * as React from "react";
import { Link } from "react-router";

import { EmptyState, ErrorCode, ErrorState, KeyValueList, PageHeader, Pagination, Timestamp } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/overlays";
import { Badge, Card, Skeleton } from "@/components/ui/primitives";
import type { QueryLogSummary } from "@/lib/api/types";
import { formatDuration, formatNumber } from "@/lib/format";
import { useQueryDetail, useQueryHistory, useViewer } from "@/lib/hooks";
import { cn } from "@/lib/utils";
import { KnowledgeAreaChips } from "../ask/KnowledgeAreas";

const PAGE = 20;

export function HistoryPage() {
  const { can } = useViewer();
  const canSeeAll = can("view_all_queries");
  const [scope, setScope] = React.useState<"mine" | "all">("mine");
  const [offset, setOffset] = React.useState(0);
  const list = useQueryHistory(scope, PAGE, offset);
  return (
    <>
      <PageHeader
        title="Query history"
        description={scope === "mine" ? "Questions you asked, what was retrieved and how long it took. Only you and workspace admins can see them."
          : "Every question asked in this workspace (tenant admins only)."}
        actions={canSeeAll ? (
          <Tabs value={scope} onValueChange={(v) => { setScope(v as "mine" | "all"); setOffset(0); }}>
            <TabsList variant="pill">
              <TabsTrigger value="mine">Mine</TabsTrigger>
              <TabsTrigger value="all">Everyone</TabsTrigger>
            </TabsList>
          </Tabs>
        ) : undefined}
      />
      <Card className="overflow-hidden">
        {list.isError ? (
          <ErrorState error={list.error} onRetry={() => list.refetch()} />
        ) : !list.data ? (
          <div className="space-y-2 p-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-12" />)}</div>
        ) : list.data.total === 0 ? (
          <EmptyState icon={<History />} title="No questions yet" action={<Button asChild><Link to="/ask"><MessageSquareText /> Ask a question</Link></Button>} />
        ) : (
          <>
            <ol aria-label="Questions" className={cn("divide-y divide-border", list.isPlaceholderData && "opacity-60")}>
              {list.data.queries.map((q) => <QueryRow key={q.id} query={q} showActor={scope === "all"} />)}
            </ol>
            <div className="border-t border-border px-5 py-3">
              <Pagination total={list.data.total} limit={PAGE} offset={offset} onChange={setOffset} itemLabel="questions" />
            </div>
          </>
        )}
      </Card>
    </>
  );
}

function QueryRow({ query, showActor }: { query: QueryLogSummary; showActor: boolean }) {
  const [open, setOpen] = React.useState(false);
  return (
    <li>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full items-start gap-3 px-5 py-3.5 text-left hover:bg-subtle/60">
        {open ? <ChevronDown className="mt-0.5 size-4 shrink-0 text-ink-muted" /> : <ChevronRight className="mt-0.5 size-4 shrink-0 text-ink-muted" />}
        <span className="min-w-0 flex-1">
          <span className="block text-[13.5px] text-ink break-words">{query.query}</span>
          <span className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[12px] text-ink-muted">
            {showActor && <span>{query.actor}</span>}
            <Timestamp value={query.created_at} />
            <span>· {formatNumber(query.source_count)} sources</span>
            {query.latency_ms != null && <span>· {formatDuration(query.latency_ms)}</span>}
          </span>
        </span>
        {query.status === "error" ? <Badge size="sm" variant="muted">Failed</Badge> : null}
      </button>
      {open && <QueryDetail id={query.id} />}
    </li>
  );
}

const TRACE_LABELS: Record<string, string> = {
  embed_ms: "Embed question", search_ms: "Vector search", hydrate_ms: "Authorize + load passages",
  expand_ms: "Expand to sections", generate_ms: "Generate answer", total_ms: "Total",
};

function QueryDetail({ id }: { id: string }) {
  const detail = useQueryDetail(id);
  if (detail.isError) return <ErrorState compact error={detail.error} />;
  if (!detail.data) return <Skeleton className="mx-5 mb-4 h-24" />;
  const d = detail.data;
  const trace = (d.trace ?? {}) as Record<string, unknown>;
  return (
    <div className="grid gap-5 border-t border-border bg-subtle/40 px-5 py-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
      <div className="min-w-0 space-y-3">
        {d.status === "error" ? (
          d.error_code && <ErrorCode code={d.error_code} />
        ) : (
          <p className="text-[13.5px] leading-relaxed whitespace-pre-wrap text-ink">{d.answer}</p>
        )}
        {d.knowledge_areas && <KnowledgeAreaChips areas={d.knowledge_areas} />}
        {d.sources.length > 0 && (
          <ol aria-label="Sources used" className="space-y-1 text-[12.5px] text-ink-secondary">
            {d.sources.map((s) => {
              const src = s as { rank: number; document_id?: string; source?: string; page?: number | null; section_title?: string | null };
              return (
                <li key={src.rank}>
                  [{src.rank}] {src.document_id ? <Link to={`/documents/${src.document_id}`} className="hover:text-brand hover:underline">{src.source}</Link> : src.source}
                  {src.section_title && <span className="text-ink-muted"> · {src.section_title}</span>}
                  {src.page != null && <span className="text-ink-muted"> · page {src.page}</span>}
                </li>
              );
            })}
          </ol>
        )}
      </div>
      <div>
        <p className="mb-1 text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">Trace</p>
        <KeyValueList items={[
          ...Object.keys(TRACE_LABELS).filter((k) => typeof trace[k] === "number").map((k) => ({ label: TRACE_LABELS[k], value: `${trace[k]} ms` })),
          { label: "Passages found / readable", value: `${trace.retrieved ?? 0} / ${trace.authorized ?? 0}` },
          { label: "Excerpts given to the model", value: String(trace.excerpts ?? 0) },
        ]} />
      </div>
    </div>
  );
}
