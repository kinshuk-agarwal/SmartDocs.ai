/**
 * Ask: a chat with your documents. One conversation can move between any topics and domains;
 * follow-ups ("tell me more", "summarize both of them") are understood from the earlier turns.
 * Conversations are saved on the server (ConversationList); every answer cites its sources.
 */
import {
  ArrowUp, BookOpenText, ChevronDown, Files, Loader2, MessagesSquare, MessageSquarePlus, SlidersHorizontal, Sparkles,
} from "lucide-react";
import * as React from "react";
import { Link, useSearchParams } from "react-router";

import { ErrorCode, ErrorState, FileTypeIcon, KeyValueList } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Dialog, DialogTitle, Select, SheetContent, Tooltip } from "@/components/ui/overlays";
import { Badge, Skeleton } from "@/components/ui/primitives";
import { type SourceDocument, sourceMetadata } from "@/lib/api/types";
import { formatDateTime, formatNumber, locationLabel, modelLabel } from "@/lib/format";
import { useDocuments, useDomains, useIndexStats, useSystemInfo } from "@/lib/hooks";
import { cn } from "@/lib/utils";
import { AnswerBody } from "./AnswerBody";
import { ConversationList } from "./ConversationList";
import { DocumentScopePicker, MAX_SCOPE_DOCUMENTS } from "./DocumentScopePicker";
import { GraphFacts } from "./GraphFacts";
import { KnowledgeAreaChips } from "./KnowledgeAreas";
import { type Exchange, type ScopedDocument, useAskSession } from "./session";

export function AskPage() {
  const session = useAskSession();
  const pending = session.exchanges.some((e) => e.status === "pending");
  const [domainId, setDomainId] = React.useState<string | null>(null);
  const [chatsOpen, setChatsOpen] = React.useState(false);
  const scroller = React.useRef<HTMLDivElement>(null);

  // Keep the newest message in view: when a question is asked, answered, or a chat is opened.
  const last = session.exchanges[session.exchanges.length - 1];
  React.useEffect(() => {
    const el = scroller.current;
    el?.scrollTo?.({ top: el.scrollHeight, behavior: last?.status === "pending" ? "smooth" : "auto" });
  }, [last?.id, last?.status, session.loading]);

  const title = session.exchanges[0]?.query;
  return (
    <div className="flex h-[calc(100dvh-3.5rem-0.75rem)] min-h-[30rem] gap-3 pb-3">
      <aside className="hidden w-64 shrink-0 lg:block">
        <ConversationList className="h-full" />
      </aside>

      <section aria-label="Chat" className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-card">
        <header className="flex items-center gap-2 border-b border-border px-4 py-2.5">
          <Button variant="ghost" size="icon-sm" className="lg:hidden" aria-label="Show chats" onClick={() => setChatsOpen(true)}>
            <MessagesSquare />
          </Button>
          <div className="min-w-0 flex-1">
            <h1 className="truncate text-[14px] font-semibold text-ink">{title ?? "New chat"}</h1>
            <p className="text-[11.5px] text-ink-muted">
              {session.exchanges.length > 0
                ? `${session.exchanges.length} ${session.exchanges.length === 1 ? "question" : "questions"} · ask anything, about any document or area`
                : "Ask anything about your documents, then keep the conversation going"}
            </p>
          </div>
          <Button variant="outline" size="sm" className="lg:hidden" onClick={session.newChat} disabled={pending || session.exchanges.length === 0}>
            <MessageSquarePlus /> New chat
          </Button>
        </header>

        <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto scrollbar-thin">
          <div className="mx-auto w-full max-w-4xl px-4 py-6 sm:px-8">
            {session.loading ? (
              <div className="space-y-4" aria-busy="true"><Skeleton className="ml-auto h-10 w-2/3" /><Skeleton className="h-24" /></div>
            ) : session.loadError ? (
              <ErrorState error={session.loadError} title="This conversation couldn't be opened" onRetry={session.newChat} />
            ) : session.exchanges.length === 0 ? (
              <EmptyChat onAsk={(q) => void session.ask(q, 5, [], null)} />
            ) : (
              <div role="log" aria-label="Conversation" className="space-y-8">
                {session.exchanges.map((e) => <Turn key={e.id} exchange={e} />)}
              </div>
            )}
          </div>
        </div>

        <div className="border-t border-border bg-subtle/40 px-4 pt-3 pb-2 sm:px-6">
          <div className="mx-auto w-full max-w-4xl">
            <Composer disabled={pending || session.loading} onAsk={session.ask} domainId={domainId} onDomainChange={setDomainId}
              followUp={session.exchanges.length > 0} />
          </div>
        </div>
      </section>

      <Dialog open={chatsOpen} onOpenChange={setChatsOpen}>
        <SheetContent className="p-3" onClick={(e) => (e.target as HTMLElement).closest("button[aria-current], ul button") && setChatsOpen(false)}>
          <DialogTitle className="sr-only">Chats</DialogTitle>
          <ConversationList className="h-full" />
        </SheetContent>
      </Dialog>
    </div>
  );
}

