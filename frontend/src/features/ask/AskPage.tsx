import {
  ArrowUp, BookOpenText, ChevronDown, CircleHelp, FileQuestion, Files, History, Layers, Loader2, MessageSquareText, Quote,
  Route, Sparkles, Trash2,
} from "lucide-react";
import * as React from "react";
import { Link, useSearchParams } from "react-router";

import {
  ErrorCode, FileTypeIcon, KeyValueList, PageHeader,
} from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select, Tabs, TabsContent, TabsList, TabsTrigger, Tooltip } from "@/components/ui/overlays";
import { Badge, Card, Skeleton } from "@/components/ui/primitives";
import { type SourceDocument, sourceMetadata } from "@/lib/api/types";
import { formatDateTime, formatNumber, formatRelative, locationLabel, modelLabel } from "@/lib/format";
import { useDocuments, useDomains, useIndexStats, useSystemInfo } from "@/lib/hooks";
import { cn } from "@/lib/utils";
import { AnswerBody } from "./AnswerBody";
import { DocumentScopePicker, MAX_SCOPE_DOCUMENTS } from "./DocumentScopePicker";
import { AvailableAreas, KnowledgeAreaChips } from "./KnowledgeAreas";
import { type Exchange, type ScopedDocument, useAskSession } from "./session";

export function AskPage() {
  const session = useAskSession();
  const system = useSystemInfo();
  const active = session.exchanges.find((e) => e.id === session.activeId) ?? session.exchanges[0];
  const pending = session.exchanges.some((e) => e.status === "pending");
  const [domainId, setDomainId] = React.useState<string | null>(null);

  return (
    <>
      <PageHeader
        crumbs={[{ label: "Ask" }]}
        title="Ask your documents"
        description="Answers are generated only from passages retrieved from your indexed documents, with every source cited."
      />
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-5">
          <Composer disabled={pending} onAsk={session.ask} domainId={domainId} onDomainChange={setDomainId} />
          {active ? (
            <ExchangeView key={active.id} exchange={active} />
          ) : (
            <Card>
              <div className="flex flex-col items-center px-6 py-14 text-center">
                <div className="mb-4 flex size-11 items-center justify-center rounded-xl bg-brand-soft text-brand"><MessageSquareText className="size-5" /></div>
                <p className="font-display text-[19px] font-semibold text-ink">Ask anything about your documents</p>
                <p className="mt-1.5 max-w-md text-[13px] text-ink-muted">
                  The most similar passages are retrieved from the index and passed to{" "}
                  {system.data ? <span className="font-medium text-ink-secondary">{system.data.llm_model}</span> : "the language model"}, which must cite them.
                </p>
              </div>
            </Card>
          )}
        </div>
        <aside className="min-w-0 space-y-5 xl:sticky xl:top-[5.5rem] xl:self-start">
          <AvailableAreas selected={domainId} onSelect={setDomainId} />
          <InsightPanel exchange={active?.status === "done" ? active : undefined} />
          {session.exchanges.length > 0 && <SessionHistory />}
        </aside>
      </div>
    </>
  );
}

// --------------------------------------------------------------------------- composer

