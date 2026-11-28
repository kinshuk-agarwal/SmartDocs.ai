import { Archive, ArrowUpRight, FileSearch, History, Info, Layers, Loader2, MessageSquareText, RefreshCw, ShieldCheck, Tags, Trash2 } from "lucide-react";
import * as React from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { toast } from "sonner";

import {
  ApiErrorText, Banner, CopyableId, EmptyState, ErrorState, FileTypeIcon, KeyValueList, PageHeader, Pagination,
  SectionCard, StatusBadge, Timestamp, fileTypeLabel,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlays";
import { Badge, Card, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError } from "@/lib/api/client";
import type { DocumentDetail, VersionOut } from "@/lib/api/types";
import { formatBytes, formatDateTime, formatNumber, shortId } from "@/lib/format";
import { useChunks, useDocument, useSyncClassification, useViewer } from "@/lib/hooks";
import { CLASSIFICATION_STATUS, DOCUMENT_STATUS, VERSION_STATUS, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { DomainChips } from "../taxonomy/shared";
import { canDelete, canReindex, DeleteDocumentDialog, useReindexFlow } from "./actions";
import { AccessPanel } from "./AccessPanel";
import { ClassificationPanel } from "./ClassificationPanel";
import { pageRange, SectionsView } from "./SectionsView";

const TABS = ["overview", "classification", "content", "versions", "access"] as const;
type Tab = (typeof TABS)[number];

export function DocumentDetailPage() {
  const { documentId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const tab: Tab = (TABS as readonly string[]).includes(params.get("tab") ?? "") ? (params.get("tab") as Tab) : "overview";
  const setTab = (t: string, extra: Record<string, string | null> = {}) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    if (t === "overview") next.delete("tab"); else next.set("tab", t);
    for (const [k, v] of Object.entries(extra)) if (v === null) next.delete(k); else next.set(k, v);
    return next;
  }, { replace: true });

  const query = useDocument(documentId);
  const navigate = useNavigate();
  const { reindex, pendingId } = useReindexFlow();
  const { canChangeDocument, canManageAccess } = useViewer();
  const [deleteOpen, setDeleteOpen] = React.useState(false);

  if (query.isLoading) return <DetailSkeleton />;
  if (query.isError || !query.data) {
    const notFound = query.error instanceof ApiError && query.error.status === 404;
    return (
      <>
        <PageHeader title={notFound ? "Document not found" : "Document"} crumbs={[{ label: "Documents", to: "/documents" }, { label: shortId(documentId) }]} />
        <Card>
          {notFound ? (
            <EmptyState icon={<FileSearch />} title="This document doesn't exist in this workspace" description="It may have been removed, or the link is wrong." action={<Button variant="outline" asChild><Link to="/documents">Back to documents</Link></Button>} />
          ) : (
            <ErrorState error={query.error} onRetry={() => query.refetch()} />
          )}
        </Card>
      </>
    );
  }

  const doc = query.data;
  const current = doc.current_version;
  const reindexing = pendingId === doc.id;
  const deleted = doc.status === "deleted";

  return (
    <>
      <PageHeader
        crumbs={[{ label: "Documents", to: "/documents" }, { label: doc.filename }]}
        title={<span className="flex items-start gap-3.5"><span className="mt-1.5"><FileTypeIcon fileType={doc.file_type} /></span><span className="min-w-0 break-all">{doc.filename}</span></span>}
        meta={
          <>
            <StatusBadge meta={statusMeta(DOCUMENT_STATUS, doc.status)} />
            <StatusBadge meta={statusMeta(CLASSIFICATION_STATUS, doc.classification_status)} />
            {doc.temporary && <Badge variant="muted" size="sm" title="Deleted with its extracted text, chunks and vectors when the uploader's session ends">Temporary · deleted at sign-out</Badge>}
            {doc.document_type && <span>{doc.document_type.name}</span>}
            {doc.document_type && <span aria-hidden className="text-ink-faint">·</span>}
            <span>{fileTypeLabel(doc.file_type)}</span>
            <span aria-hidden className="text-ink-faint">·</span>
            <span>{doc.latest_version_number} {doc.latest_version_number === 1 ? "version" : "versions"}</span>
            <span aria-hidden className="text-ink-faint">·</span>
            <span>Updated <Timestamp value={doc.updated_at} /></span>
          </>
        }
        actions={
          <>
            {doc.status === "indexed" && (
              <Button asChild>
                <Link to={`/ask?document=${encodeURIComponent(doc.id)}`}><MessageSquareText /> Ask this document</Link>
              </Button>
            )}
            {canChangeDocument(doc) && (
              <>
                <Button variant="outline" onClick={() => reindex(doc)} disabled={!canReindex(doc) || reindexing}>
                  {reindexing ? <><Loader2 className="animate-spin" /> Reindexing…</> : <><RefreshCw /> Reindex</>}
                </Button>
                <Button variant="destructive-outline" onClick={() => setDeleteOpen(true)} disabled={!canDelete(doc) || reindexing}>
                  <Trash2 /> Delete
                </Button>
              </>
            )}
          </>
        }
      />

      <DocumentBanners doc={doc} />

      <Tabs value={tab} onValueChange={(t) => setTab(t)}>
        <TabsList className="mb-6">
          <TabsTrigger value="overview"><Info /> Overview</TabsTrigger>
          <TabsTrigger value="classification"><Tags /> Classification</TabsTrigger>
          <TabsTrigger value="content" disabled={deleted}><Layers /> Content</TabsTrigger>
          <TabsTrigger value="versions"><History /> Versions <Badge variant="muted" size="sm" className="ml-0.5">{doc.versions.length}</Badge></TabsTrigger>
          {canManageAccess && <TabsTrigger value="access"><ShieldCheck /> Access</TabsTrigger>}
        </TabsList>

        <TabsContent value="overview">
          <OverviewTab doc={doc} current={current ?? null} onShowVersions={() => setTab("versions")} onShowClassification={() => setTab("classification")} />
        </TabsContent>
        <TabsContent value="classification">
          {tab === "classification" && <ClassificationPanel doc={doc} />}
        </TabsContent>
        <TabsContent value="content">
          {!deleted && <ContentTab doc={doc} versionId={params.get("version")} onVersionChange={(v) => setTab("content", { version: v === doc.current_version_id ? null : v, page: null })} />}
        </TabsContent>
        {canManageAccess && (
          <TabsContent value="access">
            {tab === "access" && <AccessPanel documentId={doc.id} />}
          </TabsContent>
        )}
        <TabsContent value="versions">
          <VersionsTab doc={doc} onViewContent={(v) => setTab("content", { version: v.id === doc.current_version_id ? null : v.id })} />
        </TabsContent>
      </Tabs>

      <DeleteDocumentDialog doc={doc} open={deleteOpen} onOpenChange={setDeleteOpen} onDeleted={() => navigate("/documents")} />
    </>
  );
}

function DocumentBanners({ doc }: { doc: DocumentDetail }) {
  return (
    <>
      <IngestionBanner doc={doc} />
      {doc.index_metadata_stale && <StaleIndexBanner doc={doc} />}
    </>
  );
}

function StaleIndexBanner({ doc }: { doc: DocumentDetail }) {
  const sync = useSyncClassification(doc.id);
  const { canClassify } = useViewer();
  const run = async () => {
    try {
      const r = await sync.mutateAsync();
      toast.success("Search index updated", { description: `${r.chunks_updated} indexed passages carry the current classification.` });
    } catch (err) {
      toast.error("Couldn't update the search index", { description: <ApiErrorText error={err} /> });
    }
  };
  return (
    <Banner
      tone="warn"
      className="mb-6"
      title="Search index not yet updated with the latest classification"
      action={canClassify ? <Button size="sm" variant="outline" onClick={run} disabled={sync.isPending}>{sync.isPending ? <><Loader2 className="animate-spin" /> Syncing…</> : "Sync now"}</Button> : undefined}
    >
      The classification is saved. Domain filters in search use the previous classification until the index is updated.
    </Banner>
  );
}

function IngestionBanner({ doc }: { doc: DocumentDetail }) {
  const latest = doc.versions.reduce<VersionOut | null>((a, v) => (!a || v.version_number > a.version_number ? v : a), null);
  if (doc.status === "deleted") {
    return <Banner tone="neutral" icon={<Archive />} className="mb-6" title={`Deleted ${doc.deleted_at ? formatDateTime(doc.deleted_at) : ""}`}>Vectors, chunks and stored files were removed. Version history is kept for audit.</Banner>;
  }
  if (doc.status === "deleting") {
    return <Banner tone="warn" className="mb-6" title="Deletion did not finish">A previous delete was interrupted. Run delete again to finish removing this document.</Banner>;
  }
  if (doc.status === "failed") {
    return (
      <Banner tone="bad" className="mb-6" title="Not searchable — the latest ingestion failed">
        <span className="block">{doc.current_version?.error ?? "No version of this document is indexed."}</span>
        <span className="mt-1 block text-ink-muted">Reindex to try again, or inspect the ingestion job in the Pipeline.</span>
      </Banner>
    );
  }
  if (latest && latest.id !== doc.current_version_id && latest.status === "failed") {
    return (
      <Banner tone="warn" className="mb-6" title={`Version ${latest.version_number} failed to index`}>
        <span className="block">Version {doc.current_version?.version_number} is still the one being searched.</span>
        {latest.error && <span className="mt-1 block text-ink-muted">{latest.error}</span>}
      </Banner>
    );
  }
  return null;
}

function OverviewTab({ doc, current, onShowVersions, onShowClassification }: {
  doc: DocumentDetail;
  current: VersionOut | null;
  onShowVersions: () => void;
  onShowClassification: () => void;
}) {
  const pct = doc.chunk_count > 0 ? (doc.indexed_chunk_count / doc.chunk_count) * 100 : 0;
  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <SectionCard
        title={current ? `Current version · v${current.version_number}` : "Current version"}
        description="The version that retrieval serves answers from."
        actions={<Button variant="ghost" size="sm" onClick={onShowVersions}><History /> History</Button>}
      >
        {current ? (
          <KeyValueList
            items={[
              { label: "Status", value: <StatusBadge meta={statusMeta(VERSION_STATUS, current.status)} size="sm" /> },
              { label: "Uploaded as", value: <span className="break-all">{current.original_filename}</span> },
              { label: "Size", value: formatBytes(current.size_bytes) },
              { label: "Pages", value: current.page_count != null ? formatNumber(current.page_count) : current.file_type === "pdf" ? null : <span className="text-ink-faint">Not paginated ({fileTypeLabel(current.file_type)})</span> },
              { label: "Characters extracted", value: formatNumber(current.char_count) },
              { label: "Sections (parent chunks)", value: current.parent_chunk_count != null ? formatNumber(current.parent_chunk_count) : <span className="text-ink-faint">None (flat chunking)</span> },
              { label: "Passages (indexed chunks)", value: formatNumber(current.chunk_count) },
              { label: "Chunking strategy", value: current.chunking_strategy, mono: true },
              { label: "Uploaded", value: formatDateTime(current.created_at) },
              { label: "Indexed", value: current.indexed_at ? formatDateTime(current.indexed_at) : null },
              { label: "Content hash (SHA-256)", value: <CopyableId value={current.content_hash} display={`${current.content_hash.slice(0, 16)}…`} /> },
            ]}
          />
        ) : (
          <p className="py-4 text-[13px] text-ink-muted">This document has no version.</p>
        )}
      </SectionCard>

      <div className="space-y-5">
        <SectionCard
          title="Classification"
          actions={<Button variant="ghost" size="sm" onClick={onShowClassification}><Tags /> {doc.status === "deleted" ? "View" : "Edit"}</Button>}
        >
          <div className="space-y-3">
            <StatusBadge meta={statusMeta(CLASSIFICATION_STATUS, doc.classification_status)} />
            {(doc.domains ?? []).length > 0 ? <DomainChips domains={doc.domains ?? []} max={6} /> : <p className="text-[13px] text-ink-muted">No knowledge domains assigned.</p>}
          </div>
        </SectionCard>
        <SectionCard title="Search coverage" description="Chunks of the current version with a verified vector.">
          <div className="flex items-baseline gap-2">
            <span className="font-display text-[34px] leading-none font-semibold text-ink tabular">{formatNumber(doc.indexed_chunk_count)}</span>
            <span className="text-[13px] text-ink-muted">of {formatNumber(doc.chunk_count)} chunks</span>
          </div>
          <div className="mt-4 h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label={`${Math.round(pct)}% of chunks searchable`}>
            <div className={cn("h-full rounded-full", pct === 100 ? "bg-good" : "bg-warn")} style={{ width: `${pct}%` }} />
          </div>
          <p className="mt-2 text-[12px] text-ink-muted">{doc.chunk_count === 0 ? "Nothing to search yet." : pct === 100 ? "Fully searchable." : `${Math.round(pct)}% searchable.`}</p>
        </SectionCard>
        <SectionCard title="Identifiers">
          <KeyValueList
            items={[
              { label: "Document", value: <CopyableId value={doc.id} /> },
              { label: "External ID", value: doc.external_id ? <CopyableId value={doc.external_id} /> : null },
              { label: "Document type", value: doc.document_type?.name ?? null },
              { label: "Current version", value: doc.current_version_id ? <CopyableId value={doc.current_version_id} /> : null },
              { label: "Workspace", value: doc.tenant_id },
              { label: "Created", value: formatDateTime(doc.created_at) },
            ]}
          />
        </SectionCard>
      </div>
    </div>
  );
}

