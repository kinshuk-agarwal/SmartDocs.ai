/** The knowledge-graph relations an answer followed (GraphRAG), each with the sentence that states it. */
import { ArrowRight, Share2 } from "lucide-react";

import type { AskResponse, SourceDocument } from "@/lib/api/types";
import { sourceMetadata } from "@/lib/api/types";

const RELATION: Record<string, string> = {
  depends_on: "depends on", integrates_with: "integrates with", manages: "manages", uses: "uses",
  belongs_to: "belongs to", triggers: "triggers",
};

type Graph = NonNullable<AskResponse["graph"]>;

/** The excerpt number that states a fact: the source whose passage (or one of its matched passages) is the fact's chunk. */
function rankOf(chunkId: string, sources: SourceDocument[]): number | undefined {
  return sources.find((s) => {
    const m = sourceMetadata(s) as { chunk_id?: string; matched_chunk_ids?: string[] };
    return m.chunk_id === chunkId || (m.matched_chunk_ids ?? []).includes(chunkId);
  })?.rank;
}

export function GraphFacts({ graph, sources, onCite }: { graph: Graph; sources: SourceDocument[]; onCite: (rank: number) => void }) {
  const facts = graph.facts ?? [];
  const paths = graph.paths ?? [];
  if (!graph.used || facts.length === 0) return null;
  return (
    <section aria-label="Relations used" className="mt-5 rounded-lg border border-border bg-subtle/50 px-4 py-3.5">
      <h3 className="flex items-center gap-1.5 text-[12px] font-semibold tracking-wide text-ink-faint uppercase">
        <Share2 className="size-3.5" /> Connected through the documents
      </h3>
      {paths.map((path, i) => (
        <p key={i} className="mt-2 flex flex-wrap items-center gap-1.5 text-[13px] font-medium text-ink">
          {path.map((name, j) => (
            <span key={j} className="inline-flex items-center gap-1.5">
              {j > 0 && <ArrowRight className="size-3.5 text-ink-faint" aria-label="then" />}
              <span className="rounded-md border border-border bg-surface px-1.5 py-0.5">{name}</span>
            </span>
          ))}
        </p>
      ))}
      <ul className="mt-3 space-y-2.5">
        {facts.map((f, i) => {
          const rank = rankOf(f.chunk_id, sources);
          return (
            <li key={i} className="text-[13px]">
              <span className="font-medium text-ink">{f.source}</span>{" "}
              <span className="text-ink-secondary">{RELATION[f.relation] ?? f.relation.replace("_", " ")}</span>{" "}
              <span className="font-medium text-ink">{f.target}</span>
              {rank !== undefined && (
                <button type="button" onClick={() => onCite(rank)} className="ml-1.5 rounded bg-brand/10 px-1 text-[11.5px] font-semibold text-brand hover:bg-brand/20" aria-label={`Show source ${rank}`}>
                  [{rank}]
                </button>
              )}
              <blockquote className="mt-0.5 border-l-2 border-border pl-2.5 text-[12.5px] text-ink-muted">
                “{f.sentence}” <span className="whitespace-nowrap">· {f.filename}{f.page ? `, page ${f.page}` : ""}</span>
              </blockquote>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
