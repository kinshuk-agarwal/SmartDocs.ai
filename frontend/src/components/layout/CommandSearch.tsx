import { Dialog as D } from "radix-ui";
import { ArrowRight, CornerDownLeft, Loader2, Search } from "lucide-react";
import * as React from "react";
import { useNavigate } from "react-router";

import { useDebouncedValue, useDocuments, useViewer } from "@/lib/hooks";
import { DOCUMENT_STATUS, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { FileTypeIcon, StatusBadge } from "../common";
import { Kbd } from "../ui/primitives";
import { NAV_ITEMS } from "./nav";

type Result = { key: string; label: string; hint?: React.ReactNode; to: string; icon: React.ReactNode };

/** Ctrl/Cmd+K: server-side filename search (GET /documents?q=) plus page navigation. */
export function CommandSearch({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const [query, setQuery] = React.useState("");
  const [active, setActive] = React.useState(0);
  const navigate = useNavigate();
  const q = useDebouncedValue(query.trim(), 200);
  const docs = useDocuments({ q: q || undefined, limit: 8, offset: 0 });
  const { can } = useViewer();

  React.useEffect(() => {
    if (!open) setQuery("");
  }, [open]);

  const results: Result[] = React.useMemo(() => {
    const docResults: Result[] = (docs.data?.documents ?? []).map((d) => ({
      key: `doc-${d.id}`,
      label: d.filename,
      to: `/documents/${d.id}`,
      icon: <FileTypeIcon fileType={d.file_type} size="sm" />,
      hint: <StatusBadge meta={statusMeta(DOCUMENT_STATUS, d.status)} size="sm" />,
    }));
    const needle = query.trim().toLowerCase();
    const allowed = (n: (typeof NAV_ITEMS)[number]) => !n.permission || can(n.permission);
    const pages: Result[] = NAV_ITEMS.filter((n) => allowed(n) && (!needle || n.label.toLowerCase().includes(needle))).map((n) => ({
      key: `nav-${n.to}`,
      label: n.label,
      to: n.to,
      icon: <span className="flex size-7 items-center justify-center rounded-md border border-border bg-subtle text-ink-muted"><n.icon className="size-3.5" /></span>,
      hint: <ArrowRight className="size-3.5 text-ink-faint" />,
    }));
    return [...docResults, ...pages];
  }, [docs.data, query, can]);

  React.useEffect(() => setActive(0), [q]);

  const go = (r: Result | undefined) => {
    if (!r) return;
    onOpenChange(false);
    navigate(r.to);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(a + 1, results.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      go(results[active]);
    }
  };

  const docCount = docs.data?.documents.length ?? 0;

  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-50 bg-[rgb(27_31_28/0.28)] backdrop-blur-[2px] data-[state=open]:animate-fade-in" />
        <D.Content
          aria-describedby={undefined}
          className="fixed top-[12vh] left-1/2 z-50 w-[calc(100vw-2rem)] max-w-xl -translate-x-1/2 overflow-hidden rounded-xl border border-border bg-surface shadow-overlay data-[state=open]:animate-pop-in focus:outline-none"
        >
          <D.Title className="sr-only">Search documents</D.Title>
          <div className="flex items-center gap-3 border-b border-border px-4">
            <Search className="size-4 text-ink-muted" />
            <input
              autoFocus
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Search documents by filename, or jump to a page…"
              aria-label="Search documents"
              role="combobox"
              aria-expanded
              aria-controls="command-results"
              aria-activedescendant={results[active] ? `cmd-${results[active].key}` : undefined}
              className="h-12 flex-1 bg-transparent text-[14px] text-ink outline-none placeholder:text-ink-faint"
            />
            {docs.isFetching && <Loader2 className="size-4 animate-spin text-ink-faint" />}
          </div>
          <ul id="command-results" role="listbox" className="max-h-[50vh] overflow-y-auto p-1.5 scrollbar-thin">
            {docCount > 0 && <li className="px-2.5 pt-2 pb-1 text-[11px] font-medium tracking-wide text-ink-faint uppercase" role="presentation">Documents</li>}
            {docs.isError && <li className="px-2.5 py-2 text-[12.5px] text-bad-ink" role="presentation">Document search is unavailable.</li>}
            {q && docs.isSuccess && docCount === 0 && (
              <li className="px-2.5 py-2 text-[12.5px] text-ink-muted" role="presentation">No documents match “{q}”.</li>
            )}
            {results.map((r, i) => (
              <React.Fragment key={r.key}>
                {i === docCount && <li className="px-2.5 pt-3 pb-1 text-[11px] font-medium tracking-wide text-ink-faint uppercase" role="presentation">Go to</li>}
                <li
                  id={`cmd-${r.key}`}
                  role="option"
                  aria-selected={i === active}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => go(r)}
                  className={cn("flex cursor-pointer items-center gap-3 rounded-lg px-2.5 py-2 text-[13px]", i === active ? "bg-subtle" : "")}
                >
                  {r.icon}
                  <span className="min-w-0 flex-1 truncate text-ink">{r.label}</span>
                  {r.hint}
                </li>
              </React.Fragment>
            ))}
          </ul>
          <div className="flex items-center gap-4 border-t border-border bg-subtle/60 px-4 py-2 text-[11.5px] text-ink-muted">
            <span className="flex items-center gap-1.5"><Kbd>↑</Kbd><Kbd>↓</Kbd> navigate</span>
            <span className="flex items-center gap-1.5"><Kbd><CornerDownLeft className="size-3" /></Kbd> open</span>
            <span className="flex items-center gap-1.5"><Kbd>Esc</Kbd> close</span>
          </div>
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