function Composer({ disabled, onAsk, domainId, onDomainChange }: {
  disabled: boolean;
  onAsk: (q: string, k: number, scope: ScopedDocument[], domain: { id: string; name: string } | null) => Promise<void>;
  domainId: string | null;
  onDomainChange: (id: string | null) => void;
}) {
  const system = useSystemInfo();
  const domains = useDomains();
  const areaOptions = (domains.data?.domains ?? []).filter((d) => d.effective_enabled);
  const limits = system.data?.limits;
  const [question, setQuestion] = React.useState("");
  const [k, setK] = React.useState<number | null>(null);
  const topK = k ?? limits?.default_top_k ?? 3;
  const ref = React.useRef<HTMLTextAreaElement>(null);

  // Document scope: preselected from "/ask?document=<id>" links (e.g. a document's "Ask" button).
  const [searchParams] = useSearchParams();
  const [scope, setScope] = React.useState<string[]>(() =>
    [...new Set(searchParams.getAll("document"))].slice(0, MAX_SCOPE_DOCUMENTS));
  const docs = useDocuments({ limit: 200, status: "indexed" });
  const indexed = React.useMemo(() => docs.data?.documents ?? [], [docs.data]);
  // Forget selections that are no longer searchable (deleted, failed, or a bad link).
  React.useEffect(() => {
    if (!docs.data) return;
    const known = new Set(indexed.map((d) => d.id));
    setScope((prev) => (prev.every((id) => known.has(id)) ? prev : prev.filter((id) => known.has(id))));
  }, [docs.data, indexed]);

  const submit = () => {
    const q = question.trim();
    if (!q || disabled) return;
    const names = new Map(indexed.map((d) => [d.id, d.filename]));
    const area = areaOptions.find((d) => d.id === domainId);
    void onAsk(q, topK, scope.map((id) => ({ id, filename: names.get(id) ?? id })), area ? { id: area.id, name: area.name } : null);
    setQuestion("");
  };

  return (
    <Card className="p-2 focus-within:border-brand-ring focus-within:ring-[3px] focus-within:ring-brand-ring/20">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <label htmlFor="ask-input" className="sr-only">Question</label>
        <textarea
          id="ask-input"
          ref={ref}
          rows={2}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          placeholder="What are the key requirements for vendor onboarding?"
          className="block max-h-56 min-h-[3.5rem] w-full resize-none bg-transparent px-3 pt-2.5 text-[15px] leading-relaxed text-ink outline-none placeholder:text-ink-faint"
        />
        <div className="flex flex-wrap items-center gap-2 px-1.5 pt-1 pb-0.5">
          <DocumentScopePicker
            documents={indexed}
            selected={scope}
            onChange={setScope}
            loading={docs.isPending}
            disabled={disabled}
          />
          {areaOptions.length > 0 && (
            <Select
              ariaLabel="Knowledge area"
              prefix="Area"
              value={domainId ?? "all"}
              onValueChange={(v) => onDomainChange(v === "all" ? null : v)}
              options={[{ value: "all", label: "All my areas" }, ...areaOptions.map((d) => ({
                value: d.id, label: <span style={{ paddingLeft: `${(d.depth - 1) * 12}px` }}>{d.name}</span>,
              }))]}
              className="h-8 max-w-[15rem] shadow-none"
              disabled={disabled}
            />
          )}
          <Select
            ariaLabel="Number of passages to retrieve"
            prefix="Top-k"
            value={String(topK)}
            onValueChange={(v) => setK(Number(v))}
            options={Array.from({ length: limits?.max_top_k ?? 8 }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }))}
            className="h-8 w-[6.5rem] shadow-none"
            disabled={!limits}
          />
          <Tooltip content="Retrieval uses vector similarity over the active index. Hybrid search and reranking are not part of this version.">
            <span className="hidden items-center gap-1.5 rounded-md px-2 text-[12px] text-ink-muted sm:inline-flex">
              <CircleHelp className="size-3.5" /> Vector retrieval
            </span>
          </Tooltip>
          <span className="ml-auto hidden text-[11.5px] text-ink-faint sm:inline">Enter to ask · Shift+Enter for a new line</span>
          <Button type="submit" size="icon" aria-label="Ask" disabled={disabled || !question.trim()} className="rounded-lg">
            {disabled ? <Loader2 className="animate-spin" /> : <ArrowUp />}
          </Button>
        </div>
      </form>
    </Card>
  );
}

// --------------------------------------------------------------------------- exchange

