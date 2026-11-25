import { AlertTriangle, Loader2, ScanSearch, ShieldCheck } from "lucide-react";
import * as React from "react";

import { Banner, ErrorState, KeyValueList, PageHeader, SectionCard, StatTile, StatusBadge } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Badge, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatNumber } from "@/lib/format";
import { useIndexStats, useSystemInfo } from "@/lib/hooks";
import { DOCUMENT_STATUS, humanize, statusMeta } from "@/lib/status";

export function IndexStoragePage() {
  const stats = useIndexStats();
  const system = useSystemInfo();
  const [verifyRequested, setVerifyRequested] = React.useState(false);
  const verify = useIndexStats(true, verifyRequested);
  const s = stats.data;
  const v = verify.data;

  return (
    <>
      <PageHeader
        title="Index & Storage"
        description="SQL is the system of record; Chroma is the retrieval index. This page compares the two for the active workspace."
        actions={
          <Button
            variant="outline"
            onClick={() => (verifyRequested ? verify.refetch() : setVerifyRequested(true))}
            disabled={verify.isFetching}
          >
            {verify.isFetching ? <><Loader2 className="animate-spin" /> Verifying…</> : <><ScanSearch /> Run full verification</>}
          </Button>
        }
      />

      {stats.isError ? <ErrorState error={stats.error} onRetry={() => stats.refetch()} /> : (
        <>
          {s && (
            <Banner tone={s.consistent ? "good" : "warn"} className="mb-6" icon={s.consistent ? <ShieldCheck /> : <AlertTriangle />}
              title={s.consistent ? "Consistent: every indexed SQL record has a vector, and the counts match" : "Inconsistent: SQL indexed records and Chroma vectors differ"}>
              {s.consistent
                ? "Counts are compared on every load. Run full verification to compare every chunk ID."
                : "Run full verification to list missing and orphaned vector IDs. Reindexing the affected documents repairs them."}
            </Banner>
          )}

          <div className="mb-6 grid grid-cols-2 gap-4 lg:grid-cols-4">
            <StatTile label="Served vectors" loading={!s} value={formatNumber(s?.served_vectors)} hint="Current versions of live documents" />
            <StatTile label="Indexed SQL records" loading={!s} value={formatNumber(s?.sql_indexed_vectors)} />
            <StatTile label="Chroma vectors" loading={!s} value={formatNumber(s?.chroma_vectors)} hint="In this workspace" />
            <StatTile label="Stored chunks" loading={!s} value={formatNumber(s?.sql_chunks)} />
          </div>

          {verifyRequested && (
            <SectionCard title="Full verification" description="Every indexed chunk ID in SQL compared with every vector ID in Chroma." className="mb-6">
              {verify.isError ? <ErrorState compact error={verify.error} onRetry={() => verify.refetch()} /> : !v ? <Skeleton className="h-20" /> : (
                <div className="grid gap-4 md:grid-cols-2">
                  <IdList title="Missing in Chroma" hint="SQL says indexed, but no vector exists" count={v.missing_in_chroma_count ?? 0} ids={v.missing_in_chroma ?? []} />
                  <IdList title="Orphaned in Chroma" hint="Vector exists with no indexed SQL record" count={v.orphaned_in_chroma_count ?? 0} ids={v.orphaned_in_chroma ?? []} />
                </div>
              )}
            </SectionCard>
          )}

          <div className="grid gap-6 lg:grid-cols-2">
            <SectionCard title="Collection">
              {!s ? <Skeleton className="h-40" /> : (
                <KeyValueList items={[
                  { label: "Collection", value: s.collection, mono: true },
                  { label: "Index version", value: <Badge variant="muted" size="sm">{s.index_version}</Badge> },
                  { label: "Embedding model", value: s.embedding_model, mono: true },
                  { label: "Embedding provider", value: system.data?.embedding_provider },
                  { label: "Chunking", value: system.data?.chunking_strategy, mono: true },
                ]} />
              )}
            </SectionCard>
            <SectionCard title="Vectors by embedding model" flush>
              {!s ? <div className="px-5 pb-5"><Skeleton className="h-24" /></div> : (
                <Table>
                  <TableHeader><TableRow><TableHead>Model</TableHead><TableHead className="text-right">Dimensions</TableHead><TableHead className="text-right">Vectors</TableHead></TableRow></TableHeader>
                  <TableBody>
                    {s.embedding_models.length === 0 ? (
                      <TableRow><TableCell colSpan={3} className="text-ink-muted">No indexed vectors yet.</TableCell></TableRow>
                    ) : s.embedding_models.map((m, i) => (
                      <TableRow key={i}>
                        <TableCell className="font-mono text-[12px]">{String(m.model)}</TableCell>
                        <TableCell className="text-right tabular">{formatNumber(m.dimensions as number)}</TableCell>
                        <TableCell className="text-right tabular">{formatNumber(m.vectors as number)}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </SectionCard>
            <SectionCard title="Index records by status" description="One record per chunk per collection.">
              {!s ? <Skeleton className="h-24" /> : (
                <KeyValueList items={Object.keys(s.sql_index_records_by_status).length === 0 ? [{ label: "Records", value: "0" }] :
                  Object.entries(s.sql_index_records_by_status).map(([k, n]) => ({ label: humanize(k), value: formatNumber(n) }))} />
              )}
            </SectionCard>
            <SectionCard title="Documents by status">
              {!s ? <Skeleton className="h-24" /> : (
                <KeyValueList items={Object.keys(s.documents_by_status).length === 0 ? [{ label: "Documents", value: "0" }] :
                  Object.entries(s.documents_by_status).map(([k, n]) => ({ label: <StatusBadge meta={statusMeta(DOCUMENT_STATUS, k)} size="sm" />, value: formatNumber(n) }))} />
              )}
            </SectionCard>
          </div>
        </>
      )}
    </>
  );
}

function IdList({ title, hint, count, ids }: { title: string; hint: string; count: number; ids: string[] }) {
  return (
    <div className="rounded-lg border border-border p-4">
      <div className="flex items-baseline justify-between">
        <p className="text-[13px] font-medium text-ink">{title}</p>
        <span className={count ? "font-semibold text-bad-ink tabular" : "font-semibold text-good-ink tabular"}>{formatNumber(count)}</span>
      </div>
      <p className="text-[12px] text-ink-muted">{hint}</p>
      {ids.length > 0 && (
        <ul className="mt-3 max-h-40 space-y-0.5 overflow-y-auto font-mono text-[11.5px] text-ink-secondary scrollbar-thin">
          {ids.map((id) => <li key={id} className="truncate">{id}</li>)}
          {count > ids.length && <li className="text-ink-muted">…and {formatNumber(count - ids.length)} more</li>}
        </ul>
      )}
    </div>
  );
}
