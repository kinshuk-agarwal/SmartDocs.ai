/** Reusable, data-agnostic building blocks shared by every screen. */
import { AlertCircle, Check, ChevronLeft, ChevronRight, Clock3, Copy, FileSpreadsheet, FileText, FileType2, Hash, Info, RefreshCw, WifiOff } from "lucide-react";
import * as React from "react";
import { Link } from "react-router";

import { ApiError } from "@/lib/api/client";
import { formatDateTime, formatNumber, formatRelative, formatUtc } from "@/lib/format";
import { type StatusMeta, TONE_CLASSES, type Tone } from "@/lib/status";
import { cn } from "@/lib/utils";
import { Button } from "./ui/button";
import { Tooltip } from "./ui/overlays";
import { Card, Skeleton } from "./ui/primitives";

// --------------------------------------------------------------------------- page header

export interface Crumb {
  label: string;
  to?: string;
}

export function PageHeader({
  title, description, crumbs, actions, meta, className,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  crumbs?: Crumb[];
  actions?: React.ReactNode;
  meta?: React.ReactNode;
  className?: string;
}) {
  return (
    <header className={cn("mb-7", className)}>
      {crumbs && crumbs.length > 0 && (
        <nav aria-label="Breadcrumb" className="mb-3 flex min-w-0 items-center gap-1.5 text-[12.5px] text-ink-muted">
          {crumbs.map((c, i) => (
            <React.Fragment key={`${c.label}-${i}`}>
              {i > 0 && <ChevronRight className="size-3.5 shrink-0 text-ink-faint" />}
              {c.to ? (
                <Link to={c.to} className="truncate transition-colors hover:text-ink">{c.label}</Link>
              ) : (
                <span className="truncate text-ink-secondary" aria-current="page">{c.label}</span>
              )}
            </React.Fragment>
          ))}
        </nav>
      )}
      <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
        <div className="min-w-0">
          <h1 className="font-display text-[28px] leading-[1.15] font-semibold text-ink break-words md:text-[32px]">{title}</h1>
          {description && <p className="mt-2 max-w-2xl text-[14px] text-ink-muted">{description}</p>}
          {meta && <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-[12.5px] text-ink-muted">{meta}</div>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
    </header>
  );
}

// --------------------------------------------------------------------------- status

export function StatusBadge({ meta, size = "default", className }: { meta: StatusMeta; size?: "sm" | "default"; className?: string }) {
  const Icon = meta.icon;
  return (
    <Tooltip content={meta.description}>
      <span
        className={cn(
          "inline-flex items-center gap-1 rounded-full border font-medium whitespace-nowrap",
          size === "sm" ? "h-5 px-1.5 text-[11px]" : "h-[22px] px-2 text-[11.5px]",
          TONE_CLASSES[meta.tone].badge,
          className,
        )}
      >
        <Icon className={cn("size-3 shrink-0", meta.spin && "animate-spin")} aria-hidden />
        {meta.label}
      </span>
    </Tooltip>
  );
}

export function ToneDot({ tone, className }: { tone: Tone; className?: string }) {
  return <span aria-hidden className={cn("inline-block size-2 shrink-0 rounded-full", TONE_CLASSES[tone].dot, className)} />;
}

export function Banner({
  tone = "info", title, children, action, className, icon,
}: {
  tone?: Tone;
  title?: React.ReactNode;
  children?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
  icon?: React.ReactNode;
}) {
  return (
    <div role={tone === "bad" ? "alert" : "status"} className={cn("flex gap-3 rounded-lg border px-4 py-3 text-[13px]", TONE_CLASSES[tone].banner, className)}>
      <span className="mt-0.5 shrink-0 [&_svg]:size-4">{icon ?? (tone === "bad" || tone === "warn" ? <AlertCircle /> : <Info />)}</span>
      <div className="min-w-0 flex-1 space-y-1">
        {title && <div className="font-medium">{title}</div>}
        {children && <div className="text-ink-secondary break-words">{children}</div>}
      </div>
      {action && <div className="shrink-0 self-center">{action}</div>}
    </div>
  );
}

// --------------------------------------------------------------------------- time

/** A UTC API timestamp rendered in local time; the exact UTC value is in the tooltip. */
export function Timestamp({ value, mode = "relative", className }: { value: string | null | undefined; mode?: "relative" | "absolute"; className?: string }) {
  if (!value) return <span className={cn("text-ink-faint", className)}>—</span>;
  const label = mode === "relative" ? formatRelative(value) : formatDateTime(value);
  return (
    <Tooltip content={mode === "relative" ? `${formatDateTime(value)} · ${formatUtc(value)}` : formatUtc(value)}>
      <time dateTime={value} className={cn("tabular whitespace-nowrap", className)}>{label}</time>
    </Tooltip>
  );
}

// --------------------------------------------------------------------------- empty / error / unavailable

export function EmptyState({
  icon, title, description, action, className, compact = false,
}: {
  icon?: React.ReactNode;
  title: React.ReactNode;
  description?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
  compact?: boolean;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center text-center", compact ? "px-4 py-8" : "px-6 py-14", className)}>
      {icon && (
        <div className="mb-4 flex size-11 items-center justify-center rounded-xl border border-border bg-subtle text-ink-muted [&_svg]:size-5">
          {icon}
        </div>
      )}
      <p className="text-[14px] font-semibold text-ink">{title}</p>
      {description && <p className="mt-1.5 max-w-sm text-[13px] text-ink-muted">{description}</p>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function ErrorState({ error, onRetry, title, className, compact }: {
  error: unknown;
  onRetry?: () => void;
  title?: string;
  className?: string;
  compact?: boolean;
}) {
  const api = error instanceof ApiError ? error : undefined;
  const network = api?.isNetworkError;
  return (
    <EmptyState
      compact={compact}
      className={className}
      icon={network ? <WifiOff /> : <AlertCircle />}
      title={title ?? (network ? "Backend unavailable" : "Something went wrong")}
      description={
        <span className="block">
          <span className="block">{api ? api.detail : "An unexpected error occurred while loading this view."}</span>
          {api && !network && <ErrorCode code={api.code} status={api.status} className="mt-2" />}
        </span>
      }
      action={onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RefreshCw /> Try again
        </Button>
      )}
    />
  );
}

export function ErrorCode({ code, status, className }: { code: string; status?: number; className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 font-mono text-[11px] text-ink-muted", className)}>
      {status ? <span className="rounded bg-muted px-1 py-px">{status}</span> : null}
      <span>{code}</span>
    </span>
  );
}

/** Inline description of an ApiError for banners and dialogs. */
export function ApiErrorText({ error }: { error: unknown }) {
  if (error instanceof ApiError) {
    return (
      <span>
        {error.detail} <ErrorCode code={error.code} status={error.status || undefined} className="ml-1 align-middle" />
      </span>
    );
  }
  return <span>{error instanceof Error ? error.message : "Unexpected error"}</span>;
}

/** Clearly labelled placeholder for a capability that does not exist yet. Never fake data. */
export function Unavailable({ title, description, icon, className }: { title: string; description: React.ReactNode; icon?: React.ReactNode; className?: string }) {
  return (
    <div className={cn("rounded-lg border border-dashed border-border-strong bg-subtle/50 px-5 py-6 text-center", className)}>
      <div className="mx-auto mb-3 flex size-9 items-center justify-center rounded-lg bg-surface text-ink-muted shadow-card [&_svg]:size-4">
        {icon ?? <Clock3 />}
      </div>
      <p className="text-[13px] font-semibold text-ink">{title}</p>
      <p className="mx-auto mt-1 max-w-xs text-[12.5px] text-ink-muted">{description}</p>
      <span className="mt-3 inline-flex h-5 items-center rounded-full border border-border bg-surface px-2 text-[10.5px] font-medium tracking-wide text-ink-muted uppercase">
        Not available yet
      </span>
    </div>
  );
}

// --------------------------------------------------------------------------- pagination

export function Pagination({
  total, limit, offset, onChange, itemLabel = "items", className,
}: {
  total: number;
  limit: number;
  offset: number;
  onChange: (offset: number) => void;
  itemLabel?: string;
  className?: string;
}) {
  const start = total === 0 ? 0 : offset + 1;
  const end = Math.min(offset + limit, total);
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  return (
    <div className={cn("flex flex-wrap items-center justify-between gap-3 text-[12.5px] text-ink-muted", className)}>
      <span className="tabular" aria-live="polite">
        {total === 0 ? `No ${itemLabel}` : <>Showing <span className="text-ink">{formatNumber(start)}–{formatNumber(end)}</span> of <span className="text-ink">{formatNumber(total)}</span> {itemLabel}</>}
      </span>
      <div className="flex items-center gap-1.5">
        <span className="mr-1.5 tabular">Page {page} of {pages}</span>
        <Button variant="outline" size="icon-sm" aria-label="Previous page" disabled={offset <= 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          <ChevronLeft />
        </Button>
        <Button variant="outline" size="icon-sm" aria-label="Next page" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)}>
          <ChevronRight />
        </Button>
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- files & ids

const FILE_STYLES: Record<string, { icon: typeof FileText; className: string; label: string }> = {
  pdf: { icon: FileType2, className: "text-[#b4442f] bg-[#fbeae6] border-[#f0d3cc]", label: "PDF" },
  csv: { icon: FileSpreadsheet, className: "text-[#23865a] bg-[#e6f2eb] border-[#cfe6d8]", label: "CSV" },
  md: { icon: Hash, className: "text-[#3d6fc4] bg-[#e9eff9] border-[#d3dff2]", label: "MD" },
  txt: { icon: FileText, className: "text-ink-secondary bg-subtle border-border", label: "TXT" },
};

export function FileTypeIcon({ fileType, size = "md" }: { fileType: string | undefined; size?: "sm" | "md" }) {
  const key = (fileType ?? "").replace(/^\./, "").toLowerCase();
  const style = FILE_STYLES[key] ?? FILE_STYLES.txt;
  const Icon = style.icon;
  return (
    <span
      aria-label={`${style.label} file`}
      className={cn(
        "relative inline-flex shrink-0 items-center justify-center rounded-md border",
        size === "sm" ? "size-7 [&_svg]:size-3.5" : "size-9 [&_svg]:size-[18px]",
        style.className,
      )}
    >
      <Icon aria-hidden />
    </span>
  );
}

export function fileTypeLabel(fileType: string | undefined) {
  const key = (fileType ?? "").replace(/^\./, "").toLowerCase();
  return FILE_STYLES[key]?.label ?? key.toUpperCase();
}

export function CopyableId({ value, display, className }: { value: string; display?: string; className?: string }) {
  const [copied, setCopied] = React.useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      /* clipboard can be unavailable (insecure context); the value is still selectable */
    }
  };
  return (
    <span className={cn("inline-flex max-w-full items-center gap-1 font-mono text-[12px] text-ink-secondary", className)}>
      <span className="truncate select-all" title={value}>{display ?? value}</span>
      <button type="button" onClick={copy} aria-label="Copy to clipboard" className="rounded p-0.5 text-ink-faint transition-colors hover:bg-muted hover:text-ink">
        {copied ? <Check className="size-3.5 text-good" /> : <Copy className="size-3.5" />}
      </button>
    </span>
  );
}

// --------------------------------------------------------------------------- data display

export function StatTile({
  label, value, hint, icon, loading, className, tone,
}: {
  label: string;
  value: React.ReactNode;
  hint?: React.ReactNode;
  icon?: React.ReactNode;
  loading?: boolean;
  className?: string;
  tone?: Tone;
}) {
  return (
    <Card className={cn("px-5 py-4", className)}>
      <div className="flex items-center justify-between gap-2 text-[12.5px] font-medium text-ink-muted">
        <span>{label}</span>
        {icon && <span className={cn("text-ink-faint [&_svg]:size-4", tone && TONE_CLASSES[tone].text)}>{icon}</span>}
      </div>
      {loading ? (
        <Skeleton className="mt-3 h-8 w-20" />
      ) : (
        <div className="mt-2 font-display text-[30px] leading-none font-semibold tracking-tight text-ink tabular">{value}</div>
      )}
      {hint && <div className="mt-2 text-[12px] text-ink-muted">{hint}</div>}
    </Card>
  );
}

export function KeyValueList({ items, className }: { items: { label: React.ReactNode; value: React.ReactNode; mono?: boolean }[]; className?: string }) {
  return (
    <dl className={cn("divide-y divide-border/80", className)}>
      {items.map((item, i) => (
        <div key={i} className="flex items-start justify-between gap-6 py-2.5 text-[13px]">
          <dt className="shrink-0 text-ink-muted">{item.label}</dt>
          <dd className={cn("min-w-0 text-right break-words text-ink", item.mono && "font-mono text-[12px]")}>{item.value ?? <span className="text-ink-faint">—</span>}</dd>
        </div>
      ))}
    </dl>
  );
}

export function SectionCard({
  title, description, actions, children, className, contentClassName, flush = false,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  contentClassName?: string;
  flush?: boolean;
}) {
  return (
    <Card className={className}>
      <div className="flex items-start justify-between gap-4 px-5 pt-4 pb-3">
        <div className="min-w-0">
          <h2 className="text-[14px] font-semibold text-ink">{title}</h2>
          {description && <p className="mt-0.5 text-[12.5px] text-ink-muted">{description}</p>}
        </div>
        {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
      </div>
      <div className={cn(flush ? "" : "px-5 pb-5", contentClassName)}>{children}</div>
    </Card>
  );
}

/** Honest "the server is working on it" bar: no fake percentage. */
export function IndeterminateBar({ className, label }: { className?: string; label: string }) {
  return (
    <div role="progressbar" aria-label={label} aria-busy="true" className={cn("relative h-1.5 w-full overflow-hidden rounded-full bg-brand-soft", className)}>
      <div className="absolute inset-y-0 left-0 w-2/5 rounded-full bg-brand animate-indeterminate" />
    </div>
  );
}

export function ProgressBar({ value, label, className }: { value: number; label: string; className?: string }) {
  const pct = Math.max(0, Math.min(100, value));
  return (
    <div role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} className={cn("h-1.5 w-full overflow-hidden rounded-full bg-brand-soft", className)}>
      <div className="h-full rounded-full bg-brand transition-[width] duration-200" style={{ width: `${pct}%` }} />
    </div>
  );
}