function ExchangeView({ exchange }: { exchange: Exchange }) {
  const [highlight, setHighlight] = React.useState<number | null>(null);
  const [tab, setTab] = React.useState("sources");
  const [expanded, setExpanded] = React.useState<Set<number>>(new Set());

  const cite = React.useCallback((rank: number) => {
    setTab("sources");
    setExpanded((prev) => new Set(prev).add(rank));
    setHighlight(rank);
    window.setTimeout(() => document.getElementById(`source-${rank}`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 30);
    window.setTimeout(() => setHighlight((h) => (h === rank ? null : h)), 1800);
  }, []);

  const result = exchange.result;
  const sources = result?.source_documents ?? [];
  // Answers from before citations were reported have no `citations` field: show no cited state.
  const cited = result?.citations ? new Set(result.citations) : undefined;

  return (
    <Card className="overflow-hidden">
      <div className="border-b border-border bg-subtle/50 px-6 py-4">
        <p className="text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">Question</p>
        <p className="mt-1 text-[15px] font-medium break-words whitespace-pre-wrap text-ink">{exchange.query}</p>
        <ScopeLine scope={exchange.scope} />
        {exchange.domain && <p className="mt-1 text-[12px] text-ink-muted">Knowledge area: <span className="text-ink-secondary">{exchange.domain.name}</span></p>}
      </div>

      <div className="px-6 pt-5 pb-6">
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="flex items-center gap-2 text-[15px] font-semibold text-ink"><Sparkles className="size-4 text-brand" /> Answer</h2>
          {exchange.answeredAt && exchange.status !== "pending" && (
            <time className="text-[12px] text-ink-muted" dateTime={exchange.answeredAt} title="When this browser received the answer">
              {formatDateTime(exchange.answeredAt)}
            </time>
          )}
        </div>

        {exchange.status === "pending" && (
          <div aria-live="polite" aria-busy="true">
            <p className="mb-4 flex items-center gap-2 text-[13px] text-ink-muted">
              <Loader2 className="size-4 animate-spin text-brand" />
              Retrieving the top {exchange.k} passages and generating an answer…
            </p>
            <div className="space-y-2.5">
              <Skeleton className="h-4 w-[92%]" />
              <Skeleton className="h-4 w-[86%]" />
              <Skeleton className="h-4 w-[64%]" />
            </div>
          </div>
        )}

        {exchange.status === "error" && exchange.error && (
          <div role="alert" className="rounded-lg border border-bad/25 bg-bad-soft px-4 py-3.5">
            <p className="text-[13.5px] font-medium text-bad-ink">{exchange.error.detail}</p>
            <ErrorHint code={exchange.error.code} />
            <ErrorCode code={exchange.error.code} status={exchange.error.status || undefined} className="mt-2" />
          </div>
        )}

        {result?.knowledge_areas && <KnowledgeAreaChips areas={result.knowledge_areas} className="mb-4" />}
        {result && (
          sources.length === 0 ? (
            <div className="rounded-lg border border-border bg-subtle/60 px-4 py-4">
              <p className="text-[14px] text-ink">{result.answer}</p>
              <p className="mt-1.5 text-[12.5px] text-ink-muted">
                No passage you have access to matched this question, so no answer was generated.{" "}
                <Link to="/documents" className="text-brand hover:underline">See the documents available to you</Link>.
              </p>
            </div>
          ) : (
            <>
              <AnswerBody answer={result.answer} sources={sources} onCite={cite} />
              {cited && cited.size === 0 && (
                <p className="mt-4 rounded-md border border-border bg-subtle/60 px-3 py-2 text-[12.5px] text-ink-muted">
                  The model didn&apos;t cite specific passages in this answer. The sources below are the passages it was given.
                </p>
              )}
            </>
          )
        )}
      </div>

      {sources.length > 0 && (
        <Tabs value={tab} onValueChange={setTab} className="border-t border-border">
          <TabsList className="px-6 pt-3">
            <TabsTrigger value="sources">
              <BookOpenText /> Sources <Badge variant="muted" size="sm">{sources.length}</Badge>
              {cited && cited.size > 0 && <span className="text-[12px] font-normal text-ink-muted">{cited.size} cited</span>}
            </TabsTrigger>
            <TabsTrigger value="passages"><Quote /> Key passages</TabsTrigger>
          </TabsList>
          <TabsContent value="sources">
            <ol className="divide-y divide-border">
              {sources.map((s) => (
                <SourceRow
                  key={s.rank}
                  source={s}
                  cited={cited ? cited.has(s.rank) : undefined}
                  highlighted={highlight === s.rank}
                  open={expanded.has(s.rank)}
                  onToggle={() => setExpanded((prev) => {
                    const next = new Set(prev);
                    if (next.has(s.rank)) next.delete(s.rank); else next.add(s.rank);
                    return next;
                  })}
                />
              ))}
            </ol>
          </TabsContent>
          <TabsContent value="passages" className="space-y-3 px-6 py-5">
            {sources.map((s) => {
              const meta = sourceMetadata(s);
              return (
                <figure key={s.rank} className="rounded-lg border-l-[3px] border-brand/50 bg-brand-softer/70 py-3 pr-4 pl-4">
                  <blockquote className="font-serif text-[14.5px] leading-[1.65] whitespace-pre-wrap break-words text-ink">{s.content}</blockquote>
                  <figcaption className="mt-2 flex flex-wrap items-center gap-x-2 text-[12px] text-ink-muted">
                    <span className="font-medium text-ink-secondary">[{s.rank}]</span>
                    <span className="break-all">{meta.source}</span>
                    {locationLabel(meta) && <span>· {locationLabel(meta)}</span>}
                  </figcaption>
                </figure>
              );
            })}
          </TabsContent>
        </Tabs>
      )}
    </Card>
  );
}

function ErrorHint({ code }: { code: string }) {
  const system = useSystemInfo();
  const hints: Record<string, string> = {
    llm_provider_error: system.data?.llm_provider === "ollama"
      ? `Check that Ollama is running and that the “${system.data.llm_model}” model is pulled.`
      : "Check the language model provider configuration and credentials on the server.",
    embedding_provider_error: "The embedding model could not embed the question. Check the embedding provider on the server.",
    vector_index_error: "The vector index could not be queried. Check Index & Storage.",
    network_error: "The SmartDocs API is not reachable.",
  };
  return hints[code] ? <p className="mt-1 text-[12.5px] text-ink-secondary">{hints[code]}</p> : null;
}

function ScopeLine({ scope }: { scope?: ScopedDocument[] }) {
  if (!scope || scope.length === 0) {
    return <p className="mt-2 flex items-center gap-1.5 text-[12px] text-ink-muted"><Files className="size-3.5" /> Searched all documents</p>;
  }
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[12px] text-ink-muted">
      <Files className="size-3.5" /> Searched only
      {scope.map((d) => (
        <Link
          key={d.id}
          to={`/documents/${d.id}`}
          title={d.filename}
          className="inline-block max-w-[18rem] truncate rounded-md border border-border bg-surface px-1.5 py-0.5 font-medium text-ink-secondary hover:text-brand"
        >
          {d.filename}
        </Link>
      ))}
    </div>
  );
}

