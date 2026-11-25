/** Parent-child inspection: sections (parent chunks) of a version, each expandable into its passages. */
import { ChevronDown, ChevronRight, Layers } from "lucide-react";
import * as React from "react";

import { EmptyState, ErrorState, Pagination } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Badge, Skeleton } from "@/components/ui/primitives";
import type { ParentChunkOut } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import { useChunks, useParents } from "@/lib/hooks";
import { cn } from "@/lib/utils";

const SECTION_PAGE = 10;

export function pageRange(start: number | null | undefined, end: number | null | undefined, unit = "Page") {
  if (start == null) return null;
  return end != null && end !== start ? `${unit}s ${start}–${end}` : `${unit} ${start}`;
}

export function SectionsView({ documentId, versionId }: { documentId: string; versionId?: string }) {
  const [offset, setOffset] = React.useState(0);
  const parents = useParents(documentId, { version_id: versionId, limit: SECTION_PAGE, offset });
  React.useEffect(() => setOffset(0), [versionId]);

  if (parents.isError) return <ErrorState compact error={parents.error} onRetry={() => parents.refetch()} />;
  if (!parents.data) return <div className="space-y-3 px-5 pb-5">{[0, 1].map((i) => <Skeleton key={i} className="h-28" />)}</div>;
  if (parents.data.total === 0) {
    return <EmptyState compact icon={<Layers />} title="No sections for this version" description="This version was chunked without parent sections (flat chunking). Reindex it to build sections." />;
  }
  return (
    <>
      <ol aria-label="Sections" className={cn("divide-y divide-border border-t border-border", parents.isPlaceholderData && "opacity-60")}>
        {parents.data.parents.map((p) => <SectionItem key={p.id} documentId={documentId} versionId={versionId} parent={p} />)}
      </ol>
      <div className="border-t border-border px-5 py-3">
        <Pagination total={parents.data.total} limit={SECTION_PAGE} offset={offset} onChange={setOffset} itemLabel="sections" />
      </div>
    </>
  );
}

function SectionItem({ documentId, versionId, parent }: { documentId: string; versionId?: string; parent: ParentChunkOut }) {
  const [open, setOpen] = React.useState(false);
  const [full, setFull] = React.useState(false);
  const location = pageRange(parent.page_start, parent.page_end) ?? pageRange(parent.row_start, parent.row_end, "Row");
  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-[13px] font-semibold text-ink tabular">Section #{parent.parent_index}</span>
        {parent.section_title && <span className="text-[13px] text-ink-secondary">{parent.section_title}</span>}
        <span className="flex flex-wrap items-center gap-2 text-[12px] text-ink-muted sm:ml-auto">
          {location && <span>{location}</span>}
          <span className="tabular">~{formatNumber(parent.token_count)} tokens</span>
          <Badge size="sm" variant="muted">{parent.child_count} {parent.child_count === 1 ? "passage" : "passages"}</Badge>
        </span>
      </div>
      <p className={cn("mt-2 font-serif text-[14px] leading-[1.6] whitespace-pre-wrap break-words text-ink", !full && "line-clamp-4")}>{parent.text}</p>
      <div className="mt-2 flex gap-1">
        <Button variant="ghost" size="sm" onClick={() => setFull((f) => !f)}>{full ? "Show less" : "Show full section"}</Button>
        <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          {open ? <ChevronDown /> : <ChevronRight />} {open ? "Hide passages" : "Show passages"}
        </Button>
      </div>
      {open && <SectionPassages documentId={documentId} versionId={versionId} parentId={parent.id} />}
    </li>
  );
}

function SectionPassages({ documentId, versionId, parentId }: { documentId: string; versionId?: string; parentId: string }) {
  const chunks = useChunks(documentId, { version_id: versionId, parent_id: parentId, limit: 200 });
  if (chunks.isError) return <ErrorState compact error={chunks.error} onRetry={() => chunks.refetch()} />;
  if (!chunks.data) return <Skeleton className="mt-3 h-20" />;
  return (
    <ol aria-label="Passages in this section" className="mt-3 space-y-2 border-l-2 border-brand-soft pl-4">
      {chunks.data.chunks.map((c) => (
        <li key={c.id} className="rounded-md border border-border bg-subtle/50 px-3 py-2.5">
          <div className="mb-1 flex flex-wrap gap-x-3 text-[11.5px] text-ink-muted">
            <span className="font-medium text-ink-secondary tabular">Passage {(c.position_in_parent ?? 0) + 1}</span>
            <span className="tabular">Chunk #{c.chunk_index}</span>
            {pageRange(c.page, c.page_end) && <span>{pageRange(c.page, c.page_end)}</span>}
            {c.row != null && <span>Row {c.row}</span>}
            {c.token_count != null && <span className="tabular">~{formatNumber(c.token_count)} tokens</span>}
            {c.start_index != null && c.end_index != null && <span className="tabular">chars {formatNumber(c.start_index)}–{formatNumber(c.end_index)}</span>}
          </div>
          <p className="font-serif text-[13.5px] leading-[1.6] whitespace-pre-wrap break-words text-ink">{c.text}</p>
        </li>
      ))}
    </ol>
  );
}