// --------------------------------------------------------------------------- empty chat

/** "SEC-02_Data_Retention_and_Privacy_Standard.md" -> "SEC-02 Data Retention and Privacy Standard". */
function readableTitle(filename: string) {
  return filename.replace(/\.[a-z0-9]+$/i, "").replace(/_+/g, " ").trim();
}

function EmptyChat({ onAsk }: { onAsk: (query: string) => void }) {
  const system = useSystemInfo();
  const docs = useDocuments({ limit: 3, status: "indexed" });
  const names = (docs.data?.documents ?? []).map((d) => readableTitle(d.filename));
  const suggestions = [
    names[0] && `Summarize ${names[0]}`,
    names.length >= 2 && `Compare ${names[0]} and ${names[1]}`,
    names[2] && `What are the key points of ${names[2]}?`,
  ].filter(Boolean) as string[];
  return (
    <div className="flex flex-col items-center pt-[8vh] text-center">
      <div className="mb-4 flex size-11 items-center justify-center rounded-xl bg-brand-soft text-brand"><Sparkles className="size-5" /></div>
      <p className="font-display text-[21px] font-semibold text-ink">What would you like to know?</p>
      <p className="mt-1.5 max-w-md text-[13px] text-ink-muted">
        Ask about any document or knowledge area, and follow up in the same chat. Answers come from passages of your documents, passed to{" "}
        {system.data ? <span className="font-medium text-ink-secondary">{system.data.llm_model}</span> : "the language model"}, with every source cited.
      </p>
      {suggestions.length > 0 && (
        <div className="mt-6 grid w-full max-w-2xl gap-2 sm:grid-cols-3" role="group" aria-label="Suggested questions">
          {suggestions.map((s) => (
            <button key={s} type="button" onClick={() => onAsk(s)}
              className="rounded-lg border border-border bg-surface px-3.5 py-3 text-left text-[12.5px] leading-snug text-ink-secondary transition-colors hover:border-border-strong hover:bg-subtle hover:text-ink">
              <span className="line-clamp-3">{s}</span>
            </button>
          ))}
        </div>
      )}
      {docs.data && names.length === 0 && (
        <p className="mt-6 text-[13px] text-ink-muted">No indexed documents yet. <Link to="/documents?upload=1" className="text-brand hover:underline">Upload documents</Link> to start.</p>
      )}
    </div>
  );
}

// --------------------------------------------------------------------------- composer

