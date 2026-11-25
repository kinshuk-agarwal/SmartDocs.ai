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
import type { UploadItem, UploadResponse } from "@/lib/api/types";
import { fileExtension, formatBytes, shortId } from "@/lib/format";
import { useInvalidateContent, useSystemInfo } from "@/lib/hooks";
import { ITEM_STATUS, JOB_STATUS, OUTCOME_LABEL, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { mergeFiles, validateSelection } from "./validation";

type Phase =
  | { kind: "select" }
  | { kind: "sending"; progress: UploadProgress }
  | { kind: "done"; jobId: string; jobStatus: string; items: UploadItem[] }
  | { kind: "rejected"; error: unknown };

export function UploadDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const system = useSystemInfo();
  const invalidate = useInvalidateContent();
  const [files, setFiles] = React.useState<File[]>([]);
  const [phase, setPhase] = React.useState<Phase>({ kind: "select" });
  const [dragging, setDragging] = React.useState(false);
  const inputRef = React.useRef<HTMLInputElement>(null);

  const limits = system.data?.limits;
  const validation = limits ? validateSelection(files, limits) : { issues: [], tooMany: false };
  const issueFor = new Map(validation.issues.map((i) => [i.file, i.message]));
  const busy = phase.kind === "sending";
  const canSubmit = !!limits && files.length > 0 && validation.issues.length === 0 && !validation.tooMany && !busy;

  React.useEffect(() => {
    if (!open) {
      setFiles([]);
      setPhase({ kind: "select" });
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
      const res: UploadResponse = await api.upload(files, (progress) => setPhase({ kind: "sending", progress }));
      setPhase({ kind: "done", jobId: res.job_id, jobStatus: res.job_status, items: res.documents });
      setFiles([]);
    } catch (err) {
      // Every file failed: the job exists and carries per-file results.
      if (err instanceof ApiError && err.uploadItems && err.jobId) {
        setPhase({ kind: "done", jobId: err.jobId, jobStatus: "failed", items: err.uploadItems });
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

          {phase.kind === "done" ? (
            <UploadResults jobId={phase.jobId} jobStatus={phase.jobStatus} items={phase.items} onClose={() => onOpenChange(false)} />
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
            </>
          )}
        </div>

        <DialogFooter>
          {phase.kind === "done" ? (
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
            {uploading ? `Uploading ${fileCount} file${fileCount === 1 ? "" : "s"}…` : "Indexing on the server…"}
          </p>
          <p className="text-[12.5px] text-ink-muted">
            {uploading
              ? `${formatBytes(progress.loaded)} of ${formatBytes(progress.total)} sent`
              : "Parsing, chunking, embedding and verifying. Results appear when the job finishes."}
          </p>
        </div>
      </div>
      {uploading ? <ProgressBar value={pct} label="Upload progress" /> : <IndeterminateBar label="Indexing in progress" />}
      {!uploading && (
        <p className="mt-4 text-[12px] text-ink-muted">
          Ingestion runs synchronously, so there is no per-stage progress to show while it works. Keep this window open.
        </p>
      )}
    </div>
  );
}

export function UploadResults({ jobId, jobStatus, items, onClose }: { jobId: string; jobStatus: string; items: UploadItem[]; onClose?: () => void }) {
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
