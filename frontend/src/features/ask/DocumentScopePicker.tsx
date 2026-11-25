import { ChevronDown, Files, X } from "lucide-react";

import { FileTypeIcon } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/overlays";
import type { DocumentSummary } from "@/lib/api/types";
import { cn } from "@/lib/utils";

/** The server accepts at most this many documents per question (MAX_ASK_DOCUMENTS). */
export const MAX_SCOPE_DOCUMENTS = 20;

/**
 * Choose which documents a question searches. No selection means every indexed document.
 * Filenames are user-provided and rendered as text only.
 */
export function DocumentScopePicker({
  documents, selected, onChange, loading, disabled,
}: {
  documents: DocumentSummary[];
  selected: string[];
  onChange: (ids: string[]) => void;
  loading?: boolean;
  disabled?: boolean;
}) {
  const names = new Map(documents.map((d) => [d.id, d.filename]));
  const label = selected.length === 0
    ? "All documents"
    : selected.length === 1
      ? names.get(selected[0]) ?? "1 document"
      : `${selected.length} documents`;
  const full = selected.length >= MAX_SCOPE_DOCUMENTS;

  const toggle = (id: string, checked: boolean) =>
    onChange(checked ? [...selected, id] : selected.filter((s) => s !== id));

  return (
    <div className="flex min-w-0 items-center">
      <DropdownMenu>
        <DropdownMenuTrigger asChild disabled={disabled}>
          <button
            type="button"
            aria-label={`Documents to search: ${label}`}
            className={cn(
              "inline-flex h-8 max-w-[16rem] min-w-0 items-center gap-1.5 rounded-md border border-border bg-surface px-2.5 text-[13px] text-ink",
              "outline-none hover:border-border-strong focus-visible:border-brand-ring focus-visible:ring-[3px] focus-visible:ring-brand-ring/25 disabled:opacity-50",
              selected.length > 0 && "border-brand/30 bg-brand-softer",
            )}
          >
            <Files className="size-3.5 shrink-0 text-ink-muted" />
            <span className="text-ink-muted">Search</span>
            <span className="min-w-0 truncate font-medium">{label}</span>
            <ChevronDown className="size-3.5 shrink-0 text-ink-muted" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-[min(22rem,calc(100vw-2rem))]">
          <DropdownMenuItem onSelect={() => onChange([])} className={cn(selected.length === 0 && "font-medium")}>
            <Files /> All documents
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuLabel>Only these documents</DropdownMenuLabel>
          <div className="max-h-72 overflow-y-auto scrollbar-thin">
            {loading && <p className="px-2 py-2 text-[12.5px] text-ink-muted">Loading documents…</p>}
            {!loading && documents.length === 0 && <p className="px-2 py-2 text-[12.5px] text-ink-muted">No indexed documents yet.</p>}
            {documents.map((d) => {
              const checked = selected.includes(d.id);
              return (
                <DropdownMenuCheckboxItem
                  key={d.id}
                  checked={checked}
                  disabled={!checked && full}
                  // Keep the menu open so several documents can be picked in one go.
                  onSelect={(e) => e.preventDefault()}
                  onCheckedChange={(v) => toggle(d.id, v === true)}
                >
                  <FileTypeIcon fileType={d.file_type} size="sm" />
                  <span className="min-w-0 flex-1 truncate" title={d.filename}>{d.filename}</span>
                </DropdownMenuCheckboxItem>
              );
            })}
          </div>
          {full && <p className="px-2 pt-1.5 pb-1 text-[11.5px] text-ink-muted">Up to {MAX_SCOPE_DOCUMENTS} documents per question.</p>}
        </DropdownMenuContent>
      </DropdownMenu>
      {selected.length > 0 && (
        <Button type="button" variant="ghost" size="icon-sm" onClick={() => onChange([])} aria-label="Search all documents" disabled={disabled}>
          <X />
        </Button>
      )}
    </div>
  );
}
