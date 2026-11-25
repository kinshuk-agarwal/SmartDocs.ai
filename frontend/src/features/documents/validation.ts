import type { SystemInfo } from "@/lib/api/types";
import { fileExtension, formatBytes } from "@/lib/format";

export interface FileIssue {
  file: File;
  message: string;
}

export type UploadLimits = Pick<SystemInfo["limits"], "max_upload_bytes" | "max_files_per_request" | "supported_extensions">;

/**
 * Client-side mirror of the server's request-level checks (uploads.validate_content and the
 * per-request file count). The server rejects the *whole* request if any file fails these, so
 * catching them first lets the user fix the selection instead of losing the batch.
 */
export function validateSelection(files: File[], limits: UploadLimits): { issues: FileIssue[]; tooMany: boolean } {
  const issues: FileIssue[] = [];
  const allowed = new Set(limits.supported_extensions.map((e) => e.toLowerCase()));
  for (const file of files) {
    const ext = fileExtension(file.name);
    if (!ext || !allowed.has(ext)) {
      issues.push({ file, message: `Unsupported type${ext ? ` (${ext})` : ""}. Allowed: ${limits.supported_extensions.join(", ")}` });
    } else if (file.size === 0) {
      issues.push({ file, message: "File is empty" });
    } else if (file.size > limits.max_upload_bytes) {
      issues.push({ file, message: `Larger than the ${formatBytes(limits.max_upload_bytes)} limit` });
    }
  }
  return { issues, tooMany: files.length > limits.max_files_per_request };
}

/** Merge newly picked files into the selection, skipping exact repeats (same name, size and mtime). */
export function mergeFiles(current: File[], added: File[]): File[] {
  const key = (f: File) => `${f.name}|${f.size}|${f.lastModified}`;
  const seen = new Set(current.map(key));
  return [...current, ...added.filter((f) => !seen.has(key(f)))];
}
