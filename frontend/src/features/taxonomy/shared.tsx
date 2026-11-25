/** Small taxonomy building blocks shared by the Taxonomy admin screen and the document screens. */
import { Loader2, Star, Trash2 } from "lucide-react";
import * as React from "react";

import { ApiErrorText, IndeterminateBar } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogTitle, Tooltip,
} from "@/components/ui/overlays";
import { Badge, Label } from "@/components/ui/primitives";
import type { DomainOut, DomainRef } from "@/lib/api/types";
import { cn } from "@/lib/utils";

/** Radix Select items cannot have an empty value; this stands for "none". */
export const NONE = "__none__";

/** Knowledge-domain chips; the primary domain (if any) comes first and is marked. */
export function DomainChips({ domains, max = 3, className }: { domains: DomainRef[]; max?: number; className?: string }) {
  if (!domains.length) return null;
  const sorted = [...domains].sort((a, b) => Number(b.role === "primary") - Number(a.role === "primary"));
  const shown = sorted.slice(0, max);
  const rest = sorted.slice(max);
  return (
    <span className={cn("inline-flex flex-wrap items-center gap-1", className)}>
      {shown.map((d) => (
        <Badge key={d.domain_id} size="sm" variant={d.role === "primary" ? "brand" : "outline"} title={d.role === "primary" ? `${d.name} (primary)` : d.name}>
          {d.role === "primary" && <Star className="fill-current" aria-label="Primary" />}
          <span className="max-w-40 truncate">{d.name}</span>
        </Badge>
      ))}
      {rest.length > 0 && (
        <Tooltip content={rest.map((d) => d.name).join(", ")}>
          <Badge size="sm" variant="muted">+{rest.length}</Badge>
        </Tooltip>
      )}
    </span>
  );
}

/** Domain options for a Select, indented by depth; disabled domains are labelled. */
export function domainOptions(domains: DomainOut[], { exclude = new Set<string>() }: { exclude?: Set<string> } = {}) {
  return domains
    .filter((d) => !exclude.has(d.id))
    .map((d) => ({
      value: d.id,
      label: (
        <span style={{ paddingLeft: `${(d.depth - 1) * 14}px` }} className={cn(!d.effective_enabled && "text-ink-faint")}>
          {d.name}{!d.effective_enabled && " (disabled)"}
        </span>
      ),
    }));
}

/** IDs of a domain and everything below it. */
export function descendantIds(domains: DomainOut[], id: string): Set<string> {
  const out = new Set<string>([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const d of domains) {
      if (d.parent_id && out.has(d.parent_id) && !out.has(d.id)) {
        out.add(d.id);
        grew = true;
      }
    }
  }
  return out;
}

export function parseList(value: string): string[] {
  return value.split(",").map((s) => s.trim()).filter(Boolean);
}

export function FormField({ label, htmlFor, hint, error, children, className }: {
  label: React.ReactNode;
  htmlFor?: string;
  hint?: React.ReactNode;
  error?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <Label htmlFor={htmlFor}>{label}</Label>
      {children}
      {error ? <p className="text-[12px] text-bad-ink">{error}</p> : hint ? <p className="text-[12px] text-ink-muted">{hint}</p> : null}
    </div>
  );
}

/** Inline error box used inside dialogs. */
export function DialogError({ error }: { error: unknown }) {
  if (error == null) return null;
  return (
    <div role="alert" className="rounded-lg border border-bad/25 bg-bad-soft px-3 py-2.5 text-[12.5px] text-bad-ink">
      <ApiErrorText error={error} />
    </div>
  );
}

/** Confirmation for deleting a taxonomy entry. The server refuses (409) while the entry is in use. */
export function ConfirmDeleteDialog({ open, onOpenChange, title, description, onConfirm }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: React.ReactNode;
  onConfirm: () => Promise<unknown>;
}) {
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState<unknown>(null);
  React.useEffect(() => {
    if (open) setError(null);
  }, [open]);
  const confirm = async () => {
    setPending(true);
    setError(null);
    try {
      await onConfirm();
      onOpenChange(false);
    } catch (err) {
      setError(err);
    } finally {
      setPending(false);
    }
  };
  return (
    <AlertDialog open={open} onOpenChange={(o) => !pending && onOpenChange(o)}>
      <AlertDialogContent>
        <div className="px-6 pt-6 pb-5">
          <div className="mb-4 flex size-10 items-center justify-center rounded-full bg-bad-soft text-bad-ink">
            <Trash2 className="size-[18px]" />
          </div>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription className="mt-2">{description}</AlertDialogDescription>
          {pending && <IndeterminateBar className="mt-5" label="Deleting" />}
          {error != null && <div className="mt-4"><DialogError error={error} /></div>}
        </div>
        <div className="flex justify-end gap-2 border-t border-border bg-subtle/60 px-6 py-3.5">
          <AlertDialogCancel disabled={pending}>Cancel</AlertDialogCancel>
          <Button variant="destructive" onClick={confirm} disabled={pending}>
            {pending ? <><Loader2 className="animate-spin" /> Deleting…</> : "Delete"}
          </Button>
        </div>
      </AlertDialogContent>
    </AlertDialog>
  );
}
