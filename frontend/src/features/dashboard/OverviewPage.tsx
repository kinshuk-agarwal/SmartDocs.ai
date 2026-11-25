import {
  AlertTriangle, ArrowUpRight, CheckCircle2, Database, FileText, FileUp, MessageSquareText, ShieldCheck, Shapes, Workflow,
} from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";

import {
  Banner, EmptyState, ErrorState, PageHeader, SectionCard, StatTile, StatusBadge, Timestamp, ToneDot,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import { Tooltip } from "@/components/ui/overlays";
import { Badge, Skeleton } from "@/components/ui/primitives";
import type { IndexStats } from "@/lib/api/types";
import { formatDuration, formatNumber, modelLabel, pluralize, shortId } from "@/lib/format";
import { useClusters, useIndexStats, useJobs, useMetrics, useSystemInfo } from "@/lib/hooks";
import { DOCUMENT_STATUS, JOB_STATUS, JOB_TYPE_LABEL, TONE_CLASSES, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";

export function OverviewPage() {
  const stats = useIndexStats();
  const metrics = useMetrics();
  const system = useSystemInfo();
  const s = stats.data;
  const m = metrics.data;
  const docs = s?.documents_by_status ?? {};
  const live = (docs.indexed ?? 0) + (docs.processing ?? 0) + (docs.failed ?? 0) + (docs.deleting ?? 0);

  return (
    <>
      <PageHeader
        title="Overview"
        description={system.data ? <>Workspace <span className="font-medium text-ink-secondary">{system.data.tenant_id}</span> · index <span className="font-mono text-[12.5px]">{system.data.collection}</span></> : "Your document workspace at a glance."}
        actions={
          <>
            <Button variant="outline" asChild><Link to="/ask"><MessageSquareText /> Ask</Link></Button>
            <Button asChild><Link to="/documents?upload=1"><FileUp /> Upload documents</Link></Button>
          </>
        }
      />

      {stats.isError && <Banner tone="bad" className="mb-6" title="Index statistics unavailable">{(stats.error as Error).message}</Banner>}

      <div className="mb-6 grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatTile label="Searchable documents" loading={!s} value={formatNumber(docs.indexed ?? 0)} icon={<FileText />} hint={s ? `${formatNumber(live)} in the library` : undefined} />
        <StatTile label="Searchable vectors" loading={!s} value={formatNumber(s?.served_vectors)} icon={<Database />} hint={s ? `${formatNumber(s.sql_chunks)} chunks stored` : undefined} />
        <StatTile label="Ingestion jobs" loading={!m} value={formatNumber(m?.jobs_total)} icon={<Workflow />} hint={m?.avg_job_duration_ms != null ? `avg ${formatDuration(m.avg_job_duration_ms)}` : undefined} />
        <StatTile
          label="Failed documents"
          loading={!s}
          value={formatNumber(docs.failed ?? 0)}
          icon={<AlertTriangle />}
          tone={(docs.failed ?? 0) > 0 ? "bad" : undefined}
          hint={(docs.failed ?? 0) > 0 ? <Link to="/documents?status=failed" className="text-brand hover:underline">Review failures</Link> : "Nothing needs attention"}
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <SectionCard title="Document status" description="Every document in the workspace by ingestion state." actions={<Button variant="ghost" size="sm" asChild><Link to="/documents">All documents <ArrowUpRight className="size-3.5" /></Link></Button>}>
            {s ? <StatusDistribution counts={docs} /> : <Skeleton className="h-24" />}
          </SectionCard>
          <RecentJobs />
          <Topics />
        </div>
        <div className="min-w-0 space-y-6">
          <IndexHealth stats={s} loading={stats.isLoading} />
          <SectionCard title="Pipeline throughput" description="Totals across finished jobs." actions={<Button variant="ghost" size="sm" asChild><Link to="/pipeline">Pipeline <ArrowUpRight className="size-3.5" /></Link></Button>}>
            {metrics.isError ? <ErrorState compact error={metrics.error} onRetry={() => metrics.refetch()} /> : !m ? <Skeleton className="h-40" /> : (
              <dl className="grid grid-cols-2 gap-x-6 gap-y-4">
                {([
                  ["Chunks persisted", m.totals.chunks_persisted],
                  ["Vectors verified", m.totals.vectors_verified],
                  ["Embedding successes", m.totals.embedding_successes],
                  ["Embedding failures", m.totals.embedding_failures],
                  ["Characters extracted", m.totals.text_chars_extracted],
                  ["Retries", m.retries_total],
                ] as const).map(([label, value]) => (
                  <div key={label}>
                    <dt className="text-[12px] text-ink-muted">{label}</dt>
                    <dd className={cn("mt-0.5 font-display text-[22px] leading-tight font-semibold tabular", label === "Embedding failures" && value ? "text-bad-ink" : "text-ink")}>{formatNumber(value)}</dd>
                  </div>
                ))}
              </dl>
            )}
          </SectionCard>
        </div>
      </div>
    </>
  );
}

const DISTRIBUTION_ORDER = ["indexed", "processing", "deleting", "failed"] as const;

/** Segmented bar + labelled legend (the legend doubles as the table view; colour is never alone). */
function StatusDistribution({ counts }: { counts: Record<string, number> }) {
  const total = DISTRIBUTION_ORDER.reduce((n, k) => n + (counts[k] ?? 0), 0);
  const deleted = counts.deleted ?? 0;
  if (total === 0) {
    return (
      <EmptyState compact icon={<FileText />} title="No documents yet" description={deleted ? `${formatNumber(deleted)} deleted documents are kept as history.` : "Upload documents to start building the index."}
        action={<Button size="sm" asChild><Link to="/documents?upload=1"><FileUp /> Upload</Link></Button>} />
    );
  }
  return (
    <div>
      <div className="flex h-3 w-full gap-[2px] overflow-hidden rounded-full" role="img" aria-label={DISTRIBUTION_ORDER.map((k) => `${counts[k] ?? 0} ${k}`).join(", ")}>
        {DISTRIBUTION_ORDER.filter((k) => (counts[k] ?? 0) > 0).map((k) => {
          const meta = statusMeta(DOCUMENT_STATUS, k);
          return (
            <Tooltip key={k} content={`${meta.label}: ${formatNumber(counts[k])} (${Math.round(((counts[k] ?? 0) / total) * 100)}%)`}>
              <span className={cn("h-full min-w-[4px] first:rounded-l-full last:rounded-r-full", TONE_CLASSES[meta.tone].bar)} style={{ flexGrow: counts[k] }} />
            </Tooltip>
          );
        })}
      </div>
      <table className="mt-4 w-full text-[13px]">
        <caption className="sr-only">Documents by status</caption>
        <tbody>
          {DISTRIBUTION_ORDER.map((k) => {
            const meta = statusMeta(DOCUMENT_STATUS, k);
            const n = counts[k] ?? 0;
            return (
              <tr key={k} className="border-b border-border/70 last:border-0">
                <th scope="row" className="py-2 text-left font-normal">
                  <Link to={`/documents?status=${k}`} className="inline-flex items-center gap-2 text-ink-secondary hover:text-ink">
                    <ToneDot tone={meta.tone} />
                    <meta.icon className={cn("size-3.5", TONE_CLASSES[meta.tone].text)} aria-hidden />
                    {meta.label}
                  </Link>
                </th>
                <td className="py-2 text-right font-medium text-ink tabular">{formatNumber(n)}</td>
                <td className="w-14 py-2 text-right text-ink-muted tabular">{Math.round((n / total) * 100)}%</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {deleted > 0 && <p className="mt-2 text-[12px] text-ink-muted">Plus {formatNumber(deleted)} deleted (kept as history, not searchable).</p>}
    </div>
  );
}

function IndexHealth({ stats, loading }: { stats?: IndexStats; loading: boolean }) {
  return (
    <SectionCard
      title="Index health"
      description="SQL records versus vectors in Chroma for this workspace."
      actions={<Button variant="ghost" size="sm" asChild><Link to="/index">Details <ArrowUpRight className="size-3.5" /></Link></Button>}
    >
      {loading || !stats ? <Skeleton className="h-40" /> : (
        <>
          <div className={cn("mb-4 flex items-center gap-3 rounded-lg border px-3.5 py-3", stats.consistent ? TONE_CLASSES.good.banner : TONE_CLASSES.warn.banner)}>
            {stats.consistent ? <ShieldCheck className="size-5 shrink-0" /> : <AlertTriangle className="size-5 shrink-0" />}
            <div className="text-[13px]">
              <p className="font-medium">{stats.consistent ? "SQL and vector index agree" : "SQL and vector index disagree"}</p>
              <p className="text-ink-secondary">
                {formatNumber(stats.sql_indexed_vectors)} indexed records · {formatNumber(stats.chroma_vectors)} vectors
              </p>
            </div>
          </div>
          <dl className="space-y-2 text-[13px]">
            <Row label="Served to retrieval" value={formatNumber(stats.served_vectors)} />
            <Row label="Embedding model" value={<span className="font-mono text-[12px]" title={stats.embedding_model}>{modelLabel(stats.embedding_model)}</span>} />
            <Row label="Dimensions" value={stats.embedding_models.map((e) => String(e.dimensions)).join(", ") || "—"} />
            <Row label="Index version" value={<Badge variant="muted" size="sm">{stats.index_version}</Badge>} />
          </dl>
        </>
      )}
    </SectionCard>
  );
}

function Row({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4">
      <dt className="text-ink-muted">{label}</dt>
      <dd className="min-w-0 truncate text-right text-ink">{value}</dd>
    </div>
  );
}

function RecentJobs() {
  const jobs = useJobs({ limit: 5, offset: 0 });
  return (
    <SectionCard title="Recent ingestion" actions={<Button variant="ghost" size="sm" asChild><Link to="/pipeline">All jobs <ArrowUpRight className="size-3.5" /></Link></Button>} flush>
      {jobs.isError ? <ErrorState compact error={jobs.error} onRetry={() => jobs.refetch()} /> : !jobs.data ? <div className="px-5 pb-5"><Skeleton className="h-32" /></div> : jobs.data.jobs.length === 0 ? (
        <EmptyState compact icon={<Workflow />} title="No jobs yet" description="Uploads and reindexing appear here." />
      ) : (
        <ul className="divide-y divide-border border-t border-border">
          {jobs.data.jobs.map((j) => (
            <li key={j.id}>
              <Link to={`/pipeline/jobs/${j.id}`} className="flex items-center gap-3 px-5 py-3 transition-colors hover:bg-subtle/70">
                <span className="min-w-0 flex-1">
                  <span className="block text-[13px] font-medium text-ink">{JOB_TYPE_LABEL[j.job_type] ?? j.job_type} <span className="font-mono text-[11.5px] font-normal text-ink-muted">{shortId(j.id)}</span></span>
                  <span className="text-[12px] text-ink-muted"><Timestamp value={j.started_at ?? j.created_at} /> · {formatDuration(j.duration_ms)}</span>
                </span>
                <StatusBadge meta={statusMeta(JOB_STATUS, j.status)} size="sm" />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </SectionCard>
  );
}

function Topics() {
  const clusters = useClusters(5, 6);
  return (
    <SectionCard title="Topics" description="K-means clusters over searchable vectors, labelled with each cluster's most frequent keywords.">
      {clusters.isError ? <ErrorState compact error={clusters.error} onRetry={() => clusters.refetch()} /> : !clusters.data ? <Skeleton className="h-28" /> : clusters.data.clusters.length === 0 ? (
        <EmptyState compact icon={<Shapes />} title="No topics yet" description="Topics appear once documents are indexed." />
      ) : (
        <ul className="space-y-3">
          {clusters.data.clusters.map((c) => (
            <li key={c.cluster} className="rounded-lg border border-border px-4 py-3">
              <div className="flex items-center justify-between gap-3">
                <div className="flex min-w-0 flex-wrap gap-1.5">
                  {c.labels.length ? c.labels.map((l) => <Badge key={l} variant="brand" size="sm">{l}</Badge>) : <span className="text-[12.5px] text-ink-muted">No keywords</span>}
                </div>
                <span className="shrink-0 text-[12px] text-ink-muted tabular">{pluralize(c.size, "chunk")}</span>
              </div>
              <p className="mt-2 truncate text-[12px] text-ink-muted" title={c.sources.join(", ")}>
                <CheckCircle2 className="mr-1 inline size-3 text-ink-faint" />{c.sources.join(", ")}
              </p>
            </li>
          ))}
        </ul>
      )}
    </SectionCard>
  );
}