function Composer({ disabled, onAsk, domainId, onDomainChange, followUp }: {
  disabled: boolean;
  onAsk: (q: string, k: number, scope: ScopedDocument[], domain: { id: string; name: string } | null) => Promise<void>;
  domainId: string | null;
  onDomainChange: (id: string | null) => void;
  followUp: boolean;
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

  // Grow with the text (up to a limit), like a chat input.
  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [question]);

  const submit = () => {
    const q = question.trim();
    if (!q || disabled) return;
    const names = new Map(indexed.map((d) => [d.id, d.filename]));
    const area = areaOptions.find((d) => d.id === domainId);
    void onAsk(q, topK, scope.map((id) => ({ id, filename: names.get(id) ?? id })), area ? { id: area.id, name: area.name } : null);
    setQuestion("");
  };

  return (
    <>
      <form
        className="rounded-2xl border border-border bg-surface shadow-card focus-within:border-brand-ring focus-within:ring-[3px] focus-within:ring-brand-ring/20"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <label htmlFor="ask-input" className="sr-only">Question</label>
        <textarea
          id="ask-input"
          ref={ref}
          rows={1}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          placeholder={followUp ? "Ask a follow-up, or anything else…" : "Ask about your documents…"}
          className="block max-h-[200px] min-h-[2.75rem] w-full resize-none bg-transparent px-4 pt-3 text-[14.5px] leading-relaxed text-ink outline-none placeholder:text-ink-faint"
        />
        <div className="flex flex-wrap items-center gap-1.5 px-2 pt-1 pb-2">
          <DocumentScopePicker documents={indexed} selected={scope} onChange={setScope} loading={docs.isPending} disabled={disabled} />
          {areaOptions.length > 0 && (
            <Select
              ariaLabel="Knowledge area"
              prefix="Area"
              value={domainId ?? "all"}
              onValueChange={(v) => onDomainChange(v === "all" ? null : v)}
              options={[{ value: "all", label: "All my areas" }, ...areaOptions.map((d) => ({
                value: d.id, label: <span style={{ paddingLeft: `${(d.depth - 1) * 12}px` }}>{d.name}</span>,
              }))]}
              className="h-8 max-w-[14rem] border-transparent bg-transparent shadow-none hover:bg-subtle"
              disabled={disabled}
            />
          )}
          <Select
            ariaLabel="Number of passages to retrieve"
            prefix="Top-k"
            value={String(topK)}
            onValueChange={(v) => setK(Number(v))}
            options={Array.from({ length: limits?.max_top_k ?? 8 }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }))}
            className="h-8 w-[6.5rem] border-transparent bg-transparent shadow-none hover:bg-subtle"
            disabled={!limits}
          />
          <Button type="submit" size="icon" aria-label="Ask" disabled={disabled || !question.trim()} className="ml-auto rounded-full">
            {disabled ? <Loader2 className="animate-spin" /> : <ArrowUp />}
          </Button>
        </div>
      </form>
      <p className="mt-1.5 text-center text-[11px] text-ink-faint">
        Answers use only your documents and cite them. Your questions are saved and visible to workspace admins. Enter to send · Shift+Enter for a new line
      </p>
    </>
  );
}

// --------------------------------------------------------------------------- a question and its answer

/** Options offered when a question was too ambiguous to answer; each asks the refined question. */
function ClarificationOptions({ exchange, options }: {
  exchange: Exchange;
  options: { label: string; query: string; document_ids?: string[] }[];
}) {
  const session = useAskSession();
  if (options.length === 0) {
    return <p className="mt-1.5 text-[12.5px] text-ink-muted">Rephrase the question with the topic, term or document you mean.</p>;
  }
  return (
    <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Clarify the question">
      {options.map((o) => (
        <Button key={o.label} size="sm" variant="outline"
          onClick={() => void session.ask(o.query, exchange.k, (o.document_ids ?? []).map((id) => ({ id, filename: o.label })), exchange.domain ?? null)}>
          {o.label}
        </Button>
      ))}
    </div>
  );
}

function Turn({ exchange }: { exchange: Exchange }) {
  const follow = exchange.result?.follow_up;
  const scoped = (exchange.scope?.length ?? 0) > 0;
  return (
    <article aria-label={`Question: ${exchange.query}`} className="space-y-4">
      <div className="flex flex-col items-end gap-1">
        <p className="max-w-[85%] rounded-2xl rounded-br-md bg-brand-soft px-4 py-2.5 text-[14.5px] leading-relaxed break-words whitespace-pre-wrap text-ink">
          {exchange.query}
        </p>
        {(scoped || exchange.domain) && <ScopeLine scope={exchange.scope} domain={exchange.domain?.name} />}
        {follow && (
          <p className="max-w-[85%] text-right text-[11.5px] text-ink-muted" title={follow.reason}>
            Understood as a follow-up{follow.method === "llm" ? " (rewritten by the model)" : ""}:{" "}
            <span className="text-ink-secondary">{follow.resolved_query}</span>
            {(follow.document_ids?.length ?? 0) > 0 && <> · using the documents discussed earlier</>}
          </p>
        )}
      </div>
      <Answer exchange={exchange} />
    </article>
  );
}

