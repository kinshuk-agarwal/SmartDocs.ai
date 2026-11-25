import * as React from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { Tooltip } from "@/components/ui/overlays";
import type { SourceDocument } from "@/lib/api/types";
import { sourceMetadata } from "@/lib/api/types";
import { locationLabel } from "@/lib/format";

const CITE_PREFIX = "#cite-";

/**
 * Turn the model's "[1]" / "[1, 3]" citations into markdown links to the matching source.
 * Only numbers that correspond to a returned source are linked; anything else stays literal text.
 */
export function linkCitations(answer: string, sourceCount: number): string {
  return answer.replace(/\[(\d+(?:\s*,\s*\d+)*)\](?!\()/g, (match, list: string) => {
    const nums = list.split(",").map((n) => Number(n.trim()));
    if (!nums.every((n) => Number.isInteger(n) && n >= 1 && n <= sourceCount)) return match;
    return nums.map((n) => `[${n}](${CITE_PREFIX}${n})`).join("");
  });
}

/**
 * Render a model answer. The answer is untrusted text: raw HTML is skipped (never injected),
 * images are dropped, and external links are shown as inert text with their target in a tooltip.
 */
export function AnswerBody({ answer, sources, onCite }: { answer: string; sources: SourceDocument[]; onCite: (rank: number) => void }) {
  const components = React.useMemo<Components>(() => ({
    a: ({ href, children }) => {
      if (href?.startsWith(CITE_PREFIX)) {
        const rank = Number(href.slice(CITE_PREFIX.length));
        const source = sources.find((s) => s.rank === rank);
        const meta = source ? sourceMetadata(source) : undefined;
        const label = meta ? [meta.source, locationLabel(meta)].filter(Boolean).join(" · ") : `Source ${rank}`;
        return (
          <Tooltip content={label}>
            <button
              type="button"
              onClick={() => onCite(rank)}
              aria-label={`Citation ${rank}: ${label}`}
              className="mx-[1px] inline-flex h-[18px] min-w-[18px] -translate-y-px items-center justify-center rounded-[5px] border border-brand/20 bg-brand-soft px-1 align-middle font-sans text-[10.5px] font-semibold text-brand tabular transition-colors hover:bg-brand hover:text-white"
            >
              {rank}
            </button>
          </Tooltip>
        );
      }
      return (
        <Tooltip content={href ? `Link not opened: ${href}` : undefined}>
          <span className="underline decoration-ink-faint underline-offset-2">{children}</span>
        </Tooltip>
      );
    },
    p: ({ children }) => <p className="my-3 first:mt-0 last:mb-0">{children}</p>,
    ul: ({ children }) => <ul className="my-3 list-disc space-y-1.5 pl-5 marker:text-ink-faint">{children}</ul>,
    ol: ({ children }) => <ol className="my-3 list-decimal space-y-1.5 pl-5 marker:text-ink-muted">{children}</ol>,
    li: ({ children }) => <li className="pl-1">{children}</li>,
    strong: ({ children }) => <strong className="font-semibold text-ink">{children}</strong>,
    h1: ({ children }) => <h3 className="mt-4 mb-2 text-[15px] font-semibold">{children}</h3>,
    h2: ({ children }) => <h3 className="mt-4 mb-2 text-[15px] font-semibold">{children}</h3>,
    h3: ({ children }) => <h4 className="mt-4 mb-2 text-[14px] font-semibold">{children}</h4>,
    code: ({ children }) => <code className="rounded bg-muted px-1 py-0.5 font-mono text-[12.5px]">{children}</code>,
    pre: ({ children }) => <pre className="my-3 overflow-x-auto rounded-lg bg-subtle p-3 text-[12.5px] scrollbar-thin">{children}</pre>,
    blockquote: ({ children }) => <blockquote className="my-3 border-l-2 border-brand/30 pl-3 text-ink-secondary">{children}</blockquote>,
    table: ({ children }) => <div className="my-3 overflow-x-auto"><table className="w-full border-collapse text-[13px]">{children}</table></div>,
    th: ({ children }) => <th className="border-b border-border px-2 py-1.5 text-left font-medium">{children}</th>,
    td: ({ children }) => <td className="border-b border-border/70 px-2 py-1.5">{children}</td>,
  }), [sources, onCite]);

  return (
    <div className="text-[15px] leading-[1.7] text-ink-secondary [&_strong]:text-ink">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        disallowedElements={["img"]}
        unwrapDisallowed
        components={components}
      >
        {linkCitations(answer, sources.length)}
      </ReactMarkdown>
    </div>
  );
}