function SourceRow({ source, cited, highlighted, open, onToggle }: { source: SourceDocument; cited?: boolean; highlighted: boolean; open: boolean; onToggle: () => void }) {
  const meta = sourceMetadata(source);
  const location = [
    meta.version_number != null && `v${meta.version_number}`,
    locationLabel(meta),
    meta.chunk_index != null && `chunk #${meta.chunk_index}`,
  ].filter(Boolean).join(" · ");
  return (
    <li id={`source-${source.rank}`} className={cn("px-6 transition-colors duration-500", highlighted && "bg-brand-softer")}>
      <div className="flex items-center gap-3 py-3.5">
        <FileTypeIcon fileType={meta.file_type} size="sm" />
        <div className="min-w-0 flex-1">
          {meta.document_id ? (
            <Link to={`/documents/${meta.document_id}`} className="block truncate text-[13.5px] font-medium text-ink hover:text-brand hover:underline">{meta.source}</Link>
          ) : (
            <span className="block truncate text-[13.5px] font-medium text-ink">{meta.source}</span>
          )}
          <p className="text-[12px] text-ink-muted">{location}</p>
        </div>
        {cited !== undefined && (
          <Tooltip content={cited ? `The answer cites this passage as [${source.rank}].` : "Given to the model, but not cited in the answer."}>
            <span>
              <Badge variant={cited ? "solid" : "muted"} size="sm">{cited ? "Cited" : "Not cited"}</Badge>
            </span>
          </Tooltip>
        )}
        <Badge variant="brand" size="sm" className="tabular">Rank {source.rank}</Badge>
        <Tooltip content="Cosine distance between the question and this passage in embedding space. Lower means closer. It is not a confidence score.">
          <span className="hidden w-[7.5rem] text-right text-[12px] text-ink-muted tabular sm:inline">
            Distance <span className="font-medium text-ink-secondary">{source.distance.toFixed(3)}</span>
          </span>
        </Tooltip>
        <Button variant="ghost" size="icon-sm" onClick={onToggle} aria-expanded={open} aria-label={open ? "Hide passage" : "Show passage"}>
          <ChevronDown className={cn("transition-transform", open && "rotate-180")} />
        </Button>
      </div>
      {open && (
        <div className="mb-4 ml-10 rounded-lg border border-border bg-subtle/60 px-4 py-3 animate-fade-in">
          <p className="font-serif text-[14px] leading-[1.65] whitespace-pre-wrap break-words text-ink">{source.content}</p>
          <p className="mt-2 text-[11.5px] text-ink-muted sm:hidden">Cosine distance {source.distance.toFixed(3)}</p>
        </div>
      )}
    </li>
  );
}

