import { formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";

/** Groups of the pipeline counters recorded on every job (and summed in /ingestion/metrics). */
export const COUNTER_GROUPS: { title: string; counters: { key: string; label: string; bad?: boolean }[] }[] = [
  {
    title: "Documents",
    counters: [
      { key: "documents_received", label: "Received" },
      { key: "documents_processed", label: "Processed" },
      { key: "documents_duplicate", label: "Duplicates" },
      { key: "documents_failed", label: "Failed", bad: true },
    ],
  },
  {
    title: "Extraction",
    counters: [
      { key: "pages_processed", label: "PDF pages" },
      { key: "text_chars_extracted", label: "Characters" },
    ],
  },
  {
    title: "Chunks",
    counters: [
      { key: "chunks_generated", label: "Generated" },
      { key: "chunks_accepted", label: "Accepted" },
      { key: "chunks_rejected", label: "Rejected", bad: true },
      { key: "chunks_persisted", label: "Persisted" },
    ],
  },
  {
    title: "Embedding",
    counters: [
      { key: "embedding_attempts", label: "Attempts" },
      { key: "embedding_successes", label: "Successes" },
      { key: "embedding_failures", label: "Failures", bad: true },
    ],
  },
  {
    title: "Vectors",
    counters: [
      { key: "vectors_written", label: "Written" },
      { key: "vectors_verified", label: "Verified" },
    ],
  },
];

export function CounterGrid({ metrics, className }: { metrics: Record<string, unknown>; className?: string }) {
  return (
    <div className={cn("grid gap-x-6 gap-y-5 sm:grid-cols-2 lg:grid-cols-5", className)}>
      {COUNTER_GROUPS.map((group) => (
        <div key={group.title}>
          <p className="mb-2 text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">{group.title}</p>
          <dl className="space-y-1.5">
            {group.counters.map((c) => {
              const value = typeof metrics[c.key] === "number" ? (metrics[c.key] as number) : null;
              return (
                <div key={c.key} className="flex items-baseline justify-between gap-3 text-[13px]">
                  <dt className="text-ink-muted">{c.label}</dt>
                  <dd className={cn("font-medium tabular", c.bad && value ? "text-bad-ink" : "text-ink")}>{formatNumber(value)}</dd>
                </div>
              );
            })}
          </dl>
        </div>
      ))}
    </div>
  );
}
