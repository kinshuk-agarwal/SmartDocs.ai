/** Reindex and delete flows shared by the document list and detail pages. */
import { Loader2, Trash2 } from "lucide-react";
import * as React from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";

import { ApiErrorText, IndeterminateBar } from "@/components/common";
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogTitle,
} from "@/components/ui/overlays";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/client";
import type { DocumentSummary, JobDetail } from "@/lib/api/types";
import { formatNumber, pluralize, shortId } from "@/lib/format";
import { useDeleteDocument, useReindexDocument } from "@/lib/hooks";
import { ACTIVE_JOB_STATUSES, JOB_STATUS, statusMeta } from "@/lib/status";

export type DocumentRef = Pick<DocumentSummary, "id" | "filename" | "status">;

export const canReindex = (doc: Pick<DocumentSummary, "status" | "current_version_id">) =>
  !!doc.current_version_id && doc.status !== "deleted" && doc.status !== "deleting";
export const canDelete = (doc: Pick<DocumentSummary, "status">) => doc.status !== "deleted";

/**
 * Reindexing is queued for the ingestion worker (or, in inline mode, finished within the request).
 * The toast reports what happened and links to the job record, which shows live progress.
 */
export function useReindexFlow() {
  const mutation = useReindexDocument();
  const navigate = useNavigate();
  const [pendingId, setPendingId] = React.useState<string | null>(null);

  const reindex = React.useCallback(async (doc: DocumentRef) => {
    setPendingId(doc.id);
    const toastId = toast.loading(`Reindexing ${doc.filename}…`, {
      description: "Queuing parsing, chunking, embedding and verification.",
    });
    try {
      const job: JobDetail = await mutation.mutateAsync(doc.id);
      const meta = statusMeta(JOB_STATUS, job.status);
      const view = { label: "View job", onClick: () => navigate(`/pipeline/jobs/${job.id}`) };
      if (ACTIVE_JOB_STATUSES.has(job.status)) {
        toast.success(`Reindex queued: ${doc.filename}`, {
          id: toastId, description: `The ingestion worker processes it in the background · job ${shortId(job.id)}`, action: view,
        });
        return;
      }
      const description = `${formatNumber(job.metrics.vectors_verified)} vectors verified · job ${shortId(job.id)}`;
      if (job.status === "succeeded") toast.success(`Reindexed ${doc.filename}`, { id: toastId, description, action: view });
      else toast.error(`Reindex ${meta.label.toLowerCase()}: ${doc.filename}`, {
        id: toastId, description: job.items[0]?.error ?? description, action: view,
      });
    } catch (err) {
      toast.error(`Couldn't reindex ${doc.filename}`, { id: toastId, description: <ApiErrorText error={err} /> });
    } finally {
      setPendingId(null);
    }
  }, [mutation, navigate]);

  return { reindex, pendingId };
}

export function DeleteDocumentDialog({
  doc, open, onOpenChange, onDeleted,
}: {
  doc: DocumentRef | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted?: () => void;
}) {
  const mutation = useDeleteDocument();
  const [error, setError] = React.useState<unknown>(null);

  React.useEffect(() => {
    if (open) {
      setError(null);
      mutation.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const confirm = async () => {
    if (!doc) return;
    setError(null);
    try {
      const result = await mutation.mutateAsync(doc.id);
      toast.success(`Deleted ${doc.filename}`, {
        description: `${pluralize(result.vectors_removed, "vector")}, ${pluralize(result.chunks_removed, "chunk")} and ${pluralize(result.files_removed, "stored file")} removed.`,
      });
      onOpenChange(false);
      onDeleted?.();
    } catch (err) {
      setError(err);
    }
  };

  const retryable = error instanceof ApiError && (error.code === "vector_index_error" || error.code === "storage_error");

  return (
    <AlertDialog open={open} onOpenChange={(o) => !mutation.isPending && onOpenChange(o)}>
      <AlertDialogContent>
        <div className="px-6 pt-6 pb-5">
          <div className="mb-4 flex size-10 items-center justify-center rounded-full bg-bad-soft text-bad-ink">
            <Trash2 className="size-[18px]" />
          </div>
          <AlertDialogTitle>Delete this document?</AlertDialogTitle>
          <AlertDialogDescription className="mt-2">
            <span className="font-medium break-all text-ink">{doc?.filename}</span> will be removed from search. Its vectors,
            chunks and stored files are deleted; a tombstone record and audit entry are kept. This can't be undone.
          </AlertDialogDescription>
          {mutation.isPending && <IndeterminateBar className="mt-5" label="Deleting document" />}
          {error != null && (
            <div role="alert" className="mt-4 rounded-lg border border-bad/25 bg-bad-soft px-3 py-2.5 text-[12.5px] text-bad-ink">
              <ApiErrorText error={error} />
              {retryable && <p className="mt-1 text-ink-secondary">The document is left in the “deleting” state. You can safely retry.</p>}
            </div>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t border-border bg-subtle/60 px-6 py-3.5">
          <AlertDialogCancel disabled={mutation.isPending}>Cancel</AlertDialogCancel>
          <Button variant="destructive" onClick={confirm} disabled={mutation.isPending || !doc}>
            {mutation.isPending ? <><Loader2 className="animate-spin" /> Deleting…</> : error ? "Retry delete" : "Delete document"}
          </Button>
        </div>
      </AlertDialogContent>
    </AlertDialog>
  );
}
