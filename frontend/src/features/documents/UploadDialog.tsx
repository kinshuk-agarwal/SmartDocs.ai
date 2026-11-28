import { AlertTriangle, ArrowUpRight, FileUp, Loader2, UploadCloud, X } from "lucide-react";
import * as React from "react";
import { Link } from "react-router";

import {
  ApiErrorText, Banner, ErrorCode, FileTypeIcon, IndeterminateBar, ProgressBar, StatusBadge,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/overlays";
import { ApiError, type UploadProgress } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import type { JobDetail, UploadItem, UploadResponse } from "@/lib/api/types";
import { fileExtension, formatBytes, shortId } from "@/lib/format";
import { useDomains, useInvalidateContent, useJob, useSystemInfo } from "@/lib/hooks";
import { ACTIVE_JOB_STATUSES, ITEM_STATUS, JOB_STATUS, OUTCOME_LABEL, STAGE_LABEL, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { type ScopeChoice, scopeForUpload, scopeLabel, UploadScopePicker } from "./UploadScopePicker";
import { mergeFiles, validateSelection } from "./validation";

type Phase =
  | { kind: "select" }
  | { kind: "sending"; progress: UploadProgress }
  | { kind: "processing"; jobId: string; items: UploadItem[]; scope: string | null }
  | { kind: "done"; jobId: string; jobStatus: string; items: UploadItem[]; scope: string | null }
  | { kind: "rejected"; error: unknown };

export function UploadDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const system = useSystemInfo();
  const invalidate = useInvalidateContent();
  const [files, setFiles] = React.useState<File[]>([]);
  const [phase, setPhase] = React.useState<Phase>({ kind: "select" });
  const [dragging, setDragging] = React.useState(false);
  const [scope, setScope] = React.useState<ScopeChoice>({ kind: "unset" });
  const [temporary, setTemporary] = React.useState(false);
  const domains = useDomains();
  const inputRef = React.useRef<HTMLInputElement>(null);

  const limits = system.data?.limits;
  const validation = limits ? validateSelection(files, limits) : { issues: [], tooMany: false };
  const issueFor = new Map(validation.issues.map((i) => [i.file, i.message]));
  const busy = phase.kind === "sending";
  const scopeMissing = scope.kind === "unset";
  const canSubmit = !!limits && files.length > 0 && validation.issues.length === 0 && !validation.tooMany && !busy && !scopeMissing;

  React.useEffect(() => {
    if (!open) {
      setFiles([]);
      setPhase({ kind: "select" });
      setScope({ kind: "unset" });
      setTemporary(false);
    }
  }, [open]);

  const addFiles = (list: FileList | null) => {
    if (!list?.length) return;
    setFiles((prev) => mergeFiles(prev, Array.from(list)));
    if (phase.kind !== "select") setPhase({ kind: "select" });
  };

  const submit = async () => {
    if (!canSubmit) return;
    setPhase({ kind: "sending", progress: { phase: "uploading", loaded: 0, total: files.reduce((n, f) => n + f.size, 0) } });
    try {
      const label = scopeLabel(scope, domains.data?.domains);
      const res: UploadResponse = await api.upload(files, (progress) => setPhase({ kind: "sending", progress }), undefined, scopeForUpload(scope), temporary);
      setPhase(ACTIVE_JOB_STATUSES.has(res.job_status)
        ? { kind: "processing", jobId: res.job_id, items: res.documents, scope: label }
        : { kind: "done", jobId: res.job_id, jobStatus: res.job_status, items: res.documents, scope: label });
      setFiles([]);
    } catch (err) {
      // Every file failed: the job exists and carries per-file results.
      if (err instanceof ApiError && err.uploadItems && err.jobId) {
        setPhase({ kind: "done", jobId: err.jobId, jobStatus: "failed", items: err.uploadItems, scope: scopeLabel(scope, domains.data?.domains) });
        setFiles([]);
      } else {
        setPhase({ kind: "rejected", error: err });
      }
    } finally {
      void invalidate();
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="max-w-2xl" hideClose={busy} onInteractOutside={(e) => busy && e.preventDefault()} onEscapeKeyDown={(e) => busy && e.preventDefault()}>
        <DialogHeader>
          <DialogTitle>Upload documents</DialogTitle>
          <DialogDescription>
            {limits
              ? `${limits.supported_extensions.join(", ").toUpperCase().replace(/\./g, "")} · up to ${formatBytes(limits.max_upload_bytes)} each · ${limits.max_files_per_request} files per upload`
              : "Loading upload limits…"}
          </DialogDescription>
        </DialogHeader>

        <div className="max-h-[60vh] space-y-4 overflow-y-auto px-6 py-5 scrollbar-thin">
          {system.isError && <Banner tone="bad" title="Can't load upload limits"><ApiErrorText error={system.error} /></Banner>}

          {phase.kind === "processing" ? (
            <JobProgress
              jobId={phase.jobId}
              items={phase.items}
              onFinished={(job) => {
                void invalidate();
                setPhase({ kind: "done", jobId: phase.jobId, jobStatus: job.status, items: mergeItems(phase.items, job), scope: phase.scope });
              }}
            />
          ) : phase.kind === "done" ? (
            <UploadResults jobId={phase.jobId} jobStatus={phase.jobStatus} items={phase.items} scope={phase.scope} onClose={() => onOpenChange(false)} />
          ) : phase.kind === "sending" ? (
            <SendingState progress={phase.progress} fileCount={files.length} />
          ) : (
            <>
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragging(false);
                  addFiles(e.dataTransfer.files);
                }}
                className={cn(
                  "flex flex-col items-center justify-center rounded-xl border-[1.5px] border-dashed px-6 py-9 text-center transition-colors",
                  dragging ? "border-brand bg-brand-softer" : "border-border-strong bg-subtle/40",
                )}
              >
                <div className="mb-3 flex size-11 items-center justify-center rounded-xl bg-surface text-brand shadow-card">
                  <UploadCloud className="size-5" />
                </div>
                <p className="text-[14px] font-medium text-ink">Drop files here</p>
                <p className="mt-1 text-[12.5px] text-ink-muted">or</p>
                <Button variant="outline" size="sm" className="mt-2" onClick={() => inputRef.current?.click()} disabled={!limits}>
                  Browse files
                </Button>
                <input
                  ref={inputRef}
                  type="file"
                  multiple
                  hidden
                  data-testid="upload-input"
                  accept={limits?.supported_extensions.join(",")}
                  onChange={(e) => {
                    addFiles(e.target.files);
                    e.target.value = "";
                  }}
                />
              </div>

              {phase.kind === "rejected" && (
                <Banner tone="bad" title="Upload rejected — nothing was stored">
                  <ApiErrorText error={phase.error} />
                </Banner>
              )}
              {validation.tooMany && limits && (
                <Banner tone="warn" title={`Too many files (${files.length})`}>
                  Upload at most {limits.max_files_per_request} files at a time.
                </Banner>
              )}

              {files.length > 0 && (
                <ul className="divide-y divide-border rounded-lg border border-border" aria-label="Selected files">
                  {files.map((file) => {
                    const issue = issueFor.get(file);
                    return (
                      <li key={`${file.name}-${file.size}-${file.lastModified}`} className="flex items-center gap-3 px-3.5 py-2.5">
                        <FileTypeIcon fileType={fileExtension(file.name)} size="sm" />
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-[13px] font-medium text-ink">{file.name}</p>
                          <p className={cn("text-[12px]", issue ? "text-bad-ink" : "text-ink-muted")}>
                            {issue ? <span className="inline-flex items-center gap-1"><AlertTriangle className="size-3" />{issue}</span> : formatBytes(file.size)}
                          </p>
                        </div>
                        <Button variant="ghost" size="icon-sm" aria-label={`Remove ${file.name}`} onClick={() => setFiles((f) => f.filter((x) => x !== file))}>
                          <X />
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              )}

              <UploadScopePicker value={scope} onChange={setScope} disabled={busy} />
              <label className="flex items-start gap-2 text-[13px] text-ink">
                <input
                  type="checkbox"
                  checked={temporary}
                  disabled={busy}
                  onChange={(e) => setTemporary(e.target.checked)}
                  className="mt-0.5 size-4 accent-[var(--color-brand)]"
                />
                <span>
                  Temporary: delete when I sign out
                  <span className="block text-[12px] text-ink-muted">These documents, their extracted text, chunks and vectors are removed when this session ends. Other documents are not affected.</span>
                </span>
              </label>
              {files.length > 0 && scopeMissing && (
                <p className="text-[12px] text-ink-muted" role="note">
                  Choose the knowledge domain these documents belong to, or “Unclassified” if you're not sure.
                </p>
              )}
            </>
          )}
        </div>

        <DialogFooter>
          {phase.kind === "processing" ? (
            <>
              <span className="mr-auto text-[12px] text-ink-muted">Processing continues if you close this window.</span>
              <Button variant="outline" asChild><Link to={`/pipeline/jobs/${phase.jobId}`} onClick={() => onOpenChange(false)}>View job</Link></Button>
              <Button onClick={() => onOpenChange(false)}>Close</Button>
            </>
          ) : phase.kind === "done" ? (
            <>
              <Button variant="outline" onClick={() => setPhase({ kind: "select" })}>Upload more</Button>
              <Button onClick={() => onOpenChange(false)}>Done</Button>
            </>
          ) : (
            <>
              <span className="mr-auto text-[12px] text-ink-muted">
                {files.length > 0 && !busy && `${files.length} file${files.length === 1 ? "" : "s"} · ${formatBytes(files.reduce((n, f) => n + f.size, 0))}`}
              </span>
              <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>Cancel</Button>
              <Button onClick={submit} disabled={!canSubmit}>
                {busy ? <><Loader2 className="animate-spin" /> Working…</> : <><FileUp /> Upload and index</>}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SendingState({ progress, fileCount }: { progress: UploadProgress; fileCount: number }) {
  const uploading = progress.phase === "uploading";
  const pct = progress.total > 0 ? (progress.loaded / progress.total) * 100 : 0;
  return (
    <div className="py-6" aria-live="polite">
      <div className="mb-5 flex items-center gap-3">
        <div className="flex size-10 items-center justify-center rounded-xl bg-brand-soft text-brand">
          <Loader2 className="size-5 animate-spin" />
        </div>
        <div>
          <p className="text-[14px] font-medium text-ink">
            {uploading ? `Uploading ${fileCount} file${fileCount === 1 ? "" : "s"}…` : "Storing and queuing…"}
          </p>
          <p className="text-[12.5px] text-ink-muted">
            {uploading
              ? `${formatBytes(progress.loaded)} of ${formatBytes(progress.total)} sent`
              : "Saving the files and queuing them for processing."}
          </p>
        </div>
      </div>
      {uploading ? <ProgressBar value={pct} label="Upload progress" /> : <IndeterminateBar label="Indexing in progress" />}
    </div>
  );
}

/** Final per-file results: the job's item states, keeping what only the upload response knew. */
function mergeItems(uploaded: UploadItem[], job: JobDetail): UploadItem[] {
  return [...job.items].sort((a, b) => a.position - b.position).map((item, i) => ({
    ...uploaded[i],
    filename: item.filename, outcome: item.outcome, status: item.status, document_id: item.document_id,
    document_version_id: item.document_version_id, error: item.error, error_code: item.error_code,
  }));
}

/** Live per-file progress of a queued upload, polled from the job until it finishes. */
function JobProgress({ jobId, items, onFinished }: { jobId: string; items: UploadItem[]; onFinished: (job: JobDetail) => void }) {
  const job = useJob(jobId);
  const finished = job.data && !ACTIVE_JOB_STATUSES.has(job.data.status) ? job.data : null;
  React.useEffect(() => {
    if (finished) onFinished(finished);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finished?.status]);

  const d = job.data;
  const rows = d ? [...d.items].sort((a, b) => a.position - b.position) : null;
  const waiting = d?.status === "queued";
  return (
    <div className="space-y-4" aria-live="polite">
      <div className="flex items-center gap-3">
        <div className="flex size-10 items-center justify-center rounded-xl bg-brand-soft text-brand"><Loader2 className="size-5 animate-spin" /></div>
        <div className="min-w-0">
          <p className="text-[14px] font-medium text-ink">
            {!d ? "Queued" : waiting ? (d.next_attempt_at ? "Retrying automatically…" : "Waiting for the ingestion worker…") : `Processing · attempt ${d.attempts} of ${d.max_attempts}`}
          </p>
          <p className="text-[12.5px] text-ink-muted">Files are stored. Parsing, chunking, embedding and verification run in the background.</p>
        </div>
      </div>
      {job.isError && <Banner tone="warn" title="Can't load progress right now"><ApiErrorText error={job.error} /></Banner>}
      <ul className="divide-y divide-border rounded-lg border border-border" aria-label="Processing progress">
        {(rows ?? items).map((item, i) => {
          const stage = rows ? (rows[i].current_stage ?? null) : null;
          return (
            <li key={`${item.filename}-${i}`} className="flex items-center gap-3 px-3.5 py-2.5">
              <FileTypeIcon fileType={fileExtension(item.filename)} size="sm" />
              <div className="min-w-0 flex-1">
                <p className="truncate text-[13px] font-medium text-ink">{item.filename}</p>
                <p className="text-[12px] text-ink-muted">
                  {item.status === "running" && stage ? `${STAGE_LABEL[stage] ?? stage}…` : item.status === "queued" ? "Waiting" : (item.error ?? "")}
                </p>
              </div>
              <StatusBadge meta={statusMeta(ITEM_STATUS, item.status)} size="sm" />
            </li>
          );
        })}
      </ul>
      {waiting && !d?.next_attempt_at && (
        <p className="text-[12px] text-ink-muted">
          If this does not start, the worker may not be running: start it with <code>python -m smartdocs_ai.worker</code>.
        </p>
      )}
    </div>
  );
}

const SCOPE_RESULT: Record<string, (scope: string | null) => string> = {
  applied: (scope) => (scope ? `Classified under ${scope}` : "Classified with the chosen domain"),
  kept_existing: () => "New version: the document's existing classification was kept",
  not_applied: () => "Not classified (no new document was created)",
};

export function UploadResults({ jobId, jobStatus, items, scope = null, onClose }: {
  jobId: string; jobStatus: string; items: UploadItem[]; scope?: string | null; onClose?: () => void;
}) {
  const succeeded = items.filter((i) => i.status === "succeeded").length;
  const duplicates = items.filter((i) => i.status === "duplicate").length;
  const failed = items.filter((i) => i.status === "failed").length;
  const meta = statusMeta(JOB_STATUS, jobStatus);
  return (
    <div className="space-y-4" aria-live="polite">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <StatusBadge meta={meta} />
          <span className="text-[13px] text-ink-secondary">
            {[succeeded && `${succeeded} indexed`, duplicates && `${duplicates} duplicate`, failed && `${failed} failed`].filter(Boolean).join(" · ")}
          </span>
        </div>
        <Link to={`/pipeline/jobs/${jobId}`} onClick={onClose} className="inline-flex items-center gap-1 text-[12.5px] font-medium text-brand hover:underline">
          Job {shortId(jobId)} <ArrowUpRight className="size-3.5" />
        </Link>
      </div>
      <ul className="divide-y divide-border rounded-lg border border-border" aria-label="Upload results">
        {items.map((item, i) => (
          <li key={`${item.filename}-${i}`} className="flex items-start gap-3 px-3.5 py-3">
            <FileTypeIcon fileType={fileExtension(item.filename)} size="sm" />
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                {item.document_id ? (
                  <Link to={`/documents/${item.document_id}`} onClick={onClose} className="truncate text-[13px] font-medium text-ink hover:text-brand hover:underline">
                    {item.filename}
                  </Link>
                ) : (
                  <span className="truncate text-[13px] font-medium text-ink">{item.filename}</span>
                )}
                {item.version_number != null && <span className="text-[12px] text-ink-muted">v{item.version_number}</span>}
              </div>
              <p className="mt-0.5 text-[12px] text-ink-muted">{item.outcome ? OUTCOME_LABEL[item.outcome] ?? item.outcome : "Not processed"}</p>
              {item.classification ? (
                <p className="mt-0.5 text-[12px] text-ink-secondary">{SCOPE_RESULT[item.classification]?.(scope) ?? item.classification}</p>
              ) : item.outcome === "created" ? (
                <p className="mt-0.5 text-[12px] text-ink-muted">Unclassified</p>
              ) : null}
              {item.error && (
                <p className="mt-1.5 text-[12.5px] text-bad-ink">
                  {item.error} {item.error_code && <ErrorCode code={item.error_code} className="ml-1" />}
                </p>
              )}
            </div>
            <StatusBadge meta={statusMeta(ITEM_STATUS, item.status)} size="sm" />
          </li>
        ))}
      </ul>
      {failed > 0 && (
        <p className="text-[12px] text-ink-muted">
          Failed files are recorded on the job. Server-side failures can be retried from the{" "}
          <Link to={`/pipeline/jobs/${jobId}`} onClick={onClose} className="text-brand hover:underline">job page</Link>.
        </p>
      )}
    </div>
  );
}
