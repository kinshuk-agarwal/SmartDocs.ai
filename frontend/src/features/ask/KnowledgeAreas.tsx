/** Knowledge areas: what the question named, what the answer drew from, and what the user may ask about. */
import { FolderTree } from "lucide-react";

import { Tooltip } from "@/components/ui/overlays";
import { Badge, Card, Skeleton } from "@/components/ui/primitives";
import type { KnowledgeAreas } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import { useDomains } from "@/lib/hooks";
import { cn } from "@/lib/utils";

export function KnowledgeAreaChips({ areas, className }: { areas: KnowledgeAreas; className?: string }) {
  if (!areas.scope && areas.detected.length === 0 && areas.sources.length === 0) return null;
  return (
    <div className={cn("space-y-1.5 text-[12.5px]", className)} aria-label="Knowledge areas">
      {areas.scope && (
        <p className="flex flex-wrap items-center gap-1.5 text-ink-muted">
          Searched only <Badge size="sm" variant="brand">{areas.scope.path.join(" › ")}</Badge>
        </p>
      )}
      {areas.detected.length > 0 && (
        <p className="flex flex-wrap items-center gap-1.5 text-ink-muted">
          Question mentions
          {areas.detected.map((d) => (
            <Tooltip key={d.domain_id} content={`Matched “${d.matched}”`}>
              <Badge size="sm" variant="outline">{d.path.join(" › ")}</Badge>
            </Tooltip>
          ))}
        </p>
      )}
      {areas.sources.length > 0 && (
        <p className="flex flex-wrap items-center gap-1.5 text-ink-muted">
          Answer draws on
          {areas.sources.map((d) => (
            <Badge key={d.domain_id} size="sm" variant="muted" title={`${d.excerpts} excerpt${d.excerpts === 1 ? "" : "s"}`}>
              {d.name}
            </Badge>
          ))}
        </p>
      )}
    </div>
  );
}

/** The knowledge domains this user can ask about (filtered by the server to what they may read). */
export function AvailableAreas({ selected, onSelect }: { selected: string | null; onSelect: (id: string | null) => void }) {
  const domains = useDomains();
  const top = (domains.data?.domains ?? []).filter((d) => d.effective_enabled && d.depth === 1);
  return (
    <Card className="px-5 pt-4 pb-3">
      <h2 className="flex items-center gap-2 text-[13px] font-semibold text-ink"><FolderTree className="size-4 text-ink-muted" /> Your knowledge areas</h2>
      <p className="mt-0.5 text-[12px] text-ink-muted">Areas you can ask about. Pick one to search only its documents.</p>
      {!domains.data ? (
        <Skeleton className="mt-3 h-20" />
      ) : top.length === 0 ? (
        <p className="mt-3 text-[12.5px] text-ink-muted">No knowledge areas are shared with you yet. Answers use only documents shared with you directly.</p>
      ) : (
        <ul className="mt-2 space-y-0.5">
          {top.map((d) => (
            <li key={d.id}>
              <button
                type="button"
                aria-pressed={selected === d.id}
                onClick={() => onSelect(selected === d.id ? null : d.id)}
                className={cn("flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-[12.5px] transition-colors",
                  selected === d.id ? "bg-brand-soft text-brand" : "text-ink-secondary hover:bg-subtle")}
              >
                <span className="truncate">{d.name}</span>
                <span className="shrink-0 text-[11.5px] text-ink-muted tabular">{formatNumber(d.document_count)} docs</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
