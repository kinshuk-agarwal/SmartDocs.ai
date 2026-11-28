import { FileText, FileUp, Loader2, MoreHorizontal, RefreshCw, Search, Trash2, X } from "lucide-react";
import * as React from "react";
import { Link, useNavigate, useSearchParams } from "react-router";

import {
  EmptyState, ErrorState, FileTypeIcon, PageHeader, Pagination, StatusBadge, Timestamp, fileTypeLabel,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, Select,
} from "@/components/ui/overlays";
import { Badge, Card, Input, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { ClassificationStatus, DocumentStatus, DocumentSummary } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import { useDebouncedValue, useDocuments, useDocumentTypes, useDomains, useViewer } from "@/lib/hooks";
import { CLASSIFICATION_STATUS, DOCUMENT_STATUS, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { DomainChips, domainOptions } from "../taxonomy/shared";
import { canDelete, canReindex, DeleteDocumentDialog, type DocumentRef, useReindexFlow } from "./actions";
import { UploadDialog } from "./UploadDialog";

const PAGE_SIZES = [10, 25, 50, 100];
const STATUS_OPTIONS = [
  { value: "active", label: "All active" },
  { value: "indexed", label: "Indexed" },
  { value: "processing", label: "Processing" },
  { value: "failed", label: "Failed" },
  { value: "deleting", label: "Deleting" },
  { value: "deleted", label: "Deleted" },
  { value: "all", label: "Everything" },
];
const CLASSIFICATION_OPTIONS = [
  { value: "any", label: "Any" },
  { value: "classified", label: "Classified" },
  { value: "unclassified", label: "Unclassified" },
  { value: "needs_classification", label: "Needs classification" },
];
const ALL = "all";

export function DocumentsPage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const status = params.get("status") ?? "active";
  const domain = params.get("domain") ?? ALL;
  const docType = params.get("type") ?? ALL;
  const classification = params.get("classification") ?? "any";
  const domains = useDomains();
  const types = useDocumentTypes();
  const limit = PAGE_SIZES.includes(Number(params.get("size"))) ? Number(params.get("size")) : 25;
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const [search, setSearch] = React.useState(params.get("q") ?? "");
  const q = useDebouncedValue(search.trim(), 300);

  const update = React.useCallback((patch: Record<string, string | null>) => {
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === "") next.delete(k);
        else next.set(k, v);
      }
      return next;
    }, { replace: true });
  }, [setParams]);

  // Keep the URL in sync with the debounced search and reset to the first page.
  React.useEffect(() => {
    if ((params.get("q") ?? "") !== q) update({ q: q || null, offset: null });
  }, [q, params, update]);

  const query = useDocuments({
    limit,
    offset,
    q: q || undefined,
    status: status === "active" || status === "all" ? undefined : (status as DocumentStatus),
    include_deleted: status === "all" ? true : undefined,
    domain_id: domain === ALL ? undefined : domain,
    document_type_id: docType === ALL ? undefined : docType,
    classification: classification === "any" ? undefined : (classification as ClassificationStatus),
  });
  const [uploadOpen, setUploadOpen] = React.useState(params.get("upload") === "1");
  const [toDelete, setToDelete] = React.useState<DocumentRef | null>(null);
  const { reindex, pendingId } = useReindexFlow();
  const { canManageDocuments, canChangeDocument, session } = useViewer();

  React.useEffect(() => {
    if (params.get("upload") === "1") update({ upload: null });
  }, [params, update]);

  // If a delete empties the last page, step back a page.
  React.useEffect(() => {
    const d = query.data;
    if (d && d.documents.length === 0 && d.total > 0 && offset > 0) update({ offset: String(Math.max(0, offset - limit)) });
  }, [query.data, offset, limit, update]);

  const filtered = q !== "" || status !== "active" || domain !== ALL || docType !== ALL || classification !== "any";
  const data = query.data;

  return (
    <>
      <PageHeader
        title="Documents"
        description="Every file in this workspace, its versions and how much of it is searchable."
        actions={canManageDocuments ? <Button onClick={() => setUploadOpen(true)}><FileUp /> Upload documents</Button> : undefined}
      />

      <Card className="overflow-hidden">
        <div className="flex flex-col gap-3 border-b border-border px-5 py-3.5 sm:flex-row sm:flex-wrap sm:items-center">
          <div className="relative w-full sm:max-w-xs">
            <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-ink-faint" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search by filename or external ID"
              aria-label="Search by filename"
              className="pr-8 pl-9"
              maxLength={200}
            />
            {search && (
              <button type="button" aria-label="Clear search" onClick={() => setSearch("")} className="absolute top-1/2 right-2 -translate-y-1/2 rounded p-1 text-ink-faint hover:text-ink">
                <X className="size-3.5" />
              </button>
            )}
          </div>
          <Select
            ariaLabel="Filter by status"
            prefix="Status"
            value={status}
            onValueChange={(v) => update({ status: v === "active" ? null : v, offset: null })}
            options={STATUS_OPTIONS}
            className="sm:w-48"
          />
          <Select
            ariaLabel="Filter by knowledge domain"
            prefix="Domain"
            value={domain}
            onValueChange={(v) => update({ domain: v === ALL ? null : v, offset: null })}
            options={[{ value: ALL, label: "All" }, ...domainOptions(domains.data?.domains ?? [])]}
            className="sm:w-56"
          />
          <Select
            ariaLabel="Filter by document type"
            prefix="Type"
            value={docType}
            onValueChange={(v) => update({ type: v === ALL ? null : v, offset: null })}
            options={[{ value: ALL, label: "All" }, ...(types.data?.document_types ?? []).map((t) => ({ value: t.id, label: t.name }))]}
            className="sm:w-48"
          />
          <Select
            ariaLabel="Filter by classification"
            prefix="Classification"
            value={classification}
            onValueChange={(v) => update({ classification: v === "any" ? null : v, offset: null })}
            options={CLASSIFICATION_OPTIONS}
            className="sm:w-64"
          />
          <div className="flex items-center gap-2 text-[12.5px] text-ink-muted sm:ml-auto">
            {query.isFetching && !query.isLoading && <Loader2 className="size-3.5 animate-spin" aria-label="Refreshing" />}
            {data && <span className="tabular">{formatNumber(data.total)} {data.total === 1 ? "document" : "documents"}</span>}
          </div>
        </div>

        {query.isError && !data ? (
          <ErrorState error={query.error} onRetry={() => query.refetch()} />
        ) : query.isLoading ? (
          <TableSkeleton />
        ) : data && data.documents.length === 0 ? (
          filtered ? (
            <EmptyState
              icon={<Search />}
              title="No matching documents"
              description="Try a different search or filter."
              action={<Button variant="outline" size="sm" onClick={() => { setSearch(""); update({ status: null, q: null, domain: null, type: null, classification: null, offset: null }); }}>Clear filters</Button>}
            />
          ) : (
            <EmptyState
              icon={<FileText />}
              title="No documents yet"
              description="Upload PDFs, text, Markdown or CSV files. They are parsed, chunked, embedded and verified before they become searchable."
              action={canManageDocuments ? <Button onClick={() => setUploadOpen(true)}><FileUp /> Upload documents</Button> : undefined}
            />
          )
        ) : data ? (
          <Table aria-label="Documents" className={cn(query.isPlaceholderData && "opacity-60 transition-opacity")}>
            <TableHeader>
              <TableRow>
                <TableHead>Document</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="hidden xl:table-cell">Classification</TableHead>
                <TableHead className="hidden text-right sm:table-cell">Searchable chunks</TableHead>
                <TableHead className="hidden text-right md:table-cell">Versions</TableHead>
                <TableHead className="hidden lg:table-cell">Updated</TableHead>
                <TableHead className="w-12"><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.documents.map((doc) => (
                <DocumentRow
                  key={doc.id}
                  doc={doc}
                  reindexing={pendingId === doc.id}
                  onOpen={() => navigate(`/documents/${doc.id}`)}
                  onReindex={() => reindex(doc)}
                  onDelete={() => setToDelete(doc)}
                  canManage={canChangeDocument(doc)}
                  showUploader={doc.uploaded_by != null && doc.uploaded_by !== session?.user.email}
                />
              ))}
            </TableBody>
          </Table>
        ) : null}

        {data && data.total > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-5 py-3">
            <Pagination total={data.total} limit={limit} offset={offset} itemLabel="documents" onChange={(o) => update({ offset: o ? String(o) : null })} className="flex-1" />
            <Select
              ariaLabel="Rows per page"
              prefix="Rows"
              value={String(limit)}
              onValueChange={(v) => update({ size: v === "25" ? null : v, offset: null })}
              options={PAGE_SIZES.map((n) => ({ value: String(n), label: String(n) }))}
              className="h-8 w-28"
            />
          </div>
        )}
      </Card>

      <UploadDialog open={uploadOpen} onOpenChange={setUploadOpen} />
      <DeleteDocumentDialog doc={toDelete} open={toDelete !== null} onOpenChange={(o) => !o && setToDelete(null)} />
    </>
  );
}

