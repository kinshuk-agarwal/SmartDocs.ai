import {
  Clock3,
  AlertTriangle,
  Archive,
  Ban,
  CheckCircle2,
  CircleDashed,
  CircleSlash,
  Copy,
  Flag,
  Layers,
  Loader2,
  type LucideIcon,
  Tags,
  Trash2,
  XCircle,
} from "lucide-react";

export type Tone = "good" | "info" | "warn" | "bad" | "neutral";

export interface StatusMeta {
  label: string;
  tone: Tone;
  icon: LucideIcon;
  spin?: boolean;
  description?: string;
}

type Vocabulary = Record<string, StatusMeta>;

export const DOCUMENT_STATUS: Vocabulary = {
  indexed: { label: "Indexed", tone: "good", icon: CheckCircle2, description: "Every chunk of the current version has a verified vector." },
  processing: { label: "Processing", tone: "info", icon: Loader2, spin: true, description: "The first version is being ingested." },
  failed: { label: "Failed", tone: "bad", icon: XCircle, description: "No version of this document is currently searchable." },
  deleting: { label: "Deleting", tone: "warn", icon: Trash2, description: "A delete started but did not finish. Retry the delete." },
  deleted: { label: "Deleted", tone: "neutral", icon: Archive, description: "Vectors, chunks and files were removed. The record is kept for history." },
};

export const VERSION_STATUS: Vocabulary = {
  pending: { label: "Pending", tone: "neutral", icon: CircleDashed },
  processing: { label: "Processing", tone: "info", icon: Loader2, spin: true },
  indexed: { label: "Indexed", tone: "good", icon: CheckCircle2 },
  failed: { label: "Failed", tone: "bad", icon: XCircle },
  superseded: { label: "Superseded", tone: "neutral", icon: Layers },
  deleted: { label: "Deleted", tone: "neutral", icon: Archive },
};

export const JOB_STATUS: Vocabulary = {
  receiving: { label: "Receiving files", tone: "neutral", icon: Loader2, spin: true },
  queued: { label: "Queued", tone: "neutral", icon: Clock3 },
  running: { label: "Running", tone: "info", icon: Loader2, spin: true },
  succeeded: { label: "Succeeded", tone: "good", icon: CheckCircle2 },
  partially_failed: { label: "Partially failed", tone: "warn", icon: AlertTriangle },
  failed: { label: "Failed", tone: "bad", icon: XCircle },
  interrupted: { label: "Interrupted", tone: "warn", icon: Ban },
};

export const ITEM_STATUS: Vocabulary = {
  queued: { label: "Queued", tone: "neutral", icon: Clock3 },
  running: { label: "Running", tone: "info", icon: Loader2, spin: true },
  succeeded: { label: "Succeeded", tone: "good", icon: CheckCircle2 },
  duplicate: { label: "Duplicate", tone: "neutral", icon: Copy },
  failed: { label: "Failed", tone: "bad", icon: XCircle },
};

export const STAGE_STATUS: Vocabulary = {
  succeeded: { label: "Succeeded", tone: "good", icon: CheckCircle2 },
  partial: { label: "Partial", tone: "warn", icon: AlertTriangle },
  failed: { label: "Failed", tone: "bad", icon: XCircle },
};

export const CLASSIFICATION_STATUS: Vocabulary = {
  classified: { label: "Classified", tone: "good", icon: Tags, description: "Assigned to at least one knowledge domain." },
  unclassified: { label: "Unclassified", tone: "neutral", icon: CircleDashed, description: "No knowledge domain assigned yet." },
  needs_classification: { label: "Needs classification", tone: "warn", icon: Flag, description: "Flagged for (re)classification." },
};

export const CLASSIFICATION_SOURCE_LABEL: Record<string, string> = {
  manual: "Manual",
  api: "API",
  import: "Import",
  rule: "Rule",
  upload: "Set at upload",
};

export const FIELD_TYPE_LABEL: Record<string, string> = {
  string: "Short text",
  text: "Long text",
  number: "Number",
  boolean: "Yes / no",
  date: "Date",
  enum: "Choice list",
  url: "Link (URL)",
};

export function statusMeta(vocabulary: Vocabulary, status: string): StatusMeta {
  return vocabulary[status] ?? { label: humanize(status), tone: "neutral", icon: CircleSlash };
}

export const OUTCOME_LABEL: Record<string, string> = {
  created: "New document",
  new_version: "New version",
  duplicate: "Duplicate content",
  reindex: "Reindex",
  retry: "Retry",
};

export const JOB_TYPE_LABEL: Record<string, string> = {
  upload: "Upload",
  reindex: "Reindex",
  retry: "Retry",
  import: "Import",
};

export const STAGE_LABEL: Record<string, string> = {
  store: "Store",
  parse: "Parse",
  chunk: "Chunk",
  persist_chunks: "Persist chunks",
  embed: "Embed",
  index: "Index",
  verify: "Verify",
};

export const RETRYABLE_JOB_STATUSES = new Set(["failed", "partially_failed", "interrupted"]);
/** Jobs still being worked on (or waiting for a worker): their pages refresh until they finish. */
export const ACTIVE_JOB_STATUSES = new Set(["receiving", "queued", "running"]);

export function humanize(value: string): string {
  const s = value.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Tone classes shared by badges, dots and banners. */
export const TONE_CLASSES: Record<Tone, { badge: string; dot: string; bar: string; banner: string; text: string }> = {
  good: { badge: "bg-good-soft text-good-ink border-good/20", dot: "bg-good", bar: "bg-good", banner: "bg-good-soft border-good/25 text-good-ink", text: "text-good-ink" },
  info: { badge: "bg-info-soft text-info-ink border-info/20", dot: "bg-info", bar: "bg-info", banner: "bg-info-soft border-info/25 text-info-ink", text: "text-info-ink" },
  warn: { badge: "bg-warn-soft text-warn-ink border-warn/30", dot: "bg-warn", bar: "bg-warn", banner: "bg-warn-soft border-warn/30 text-warn-ink", text: "text-warn-ink" },
  bad: { badge: "bg-bad-soft text-bad-ink border-bad/20", dot: "bg-bad", bar: "bg-bad", banner: "bg-bad-soft border-bad/25 text-bad-ink", text: "text-bad-ink" },
  neutral: { badge: "bg-neutral-soft text-neutral-ink border-neutral/20", dot: "bg-neutral", bar: "bg-neutral", banner: "bg-neutral-soft border-neutral/25 text-neutral-ink", text: "text-neutral-ink" },
};
