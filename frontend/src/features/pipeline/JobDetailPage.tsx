import { ChevronDown, FileSearch, Loader2, RotateCcw } from "lucide-react";
import * as React from "react";
import { Link, useNavigate, useParams } from "react-router";
import { toast } from "sonner";

import {
  ApiErrorText, Banner, CopyableId, EmptyState, ErrorCode, ErrorState, FileTypeIcon, IndeterminateBar, KeyValueList,
  PageHeader, SectionCard, StatusBadge, Timestamp,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import { Badge, Card, Skeleton } from "@/components/ui/primitives";
import { Tooltip } from "@/components/ui/overlays";
import { ApiError } from "@/lib/api/client";
import { type JobDetail, type JobItemOut, STAGE_ORDER, type StageOut } from "@/lib/api/types";
import { fileExtension, formatDateTime, formatDuration, formatNumber, modelLabel, shortId } from "@/lib/format";
import { useJob, useRetryJob } from "@/lib/hooks";
import { ACTIVE_JOB_STATUSES, ITEM_STATUS, JOB_STATUS, JOB_TYPE_LABEL, OUTCOME_LABEL, RETRYABLE_JOB_STATUSES, STAGE_LABEL, STAGE_STATUS, TONE_CLASSES, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { CounterGrid } from "./counters";

export function JobDetailPage() {
  const { jobId = "" } = useParams();
  const job = useJob(jobId);
  const retry = useRetryJob();
  const navigate = useNavigate();

  if (job.isLoading) {
    return <div aria-label="Loading job"><Skeleton className="mb-4 h-3 w-40" /><Skeleton className="mb-8 h-9 w-72" /><Skeleton className="h-64" /></div>;
  }
  if (job.isError || !job.data) {
    const notFound = job.error instanceof ApiError && job.error.status === 404;
    return (
      <>
        <PageHeader title={notFound ? "Job not found" : "Job"} crumbs={[{ label: "Pipeline", to: "/pipeline" }, { label: shortId(jobId) }]} />
        <Card>
          {notFound
            ? <EmptyState icon={<FileSearch />} title="This job doesn't exist in this workspace" action={<Button variant="outline" asChild><Link to="/pipeline">Back to pipeline</Link></Button>} />
            : <ErrorState error={job.error} onRetry={() => job.refetch()} />}
        </Card>
      </>
    );
  }

  const d = job.data;
  const retryable = RETRYABLE_JOB_STATUSES.has(d.status);

  const runRetry = async () => {
    try {
      const result = await retry.mutateAsync(d.id);
      if (ACTIVE_JOB_STATUSES.has(result.status)) {
        toast.success("Retry queued", { description: "Failed items resume where they stopped; this page shows progress." });
        navigate(`/pipeline/jobs/${result.id}`);
        return;
      }
      const ok = result.status === "succeeded";
      (ok ? toast.success : toast.error)(`Retry ${statusMeta(JOB_STATUS, result.status).label.toLowerCase()}`, {
        description: `${formatNumber(result.metrics.documents_processed)} processed · ${formatNumber(result.metrics.documents_failed)} failed`,
      });
      navigate(`/pipeline/jobs/${result.id}`);
    } catch {
      /* shown inline below */
    }
  };

  return (
    <>
      <PageHeader
        crumbs={[{ label: "Pipeline", to: "/pipeline" }, { label: `Job ${shortId(d.id)}` }]}
        title={`${JOB_TYPE_LABEL[d.job_type] ?? d.job_type} job`}
        meta={
          <>
            <StatusBadge meta={statusMeta(JOB_STATUS, d.status)} />
            <span>Started <Timestamp value={d.started_at ?? d.created_at} /></span>
            <span aria-hidden className="text-ink-faint">·</span>
            <span>Took {formatDuration(d.duration_ms)}</span>
            {d.retry_count > 0 && <><span aria-hidden className="text-ink-faint">·</span><span>Retry #{d.retry_count}</span></>}
            {d.parent_job_id && (
              <Link to={`/pipeline/jobs/${d.parent_job_id}`} className="inline-flex items-center gap-1 text-brand hover:underline">
                <RotateCcw className="size-3" /> of {shortId(d.parent_job_id)}
              </Link>
            )}
          </>
        }
        actions={retryable && (
          <Button onClick={runRetry} disabled={retry.isPending}>
            {retry.isPending ? <><Loader2 className="animate-spin" /> Retrying…</> : <><RotateCcw /> Retry failed items</>}
          </Button>
        )}
      />

      {retry.isPending && (
        <Card className="mb-6 px-5 py-4" aria-live="polite">
          <p className="mb-3 text-[13px] text-ink-secondary">Queuing a retry of the failed items…</p>
          <IndeterminateBar label="Retry in progress" />
        </Card>
      )}
      {retry.isError && (
        <Banner tone="bad" className="mb-6" title="Retry not started">
          <ApiErrorText error={retry.error} />
          {retry.error instanceof ApiError && Array.isArray(retry.error.context.skipped) && (
            <span className="mt-1 block">Not retryable: {(retry.error.context.skipped as string[]).join(", ")}</span>
          )}
        </Banner>
      )}
      <ProgressBanner job={d} />
      {d.error && <Banner tone="warn" className="mb-6" title="Job note">{d.error}</Banner>}

      <div className="space-y-6">
        <SectionCard title="Counters" description="Recorded when the job finished, from persisted stage, chunk and index records.">
          <CounterGrid metrics={d.metrics} />
        </SectionCard>

        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
          <div className="min-w-0 space-y-4">
            <h2 className="text-[14px] font-semibold text-ink">Files <span className="font-normal text-ink-muted">({d.items.length})</span></h2>
            {d.items.length === 0 ? (
              <Card><EmptyState compact title="No files were processed by this job" /></Card>
            ) : (
              [...d.items].sort((a, b) => a.position - b.position).map((item) => (
                <ItemCard key={item.id} item={item} stages={d.stages.filter((s) => s.job_item_id === item.id)} />
              ))
            )}
          </div>
          <SectionCard title="Job details" className="self-start">
            <JobFacts job={d} />
          </SectionCard>
        </div>
      </div>
    </>
  );
}

/** Live state of a job that has not finished: waiting for a worker, scheduled retry, or running. */
function ProgressBanner({ job }: { job: JobDetail }) {
  if (job.status === "queued") {
    return (
      <Banner tone="info" className="mb-6" title={job.next_attempt_at ? "Automatic retry scheduled" : "Queued"}>
        {job.next_attempt_at
          ? <>Attempt {job.attempts + 1} of {job.max_attempts} starts after <Timestamp value={job.next_attempt_at} />. Failed items resume where they stopped.</>
          : <>Waiting for the ingestion worker. If it does not start, check that <code>python -m smartdocs_ai.worker</code> is running.</>}
      </Banner>
    );
  }
  if (job.status === "running") {
    const current = job.items.find((i) => i.status === "running");
    return (
      <Banner tone="info" className="mb-6" title={`Processing · attempt ${job.attempts} of ${job.max_attempts}`}>
        {current ? <>{current.filename}: {STAGE_LABEL[current.current_stage ?? ""] ?? "starting"}…</> : "Starting…"} This page updates automatically.
      </Banner>
    );
  }
  return null;
}

function JobFacts({ job }: { job: JobDetail }) {
  const m = job.metrics;
  return (
    <KeyValueList
      items={[
        { label: "Job ID", value: <CopyableId value={job.id} display={shortId(job.id, 12)} /> },
        { label: "Attempts", value: `${job.attempts} of ${job.max_attempts}` },
        { label: "Created", value: formatDateTime(job.created_at) },
        { label: "Finished", value: job.finished_at ? formatDateTime(job.finished_at) : null },
        { label: "Embedding model", value: m.embedding_model ? <span title={m.embedding_model}>{modelLabel(m.embedding_model)}</span> : null, mono: true },
        { label: "Dimensions", value: m.embedding_dimensions != null ? formatNumber(m.embedding_dimensions) : null },
        { label: "Index version", value: m.index_version, mono: true },
        { label: "Collection", value: m.collection_name, mono: true },
      ]}
    />
  );
}

function ItemCard({ item, stages }: { item: JobItemOut; stages: StageOut[] }) {
  const ordered = [...stages].sort((a, b) => {
    const ia = STAGE_ORDER.indexOf(a.stage as (typeof STAGE_ORDER)[number]);
    const ib = STAGE_ORDER.indexOf(b.stage as (typeof STAGE_ORDER)[number]);
    return ia - ib || a.started_at.localeCompare(b.started_at);
  });
  const [open, setOpen] = React.useState(item.status === "failed");

  return (
    <Card className="overflow-hidden">
      <div className="flex items-start gap-3 px-5 py-4">
        <FileTypeIcon fileType={fileExtension(item.filename)} size="sm" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            {item.document_id ? (
              <Link to={`/documents/${item.document_id}`} className="truncate text-[13.5px] font-medium text-ink hover:text-brand hover:underline">{item.filename}</Link>
            ) : (
              <span className="truncate text-[13.5px] font-medium text-ink">{item.filename}</span>
            )}
            {item.outcome && <Badge variant="muted" size="sm">{OUTCOME_LABEL[item.outcome] ?? item.outcome}</Badge>}
          </div>
          {item.status === "running" && item.current_stage && (
            <p className="mt-1 text-[12.5px] text-info-ink">Now: {STAGE_LABEL[item.current_stage] ?? item.current_stage}…</p>
          )}
          {item.error && (
            <p className="mt-1.5 text-[12.5px] text-bad-ink">
              {item.error} {item.error_code && <ErrorCode code={item.error_code} className="ml-1" />}
            </p>
          )}
          <StageRail stages={ordered} />
        </div>
        <StatusBadge meta={statusMeta(ITEM_STATUS, item.status)} size="sm" />
      </div>
      {ordered.length > 0 && (
        <>
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            className="flex w-full items-center justify-between border-t border-border bg-subtle/50 px-5 py-2 text-[12px] font-medium text-ink-muted hover:text-ink"
          >
            {open ? "Hide stage details" : `Show ${ordered.length} stage records`}
            <ChevronDown className={cn("size-3.5 transition-transform", open && "rotate-180")} />
          </button>
          {open && <StageTable stages={ordered} />}
        </>
      )}
    </Card>
  );
}

/** One chip per recorded stage, in pipeline order; stages that never ran are shown hollow. */
function StageRail({ stages }: { stages: StageOut[] }) {
  const byName = new Map<string, StageOut>();
  for (const s of stages) byName.set(s.stage, s); // a later attempt of the same stage wins
  const lastRun = Math.max(-1, ...stages.map((s) => STAGE_ORDER.indexOf(s.stage as (typeof STAGE_ORDER)[number])));
  return (
    <ol className="mt-3 flex flex-wrap items-center gap-y-1.5" aria-label="Pipeline stages">
      {STAGE_ORDER.map((name, i) => {
        const s = byName.get(name);
        const meta = s ? statusMeta(STAGE_STATUS, s.status) : null;
        return (
          <li key={name} className="flex items-center">
            {i > 0 && <span aria-hidden className={cn("h-px w-1.5", i <= lastRun ? "bg-border-strong" : "bg-border")} />}
            <Tooltip content={s ? `${STAGE_LABEL[name]}: ${meta!.label}${s.error ? ` — ${s.error}` : ""}` : `${STAGE_LABEL[name]}: not run`}>
              <span
                className={cn(
                  "inline-flex h-[22px] items-center gap-1 rounded-full border px-1.5 text-[10.5px] font-medium whitespace-nowrap",
                  meta ? TONE_CLASSES[meta.tone].badge : "border-dashed border-border text-ink-faint",
                )}
              >
                {meta && <meta.icon className="size-3" aria-hidden />}
                {STAGE_LABEL[name]}
                <span className="sr-only">{meta ? meta.label : "not run"}</span>
              </span>
            </Tooltip>
          </li>
        );
      })}
    </ol>
  );
}

function StageTable({ stages }: { stages: StageOut[] }) {
  return (
    <div className="overflow-x-auto scrollbar-thin">
      <table className="w-full text-[12.5px]" aria-label="Stage records">
        <thead>
          <tr className="border-b border-border text-left text-[11px] text-ink-muted">
            <th className="px-5 py-2 font-medium">Stage</th>
            <th className="px-3 py-2 font-medium">Status</th>
            <th className="px-3 py-2 text-right font-medium">In</th>
            <th className="px-3 py-2 text-right font-medium">Out</th>
            <th className="px-3 py-2 text-right font-medium">Failed</th>
            <th className="px-3 py-2 text-right font-medium">Attempts</th>
            <th className="px-5 py-2 text-right font-medium">Duration</th>
          </tr>
        </thead>
        <tbody>
          {stages.map((s) => (
            <React.Fragment key={s.id}>
              <tr className="border-b border-border/70">
                <td className="px-5 py-2 font-medium text-ink">{STAGE_LABEL[s.stage] ?? s.stage}</td>
                <td className="px-3 py-2"><StatusBadge meta={statusMeta(STAGE_STATUS, s.status)} size="sm" /></td>
                <td className="px-3 py-2 text-right tabular">{formatNumber(s.input_count)}</td>
                <td className="px-3 py-2 text-right tabular">{formatNumber(s.output_count)}</td>
                <td className={cn("px-3 py-2 text-right tabular", s.failed_count ? "text-bad-ink" : "")}>{formatNumber(s.failed_count)}</td>
                <td className="px-3 py-2 text-right tabular">{formatNumber(s.attempts)}</td>
                <td className="px-5 py-2 text-right tabular">{formatDuration(s.duration_ms)}</td>
              </tr>
              {(s.error || (s.details && Object.keys(s.details).length > 0)) && (
                <tr className="border-b border-border/70 bg-subtle/40">
                  <td colSpan={7} className="px-5 py-2">
                    {s.error && <p className="text-bad-ink">{s.error}</p>}
                    {s.details && (
                      <p className="mt-0.5 flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11.5px] text-ink-muted">
                        {Object.entries(s.details).map(([k, v]) => (
                          <span key={k}>{k}: <span className="text-ink-secondary">{typeof v === "object" ? JSON.stringify(v) : String(v)}</span></span>
                        ))}
                      </p>
                    )}
                  </td>
                </tr>
              )}
            </React.Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
