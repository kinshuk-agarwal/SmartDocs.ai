/**
 * Formatting helpers. All API timestamps are UTC ISO 8601 ("...Z"); they are displayed in the
 * viewer's local time zone, with the exact UTC value available as a tooltip.
 */

/** Parse an API timestamp. A value without an offset is treated as UTC (never as local time). */
export function parseUtc(value: string): Date {
  const hasOffset = /(Z|[+-]\d{2}:?\d{2})$/i.test(value);
  return new Date(hasOffset ? value : `${value}Z`);
}

const dateTimeFmt = new Intl.DateTimeFormat(undefined, {
  month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit",
});
const dateFmt = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" });
const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" });

export function formatDateTime(value: string | Date): string {
  return dateTimeFmt.format(typeof value === "string" ? parseUtc(value) : value);
}

export function formatDate(value: string | Date): string {
  return dateFmt.format(typeof value === "string" ? parseUtc(value) : value);
}

export function formatTime(value: string | Date): string {
  return timeFmt.format(typeof value === "string" ? parseUtc(value) : value);
}

/** Exact UTC form for tooltips, e.g. "2026-11-20 12:48:11 UTC". */
export function formatUtc(value: string | Date): string {
  const d = typeof value === "string" ? parseUtc(value) : value;
  return `${d.toISOString().replace("T", " ").replace(/\.\d+Z$/, "")} UTC`;
}

export function formatRelative(value: string | Date, now: Date = new Date()): string {
  const d = typeof value === "string" ? parseUtc(value) : value;
  const seconds = Math.round((now.getTime() - d.getTime()) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days} d ago`;
  return formatDate(d);
}

const numberFmt = new Intl.NumberFormat();
export function formatNumber(n: number | null | undefined): string {
  return n === null || n === undefined ? "—" : numberFmt.format(n);
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s - m * 60)} s`;
}

/** "sentence-transformers/all-MiniLM-L6-v2" -> "all-MiniLM-L6-v2" (full name belongs in a tooltip). */
export function modelLabel(name: string | null | undefined): string {
  if (!name) return "—";
  return name.split("/").pop() || name;
}

export function shortId(id: string | null | undefined, length = 8): string {
  return id ? id.slice(0, length) : "—";
}

export function pluralize(n: number, singular: string, plural = `${singular}s`): string {
  return `${formatNumber(n)} ${n === 1 ? singular : plural}`;
}

export function fileExtension(filename: string): string {
  const i = filename.lastIndexOf(".");
  return i >= 0 ? filename.slice(i).toLowerCase() : "";
}

/** "p. 3", "row 12" or "" for a retrieved chunk. */
export function locationLabel(meta: { page?: number | null; row?: number | null }): string {
  if (meta.page != null) return `p. ${meta.page}`;
  if (meta.row != null) return `row ${meta.row}`;
  return "";
}