function DocumentRow({ doc, reindexing, onOpen, onReindex, onDelete, canManage, showUploader = false }: {
  canManage: boolean;
  showUploader?: boolean;
  doc: DocumentSummary;
  reindexing: boolean;
  onOpen: () => void;
  onReindex: () => void;
  onDelete: () => void;
}) {
  const deleted = doc.status === "deleted";
  const pct = doc.chunk_count > 0 ? Math.round((doc.indexed_chunk_count / doc.chunk_count) * 100) : 0;
  return (
    <TableRow data-interactive="true" className={cn("group cursor-pointer", deleted && "text-ink-muted")} onClick={onOpen}>
      <TableCell className="max-w-0 min-w-[16rem]">
        <div className="flex items-center gap-3">
          <FileTypeIcon fileType={doc.file_type} />
          <div className="min-w-0">
            <Link
              to={`/documents/${doc.id}`}
              onClick={(e) => e.stopPropagation()}
              className={cn("block truncate text-[13.5px] font-medium hover:text-brand hover:underline", deleted ? "text-ink-muted line-through decoration-ink-faint" : "text-ink")}
            >
              {doc.filename}
            </Link>
            {doc.temporary && !deleted && <Badge variant="muted" size="sm" className="mt-0.5" title="Deleted with its extracted text, chunks and vectors when the uploader's session ends">Temporary</Badge>}
            <p className="text-[12px] text-ink-muted">
              {fileTypeLabel(doc.file_type)} · v{doc.latest_version_number}
              {doc.document_type && <> · {doc.document_type.name}</>}
              {doc.external_id && <> · <span className="font-mono">{doc.external_id}</span></>}
              {showUploader && <> · Uploaded by {doc.uploaded_by}</>}
            </p>
            <DomainChips domains={doc.domains ?? []} className="mt-1" />
          </div>
        </div>
      </TableCell>
      <TableCell>
        {reindexing ? (
          <span className="inline-flex items-center gap-1.5 text-[12px] text-info-ink"><Loader2 className="size-3.5 animate-spin" /> Reindexing…</span>
        ) : (
          <StatusBadge meta={statusMeta(DOCUMENT_STATUS, doc.status)} />
        )}
      </TableCell>
      <TableCell className="hidden xl:table-cell">
        <StatusBadge meta={statusMeta(CLASSIFICATION_STATUS, doc.classification_status ?? "unclassified")} size="sm" />
      </TableCell>
      <TableCell className="hidden text-right sm:table-cell">
        {deleted ? (
          <span className="text-ink-faint">—</span>
        ) : (
          <div className="inline-flex flex-col items-end gap-1">
            <span className="tabular text-[13px] text-ink">
              {formatNumber(doc.indexed_chunk_count)} <span className="text-ink-faint">/ {formatNumber(doc.chunk_count)}</span>
            </span>
            <span className="h-1 w-16 overflow-hidden rounded-full bg-muted" aria-hidden>
              <span className={cn("block h-full rounded-full", pct === 100 ? "bg-good" : "bg-warn")} style={{ width: `${pct}%` }} />
            </span>
          </div>
        )}
      </TableCell>
      <TableCell className="hidden text-right tabular md:table-cell">{doc.latest_version_number}</TableCell>
      <TableCell className="hidden text-ink-muted lg:table-cell"><Timestamp value={doc.updated_at} /></TableCell>
      <TableCell onClick={(e) => e.stopPropagation()}>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${doc.filename}`} className="opacity-70 group-hover:opacity-100">
              <MoreHorizontal />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={onOpen}><FileText /> Open details</DropdownMenuItem>
            {canManage && (
              <>
                <DropdownMenuItem onSelect={onReindex} disabled={!canReindex(doc) || reindexing}><RefreshCw /> Reindex</DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem tone="danger" onSelect={onDelete} disabled={!canDelete(doc)}><Trash2 /> Delete…</DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </TableCell>
    </TableRow>
  );
}

function TableSkeleton() {
  return (
    <div className="divide-y divide-border" aria-label="Loading documents">
      {Array.from({ length: 6 }).map((_, i) => (
        <div key={i} className="flex items-center gap-4 px-5 py-3.5">
          <Skeleton className="size-9 rounded-md" />
          <div className="flex-1 space-y-2">
            <Skeleton className="h-3.5 w-56 max-w-full" />
            <Skeleton className="h-3 w-24" />
          </div>
          <Skeleton className="hidden h-5 w-20 rounded-full sm:block" />
          <Skeleton className="hidden h-4 w-16 md:block" />
        </div>
      ))}
    </div>
  );
}