const CHUNK_PAGE = 20;

function ContentTab({ doc, versionId, onVersionChange }: { doc: DocumentDetail; versionId: string | null; onVersionChange: (id: string) => void }) {
  const [params, setParams] = useSearchParams();
  const offset = Math.max(0, Number(params.get("page")) || 0);
  const selected = versionId ?? doc.current_version_id ?? undefined;
  const versions = [...doc.versions].sort((a, b) => b.version_number - a.version_number);
  const selectedVersion = versions.find((v) => v.id === selected);
  const hasSections = (selectedVersion?.parent_chunk_count ?? 0) > 0;
  const view = hasSections && params.get("view") !== "passages" ? "sections" : "passages";
  const chunks = useChunks(doc.id, { version_id: versionId ?? undefined, limit: CHUNK_PAGE, offset }, !!selected && view === "passages");

  const setOffset = (o: number) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    if (o) next.set("page", String(o)); else next.delete("page");
    return next;
  }, { replace: true });

  return (
    <SectionCard
      title="Indexed content"
      description={view === "sections"
        ? "Sections (parent chunks) and the passages (child chunks) inside them. Passages are what search embeds and cites."
        : "The exact chunk text stored for retrieval, in document order. Rendered as plain text."}
      actions={
        <>
        {hasSections && (
          <Tabs value={view} onValueChange={(v) => setParams((prev) => { const next = new URLSearchParams(prev); if (v === "sections") next.delete("view"); else next.set("view", v); next.delete("page"); return next; }, { replace: true })}>
            <TabsList variant="pill">
              <TabsTrigger value="sections">Sections</TabsTrigger>
              <TabsTrigger value="passages">Passages</TabsTrigger>
            </TabsList>
          </Tabs>
        )}
        {versions.length > 1 && selected ? (
          <Select
            ariaLabel="Version"
            value={selected}
            onValueChange={onVersionChange}
            options={versions.map((v) => ({ value: v.id, label: `v${v.version_number}${v.id === doc.current_version_id ? " (current)" : ` · ${statusMeta(VERSION_STATUS, v.status).label.toLowerCase()}`}` }))}
            className="h-8 w-48"
          />
        ) : null}
        </>
      }
      flush
    >
      {view === "sections" ? (
        <SectionsView documentId={doc.id} versionId={versionId ?? undefined} />
      ) : chunks.isError ? (
        <ErrorState error={chunks.error} onRetry={() => chunks.refetch()} compact />
      ) : chunks.isLoading || !chunks.data ? (
        <div className="space-y-3 px-5 pb-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-24" />)}</div>
      ) : chunks.data.total === 0 ? (
        <EmptyState compact icon={<Layers />} title="No stored chunks for this version" description="Chunks are kept only for versions that reached the chunking stage and haven't been superseded or deleted." />
      ) : (
        <>
          <ol className={cn("divide-y divide-border border-t border-border", chunks.isPlaceholderData && "opacity-60")} aria-label="Chunks">
            {chunks.data.chunks.map((c) => (
              <li key={c.id} className="grid gap-2 px-5 py-4 sm:grid-cols-[7rem_minmax(0,1fr)]">
                <div className="flex flex-row gap-2 text-[12px] text-ink-muted sm:flex-col sm:gap-1">
                  <span className="font-medium text-ink-secondary tabular">Chunk #{c.chunk_index}</span>
                  {c.section_title && <span className="truncate" title={c.section_title}>{c.section_title}</span>}
                  {pageRange(c.page, c.page_end) && <span>{pageRange(c.page, c.page_end)}</span>}
                  {c.row != null && <span>Row {c.row}</span>}
                  <span className="tabular">{formatNumber(c.char_count)} chars</span>
                </div>
                <p className="font-serif text-[14.5px] leading-[1.65] whitespace-pre-wrap break-words text-ink">{c.text}</p>
              </li>
            ))}
          </ol>
          <div className="border-t border-border px-5 py-3">
            <Pagination total={chunks.data.total} limit={CHUNK_PAGE} offset={offset} onChange={setOffset} itemLabel="chunks" />
          </div>
        </>
      )}
    </SectionCard>
  );
}

