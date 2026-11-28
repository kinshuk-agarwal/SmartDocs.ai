import { Activity, AlertTriangle, CheckCircle2, Clock3, Loader2, RotateCcw, Workflow } from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router";

import {
  EmptyState, ErrorState, PageHeader, Pagination, StatTile, StatusBadge, Timestamp,
} from "@/components/common";
import { Card, Skeleton } from "@/components/ui/primitives";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/overlays";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { JobStatus } from "@/lib/api/types";
import { formatDuration, formatNumber, shortId } from "@/lib/format";
import { useJobs, useMetrics } from "@/lib/hooks";
import { JOB_STATUS, JOB_TYPE_LABEL, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { CounterGrid } from "./counters";

const FILTERS: { value: string; label: string }[] = [
  { value: "all", label: "All" },
  { value: "succeeded", label: "Succeeded" },
  { value: "partially_failed", label: "Partially failed" },
  { value: "failed", label: "Failed" },
  { value: "interrupted", label: "Interrupted" },
  { value: "queued", label: "Queued" },
  { value: "running", label: "Running" },
];
const PAGE = 20;

export function PipelinePage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const status = FILTERS.some((f) => f.value === params.get("status")) ? params.get("status")! : "all";
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const jobs = useJobs({ limit: PAGE, offset, status: status === "all" ? undefined : (status as JobStatus) });
  const metrics = useMetrics();
  const m = metrics.data;

  const setParam = (patch: Record<string, string | null>) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    for (const [k, v] of Object.entries(patch)) if (v === null) next.delete(k); else next.set(k, v);
    return next;
  }, { replace: true });

  const failedJobs = (m?.jobs_by_status.failed ?? 0) + (m?.jobs_by_status.partially_failed ?? 0) + (m?.jobs_by_status.interrupted ?? 0);

  return (
    <>
      <PageHeader
        title="Pipeline"
        description="Every ingestion job you can see, the stages each file went through, and the counts recorded from persisted rows. Totals cover exactly the jobs listed below."
      />

      {metrics.isError ? (
        <Card className="mb-6"><ErrorState error={metrics.error} onRetry={() => metrics.refetch()} compact /></Card>
      ) : (
        <>
          <div className="mb-5 grid grid-cols-2 gap-4 lg:grid-cols-4">
            <StatTile label="Jobs" loading={!m} value={formatNumber(m?.jobs_total)} icon={<Workflow />} hint={m && Object.entries(m.jobs_by_type).map(([t, n]) => `${n} ${(JOB_TYPE_LABEL[t] ?? t).toLowerCase()}`).join(" · ")} />
            <StatTile label="Succeeded" loading={!m} value={formatNumber(m?.jobs_by_status.succeeded ?? 0)} icon={<CheckCircle2 />} tone="good" />
            <StatTile label="Need attention" loading={!m} value={formatNumber(failedJobs)} icon={<AlertTriangle />} tone={failedJobs ? "warn" : undefined} hint="Failed, partially failed or interrupted" />
            <StatTile label="Average duration" loading={!m} value={m?.avg_job_duration_ms != null ? formatDuration(m.avg_job_duration_ms) : "—"} icon={<Clock3 />} hint={m ? `${formatNumber(m.retries_total)} retries in total` : undefined} />
          </div>
          <Card className="mb-6 px-5 py-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-[14px] font-semibold text-ink">Totals across finished jobs</h2>
              <span className="text-[12px] text-ink-muted">Computed from persisted stage, chunk and index records</span>
            </div>
            {m ? <CounterGrid metrics={{ ...m.totals }} /> : <Skeleton className="h-28" />}
          </Card>
        </>
      )}

      <Card className="overflow-hidden">
        <div className="flex flex-col gap-3 border-b border-border px-5 py-3 md:flex-row md:items-center md:justify-between">
          <h2 className="text-[14px] font-semibold text-ink">Ingestion jobs</h2>
          <Tabs value={status} onValueChange={(v) => setParam({ status: v === "all" ? null : v, offset: null })}>
            <TabsList variant="pill" className="flex-wrap">
              {FILTERS.map((f) => (
                <TabsTrigger key={f.value} value={f.value}>
                  {f.label}
                  {m && f.value !== "all" && (m.jobs_by_status[f.value] ?? 0) > 0 && (
                    <span className="text-[11px] text-ink-faint tabular">{m.jobs_by_status[f.value]}</span>
                  )}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>

        {jobs.isError && !jobs.data ? (
          <ErrorState error={jobs.error} onRetry={() => jobs.refetch()} />
        ) : jobs.isLoading || !jobs.data ? (
          <div className="space-y-px">{Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} className="m-4 h-8" />)}</div>
        ) : jobs.data.jobs.length === 0 ? (
          <EmptyState
            icon={<Activity />}
            title={status === "all" ? "No ingestion jobs yet" : `No ${statusMeta(JOB_STATUS, status).label.toLowerCase()} jobs`}
            description={status === "all" ? "Uploading, reindexing or retrying creates a job with a full stage-by-stage record." : "Try another filter."}
          />
        ) : (
          <Table aria-label="Ingestion jobs" className={cn(jobs.isPlaceholderData && "opacity-60")}>
            <TableHeader>
              <TableRow>
                <TableHead>Job</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="hidden md:table-cell">Started</TableHead>
                <TableHead className="text-right">Duration</TableHead>
                <TableHead className="hidden lg:table-cell">Retry of</TableHead>
                <TableHead className="hidden xl:table-cell">Note</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {jobs.data.jobs.map((job) => (
                <TableRow key={job.id} data-interactive="true" className="cursor-pointer" onClick={() => navigate(`/pipeline/jobs/${job.id}`)}>
                  <TableCell>
                    <Link to={`/pipeline/jobs/${job.id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-ink hover:text-brand hover:underline">
                      {JOB_TYPE_LABEL[job.job_type] ?? job.job_type}
                    </Link>
                    <p className="font-mono text-[11.5px] text-ink-muted">{shortId(job.id)}</p>
                  </TableCell>
                  <TableCell>
                    {job.status === "running" ? (
                      <span className="inline-flex items-center gap-1.5 text-[12px] text-info-ink"><Loader2 className="size-3.5 animate-spin" /> Running</span>
                    ) : (
                      <StatusBadge meta={statusMeta(JOB_STATUS, job.status)} />
                    )}
                  </TableCell>
                  <TableCell className="hidden text-ink-muted md:table-cell"><Timestamp value={job.started_at ?? job.created_at} /></TableCell>
                  <TableCell className="text-right tabular">{formatDuration(job.duration_ms)}</TableCell>
                  <TableCell className="hidden lg:table-cell">
                    {job.parent_job_id ? (
                      <Link to={`/pipeline/jobs/${job.parent_job_id}`} onClick={(e) => e.stopPropagation()} className="inline-flex items-center gap-1 font-mono text-[12px] text-brand hover:underline">
                        <RotateCcw className="size-3" /> {shortId(job.parent_job_id)}
                      </Link>
                    ) : <span className="text-ink-faint">—</span>}
                  </TableCell>
                  <TableCell className="hidden max-w-64 truncate text-[12.5px] text-ink-muted xl:table-cell" title={job.error ?? undefined}>{job.error ?? ""}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        {jobs.data && jobs.data.total > 0 && (
          <div className="border-t border-border px-5 py-3">
            <Pagination total={jobs.data.total} limit={PAGE} offset={offset} itemLabel="jobs" onChange={(o) => setParam({ offset: o ? String(o) : null })} />
          </div>
        )}
      </Card>
    </>
  );
}