// --------------------------------------------------------------------------- insight rail

function InsightPanel({ exchange }: { exchange?: Exchange }) {
  const system = useSystemInfo();
  const stats = useIndexStats();
  const sources = exchange?.result?.source_documents ?? [];
  const first = sources[0] ? sourceMetadata(sources[0]) : undefined;
  const model = first?.embedding_model ?? system.data?.embedding_model;
  const dims = stats.data?.embedding_models.find((m) => m.model === model)?.dimensions as number | undefined;

  return (
    <Card className="overflow-hidden">
      <Tabs defaultValue="retrieval">
        <TabsList className="px-5 pt-3">
          <TabsTrigger value="retrieval"><Layers /> Retrieval</TabsTrigger>
          <TabsTrigger value="context"><FileQuestion /> Context</TabsTrigger>
          <TabsTrigger value="trace"><Route /> Trace</TabsTrigger>
        </TabsList>

        <TabsContent value="retrieval" className="px-5 pt-2 pb-4">
          <KeyValueList
            items={[
              {
                label: "Searched",
                value: !exchange ? "—" : exchange.scope?.length
                  ? `${formatNumber(exchange.scope.length)} selected document${exchange.scope.length === 1 ? "" : "s"}`
                  : "All documents",
              },
              { label: "Passages retrieved", value: exchange ? formatNumber(sources.length) : "—" },
              { label: "Passages cited", value: exchange?.result?.citations ? formatNumber(exchange.result.citations.length) : "—" },
              { label: "Top-k requested", value: exchange ? formatNumber(exchange.k) : "—" },
              { label: "Embedding model", value: <span title={model}>{modelLabel(model)}</span>, mono: true },
              { label: "Embedding dimensions", value: dims != null ? formatNumber(dims) : "—" },
              { label: "Collection", value: system.data?.collection ?? "—", mono: true },
              { label: "Index version", value: first?.index_version ?? system.data?.index_version ?? "—", mono: true },
              { label: "Answer model", value: system.data ? `${system.data.llm_provider} · ${system.data.llm_model}` : "—" },
            ]}
          />
          {exchange && sources.length > 0 && (
            <div className="mt-4">
              <p className="mb-2 text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">Retrieved passages</p>
              <ol className="space-y-1.5">
                {sources.map((s) => {
                  const m = sourceMetadata(s);
                  return (
                    <li key={s.rank} className="flex items-center gap-2 text-[12.5px]">
                      <span className="w-5 shrink-0 text-ink-faint tabular">{s.rank}.</span>
                      <span className="min-w-0 flex-1 truncate text-ink-secondary" title={m.source}>{m.source}{locationLabel(m) ? ` · ${locationLabel(m)}` : ""}</span>
                      <span className="shrink-0 text-ink-muted tabular">{s.distance.toFixed(3)}</span>
                    </li>
                  );
                })}
              </ol>
              <p className="mt-2 text-[11px] text-ink-faint">Cosine distance; lower is closer.</p>
            </div>
          )}
        </TabsContent>

        <TabsContent value="context" className="px-5 pt-3 pb-5">
          {sources.length === 0 ? (
            <p className="py-6 text-center text-[12.5px] text-ink-muted">Ask a question to see the excerpts given to the model.</p>
          ) : (
            <>
              <p className="mb-3 text-[12px] text-ink-muted">Excerpts passed to the answer model, in rank order, each labelled as the model sees it.</p>
              <div className="max-h-[28rem] space-y-3 overflow-y-auto pr-1 scrollbar-thin">
                {sources.map((s) => {
                  const m = sourceMetadata(s);
                  const loc = [m.source, m.page != null ? `page ${m.page}` : null, m.row != null ? `row ${m.row}` : null].filter(Boolean).join(", ");
                  return (
                    <div key={s.rank} className="rounded-md border border-border bg-subtle/60 p-3">
                      <p className="mb-1.5 font-mono text-[11px] break-all text-ink-muted">[{s.rank}] (source: {loc})</p>
                      <p className="font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-words text-ink-secondary">{s.content}</p>
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </TabsContent>

        <TabsContent value="trace" className="px-5 pt-2 pb-4">
          <TraceView exchange={exchange} />
        </TabsContent>
      </Tabs>
    </Card>
  );
}

function SessionHistory() {
  const session = useAskSession();
  return (
    <Card>
      <div className="flex items-center justify-between px-5 pt-4 pb-2">
        <h2 className="flex items-center gap-2 text-[13px] font-semibold text-ink"><History className="size-4 text-ink-muted" /> This session</h2>
        <Tooltip content="Questions are kept only in this browser tab.">
          <Button variant="ghost" size="sm" onClick={session.clear} disabled={session.exchanges.some((e) => e.status === "pending")}>
            <Trash2 /> Clear
          </Button>
        </Tooltip>
      </div>
      <ul className="max-h-72 overflow-y-auto px-2 pb-2 scrollbar-thin">
        {session.exchanges.map((e) => (
          <li key={e.id}>
            <button
              type="button"
              onClick={() => session.setActive(e.id)}
              className={cn(
                "flex w-full items-start gap-2.5 rounded-lg px-3 py-2 text-left transition-colors",
                e.id === session.activeId ? "bg-brand-softer" : "hover:bg-subtle",
              )}
            >
              <span className={cn("mt-1.5 size-1.5 shrink-0 rounded-full", e.status === "pending" ? "bg-info animate-pulse" : e.status === "error" ? "bg-bad" : "bg-good")} aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="line-clamp-2 text-[12.5px] text-ink">{e.query}</span>
                <span className="text-[11px] text-ink-muted">
                  {e.status === "pending" ? "Answering…" : e.status === "error" ? "Failed" : `${e.result?.source_documents.length ?? 0} sources`} · {formatRelative(e.askedAt)}
                </span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

const TRACE_ROWS: [string, string][] = [
  ["embed_ms", "Embed question"], ["search_ms", "Vector search"], ["hydrate_ms", "Authorize + load passages"],
  ["expand_ms", "Expand to sections"], ["generate_ms", "Generate answer"], ["total_ms", "Total"],
];

/** Server-measured timings and counts for the active answer (also kept in the query history). */
function TraceView({ exchange }: { exchange?: Exchange }) {
  const trace = (exchange?.result?.trace ?? null) as Record<string, unknown> | null;
  if (!trace) return <p className="py-6 text-center text-[12.5px] text-ink-muted">Ask a question to see how it was answered.</p>;
  return (
    <>
      <KeyValueList items={[
        ...TRACE_ROWS.filter(([k]) => typeof trace[k] === "number").map(([k, label]) => ({ label, value: `${trace[k]} ms` })),
        { label: "Passages found", value: formatNumber(Number(trace.retrieved ?? 0)) },
        { label: "Passages you may read", value: formatNumber(Number(trace.authorized ?? 0)) },
        { label: "Excerpts given to the model", value: formatNumber(Number(trace.excerpts ?? 0)) },
        { label: "Answer context", value: trace.answer_context === "parent" ? "Sections (parent chunks)" : trace.answer_context ? "Passages" : "\u2014" },
      ]} />
      {exchange?.result?.query_id && (
        <p className="mt-3 text-[12px] text-ink-muted">Saved in your <Link to="/history" className="text-brand hover:underline">query history</Link>.</p>
      )}
    </>
  );
}