function VersionsTab({ doc, onViewContent }: { doc: DocumentDetail; onViewContent: (v: VersionOut) => void }) {
  const versions = [...doc.versions].sort((a, b) => b.version_number - a.version_number);
  return (
    <Card className="overflow-hidden">
      <Table aria-label="Version history">
        <TableHeader>
          <TableRow>
            <TableHead>Version</TableHead>
            <TableHead>Status</TableHead>
            <TableHead className="text-right">Size</TableHead>
            <TableHead className="hidden text-right sm:table-cell">Sections</TableHead>
            <TableHead className="text-right">Passages</TableHead>
            <TableHead className="hidden md:table-cell">Uploaded</TableHead>
            <TableHead className="hidden lg:table-cell">Content hash</TableHead>
            <TableHead className="w-28"><span className="sr-only">Actions</span></TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {versions.map((v) => {
            const isCurrent = v.id === doc.current_version_id;
            const hasContent = v.chunk_count != null && v.chunk_count > 0 && !["superseded", "deleted"].includes(v.status);
            return (
              <React.Fragment key={v.id}>
                <TableRow>
                  <TableCell>
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-ink tabular">v{v.version_number}</span>
                      {isCurrent && <Badge variant="brand" size="sm">Current</Badge>}
                    </div>
                    {v.original_filename !== doc.filename && <p className="mt-0.5 max-w-56 truncate text-[12px] text-ink-muted" title={v.original_filename}>as {v.original_filename}</p>}
                  </TableCell>
                  <TableCell><StatusBadge meta={statusMeta(VERSION_STATUS, v.status)} size="sm" /></TableCell>
                  <TableCell className="text-right tabular">{formatBytes(v.size_bytes)}</TableCell>
                  <TableCell className="hidden text-right tabular sm:table-cell">{v.parent_chunk_count != null ? formatNumber(v.parent_chunk_count) : <span className="text-ink-faint" title="Flat chunking">—</span>}</TableCell>
                  <TableCell className="text-right tabular">{formatNumber(v.chunk_count)}</TableCell>
                  <TableCell className="hidden text-ink-muted md:table-cell"><Timestamp value={v.created_at} mode="absolute" /></TableCell>
                  <TableCell className="hidden lg:table-cell"><CopyableId value={v.content_hash} display={v.content_hash.slice(0, 12)} /></TableCell>
                  <TableCell className="text-right">
                    {hasContent && (
                      <Button variant="ghost" size="sm" onClick={() => onViewContent(v)}>
                        Content <ArrowUpRight className="size-3.5" />
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
                {v.error && (
                  <TableRow className="bg-bad-soft/40">
                    <TableCell colSpan={8} className="py-2 text-[12.5px] text-bad-ink">{v.error}</TableCell>
                  </TableRow>
                )}
              </React.Fragment>
            );
          })}
        </TableBody>
      </Table>
    </Card>
  );
}

function DetailSkeleton() {
  return (
    <div aria-label="Loading document">
      <Skeleton className="mb-4 h-3 w-40" />
      <Skeleton className="mb-3 h-9 w-96 max-w-full" />
      <Skeleton className="mb-8 h-4 w-64" />
      <div className="grid gap-5 lg:grid-cols-[1.6fr_1fr]">
        <Skeleton className="h-80" />
        <Skeleton className="h-56" />
      </div>
    </div>
  );
}