function Answer({ exchange }: { exchange: Exchange }) {
  const [panel, setPanel] = React.useState<"sources" | "details" | null>(null);
  const panelRef = React.useRef<HTMLDivElement>(null);
  // An opened panel may start below the visible part of the chat: bring it into view.
  React.useEffect(() => {
    if (panel) panelRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  }, [panel]);
  const [highlight, setHighlight] = React.useState<number | null>(null);
  const [expanded, setExpanded] = React.useState<Set<number>>(new Set());

  const cite = React.useCallback((rank: number) => {
    setPanel("sources");
    setExpanded((prev) => new Set(prev).add(rank));
    setHighlight(rank);
    window.setTimeout(() => document.getElementById(`source-${rank}-${exchange.id}`)?.scrollIntoView?.({ behavior: "smooth", block: "center" }), 30);
    window.setTimeout(() => setHighlight((h) => (h === rank ? null : h)), 1800);
  }, [exchange.id]);

  const result = exchange.result;
  const sources = result?.source_documents ?? [];
  // Answers from before citations were reported have no `citations` field: show no cited state.
  const cited = result?.citations ? new Set(result.citations) : undefined;

  return (
    <div className="flex gap-3">
      <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-brand text-white" aria-hidden>
        <Sparkles className="size-3.5" />
      </div>
      <div className="min-w-0 flex-1">
        {exchange.status === "pending" && (
          <div aria-live="polite" aria-busy="true">
            <p className="mb-3 flex items-center gap-2 text-[13px] text-ink-muted">
              <Loader2 className="size-4 animate-spin text-brand" /> Searching your documents and writing an answer…
            </p>
            <div className="space-y-2.5"><Skeleton className="h-4 w-[92%]" /><Skeleton className="h-4 w-[78%]" /></div>
          </div>
        )}

        {exchange.status === "error" && exchange.error && (
          <div role="alert" className="rounded-lg border border-bad/25 bg-bad-soft px-4 py-3">
            <p className="text-[13.5px] font-medium text-bad-ink">{exchange.error.detail}</p>
            <ErrorHint code={exchange.error.code} />
            <ErrorCode code={exchange.error.code} status={exchange.error.status || undefined} className="mt-2" />
          </div>
        )}

        {result && sources.length === 0 && (
          <div>
            <p className="text-[14.5px] leading-relaxed text-ink">{result.answer}</p>
            {result.clarification ? (
              <ClarificationOptions exchange={exchange} options={result.clarification.options ?? []} />
            ) : result.intent?.type === "blocked" ? (
              <p className="mt-1.5 text-[12.5px] text-ink-muted">
                This request looked like an attempt to change the assistant&apos;s rules or reveal its configuration, so nothing was searched or sent to the model.
              </p>
            ) : (
              <p className="mt-1.5 text-[12.5px] text-ink-muted">
                {result.evidence && result.evidence.sufficient === false && result.evidence.top_distance != null
                  ? `${result.evidence.reason} No answer was generated.`
                  : "No passage you have access to matched this question, so no answer was generated."}{" "}
                <Link to="/documents" className="text-brand hover:underline">See the documents available to you</Link>.
              </p>
            )}
          </div>
        )}

        {result && sources.length > 0 && (
          <>
            <AnswerBody answer={result.answer} sources={sources} onCite={cite} />
            {result.graph && <GraphFacts graph={result.graph} sources={sources} onCite={cite} />}
            {cited && cited.size === 0 && (
              <p className="mt-3 text-[12.5px] text-ink-muted">The model didn&apos;t cite specific passages; the sources are the passages it was given.</p>
            )}
            {result.knowledge_areas && <KnowledgeAreaChips areas={result.knowledge_areas} className="mt-3" />}
            <div className="mt-3 flex flex-wrap items-center gap-1.5">
              <Button variant={panel === "sources" ? "secondary" : "ghost"} size="sm" aria-expanded={panel === "sources"}
                onClick={() => setPanel(panel === "sources" ? null : "sources")}>
                <BookOpenText /> Sources <Badge variant="muted" size="sm">{sources.length}</Badge>
                {cited && cited.size > 0 && <span className="text-[12px] font-normal text-ink-muted">{cited.size} cited</span>}
              </Button>
              <Button variant={panel === "details" ? "secondary" : "ghost"} size="sm" aria-expanded={panel === "details"}
                onClick={() => setPanel(panel === "details" ? null : "details")}>
                <SlidersHorizontal /> How it was answered
              </Button>
              {exchange.answeredAt && (
                <time className="ml-auto text-[11.5px] text-ink-faint" dateTime={exchange.answeredAt}>{formatDateTime(exchange.answeredAt)}</time>
              )}
            </div>
            <div ref={panelRef}>
            {panel === "sources" && (
              <ol aria-label="Sources" className="mt-2 divide-y divide-border rounded-lg border border-border animate-fade-in">
                {sources.map((s) => (
                  <SourceRow
                    key={s.rank}
                    id={`source-${s.rank}-${exchange.id}`}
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
            )}
            {panel === "details" && <Details exchange={exchange} />}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function ErrorHint({ code }: { code: string }) {
  const system = useSystemInfo();
  const hints: Record<string, string> = {
    llm_provider_error: system.data?.llm_provider === "ollama"
      ? `Check that Ollama is running and that the “${system.data.llm_model}” model is pulled.`
      : "Check the language model provider configuration and credentials on the server.",
    embedding_provider_error: "The embedding model could not embed the question. Check the embedding provider on the server.",
    vector_index_error: "The vector index could not be queried. Check System health.",
    network_error: "The SmartDocs API is not reachable.",
  };
  return hints[code] ? <p className="mt-1 text-[12.5px] text-ink-secondary">{hints[code]}</p> : null;
}

function ScopeLine({ scope, domain }: { scope?: ScopedDocument[]; domain?: string }) {
  return (
    <div className="flex max-w-[85%] flex-wrap items-center justify-end gap-1.5 text-[11.5px] text-ink-muted">
      <Files className="size-3.5" />
      {scope && scope.length > 0 ? <>Searched only</> : <>Searched all documents</>}
      {scope?.map((d) => (
        <Link key={d.id} to={`/documents/${d.id}`} title={d.filename}
          className="inline-block max-w-[16rem] truncate rounded-md border border-border bg-surface px-1.5 py-0.5 font-medium text-ink-secondary hover:text-brand">
          {d.filename}
        </Link>
      ))}
      {domain && <span>in {domain}</span>}
    </div>
  );
}

function SourceRow({ id, source, cited, highlighted, open, onToggle }: { id: string; source: SourceDocument; cited?: boolean; highlighted: boolean; open: boolean; onToggle: () => void }) {
  const meta = sourceMetadata(source);
  const unavailable = (meta as { unavailable?: boolean }).unavailable;
  const location = [
    meta.version_number != null && `v${meta.version_number}`,
    locationLabel(meta),
    meta.chunk_index != null && `chunk #${meta.chunk_index}`,
  ].filter(Boolean).join(" · ");
  return (
    <li id={id} className={cn("px-3.5 transition-colors duration-500", highlighted && "bg-brand-softer")}>
      <div className="flex items-center gap-2.5 py-2.5">
        <span className="w-5 shrink-0 text-[12px] text-ink-faint tabular">{source.rank}</span>
        <FileTypeIcon fileType={meta.file_type} size="sm" />
        <div className="min-w-0 flex-1">
          {meta.document_id ? (
            <Link to={`/documents/${meta.document_id}`} className="block truncate text-[13px] font-medium text-ink hover:text-brand hover:underline">{meta.source}</Link>
          ) : (
            <span className="block truncate text-[13px] font-medium text-ink">{meta.source}</span>
          )}
          {location && <p className="text-[11.5px] text-ink-muted">{location}</p>}
        </div>
        {cited !== undefined && (
          <Tooltip content={cited ? `The answer cites this passage as [${source.rank}].` : "Given to the model, but not cited in the answer."}>
            <span><Badge variant={cited ? "solid" : "muted"} size="sm">{cited ? "Cited" : "Not cited"}</Badge></span>
          </Tooltip>
        )}
        <Tooltip content="Cosine distance between the question and this passage in embedding space. Lower means closer. It is not a confidence score.">
          <span className="hidden w-[6.5rem] text-right text-[11.5px] text-ink-muted tabular sm:inline">
            Distance <span className="font-medium text-ink-secondary">{source.distance.toFixed(3)}</span>
          </span>
        </Tooltip>
        <Button variant="ghost" size="icon-sm" onClick={onToggle} aria-expanded={open} aria-label={open ? "Hide passage" : "Show passage"}>
          <ChevronDown className={cn("transition-transform", open && "rotate-180")} />
        </Button>
      </div>
      {open && (
        <div className="mb-3 ml-7 rounded-md bg-subtle/70 px-3.5 py-2.5 animate-fade-in">
          {unavailable ? (
            <p className="text-[13px] text-ink-muted">This passage is no longer available: the document was deleted or you can no longer read it.</p>
          ) : (
            <p className="font-serif text-[14px] leading-[1.65] whitespace-pre-wrap break-words text-ink">{source.content}</p>
          )}
        </div>
      )}
    </li>
  );
}

// --------------------------------------------------------------------------- how it was answered

function Details({ exchange }: { exchange: Exchange }) {
  const system = useSystemInfo();
  const stats = useIndexStats();
  const sources = exchange.result?.source_documents ?? [];
  const first = sources[0] ? sourceMetadata(sources[0]) : undefined;
  const model = first?.embedding_model ?? system.data?.embedding_model;
  const dims = stats.data?.embedding_models.find((m) => m.model === model)?.dimensions as number | undefined;
  return (
    <div className="mt-2 grid gap-x-8 rounded-lg border border-border px-4 py-1 animate-fade-in sm:grid-cols-2">
      <KeyValueList items={[
        { label: "Searched", value: exchange.scope?.length ? `${formatNumber(exchange.scope.length)} selected document${exchange.scope.length === 1 ? "" : "s"}` : "All documents" },
        { label: "Passages cited", value: exchange.result?.citations ? formatNumber(exchange.result.citations.length) : "—" },
        { label: "Top-k requested", value: formatNumber(exchange.k) },
        { label: "Embedding model", value: <span title={model}>{modelLabel(model)}</span>, mono: true },
        { label: "Embedding dimensions", value: dims != null ? formatNumber(dims) : "—" },
        { label: "Answer model", value: system.data ? `${system.data.llm_provider} · ${system.data.llm_model}` : "—" },
      ]} />
      <TraceView exchange={exchange} />
    </div>
  );
}

const TRACE_ROWS: [string, string][] = [
  ["embed_ms", "Embed question"], ["keyword_ms", "Keyword search (BM25)"], ["search_ms", "Vector search"],
  ["hydrate_ms", "Authorize + load passages"], ["expand_ms", "Expand to sections"], ["generate_ms", "Generate answer"],
  ["total_ms", "Total"],
];

const SEARCH_METHOD: Record<string, string> = {
  keyword: "Keyword (BM25)", semantic: "Semantic (vector)", hybrid: "Hybrid (keyword + vector, fused)",
  document_overview: "Whole document (sections in order)",
};

/** Server-measured timings and counts for an answer (also kept in the query history). */
function TraceView({ exchange }: { exchange?: Exchange }) {
  const trace = (exchange?.result?.trace ?? null) as Record<string, unknown> | null;
  if (!trace) return null;
  // Chosen automatically per question; shown for transparency, never selected by the user.
  const route = trace.route as { strategy?: string; reason?: string; fallback?: string } | undefined;
  const intent = trace.intent as { type?: string; reason?: string } | undefined;
  const graph = trace.graph as { used?: boolean; reason?: string; facts?: unknown[] } | undefined;
  const parts = trace.sub_queries as string[] | undefined;
  return (
    <KeyValueList items={[
      ...(intent?.type ? [{ label: "Question type", value: <span title={intent.reason}>{intent.type.replace("_", " ")}</span> }] : []),
      ...(route?.strategy ? [{
        label: "Search method",
        value: <span title={route.reason}>{SEARCH_METHOD[route.strategy] ?? route.strategy}{route.fallback ? " → vector (no keyword match)" : ""}</span>,
      }] : []),
      ...(parts?.length ? [{ label: "Searched in parts", value: `${parts.length} sub-questions` }] : []),
      ...TRACE_ROWS.filter(([k]) => typeof trace[k] === "number").map(([k, label]) => ({ label, value: `${trace[k]} ms` })),
      ...(graph ? [{
        label: "Knowledge graph",
        value: <span title={graph.reason}>{graph.used ? `${graph.facts?.length ?? 0} relation(s) used` : "not used (no connecting relations)"}</span>,
      }] : []),
      { label: "Passages found", value: formatNumber(Number(trace.retrieved ?? 0)) },
      { label: "Passages you may read", value: formatNumber(Number(trace.authorized ?? 0)) },
      { label: "Excerpts given to the model", value: formatNumber(Number(trace.excerpts ?? 0)) },
    ]} />
  );
}
