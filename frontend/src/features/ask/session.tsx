/**
 * The open chat conversation. Conversations live on the server (GET /conversations); this store
 * holds the one being viewed, in order, plus answers still in flight. The id of the open
 * conversation is remembered in sessionStorage (a per-tab convenience) so the Ask page reopens it
 * after navigating away.
 */
import { useQueryClient } from "@tanstack/react-query";
import * as React from "react";

import { ApiError } from "@/lib/api/client";
import { api, qk } from "@/lib/api/endpoints";
import type { AskResponse, ConversationTurn } from "@/lib/api/types";

/** A document the question was restricted to (filename kept for display after deletion). */
export interface ScopedDocument {
  id: string;
  filename: string;
}

export interface Exchange {
  id: string;
  query: string;
  k: number;
  /** Documents the search was restricted to; empty means every document. */
  scope?: ScopedDocument[];
  /** Knowledge domain the search was restricted to. */
  domain?: { id: string; name: string } | null;
  askedAt: string;
  status: "pending" | "done" | "error";
  answeredAt?: string;
  result?: AskResponse;
  error?: { status: number; code: string; detail: string };
}

interface AskSession {
  conversationId: string | null;
  /** Oldest first. */
  exchanges: Exchange[];
  loading: boolean;
  loadError: unknown;
  activeId: string | null;
  setActive: (id: string) => void;
  ask: (query: string, k: number, scope?: ScopedDocument[], domain?: { id: string; name: string } | null) => Promise<void>;
  open: (conversationId: string) => Promise<void>;
  newChat: () => void;
}

const STORAGE_KEY = "smartdocs.ask-conversation.v2";
const Ctx = React.createContext<AskSession | null>(null);

function remembered(): string | null {
  try {
    return window.sessionStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function remember(id: string | null) {
  try {
    if (id) window.sessionStorage.setItem(STORAGE_KEY, id);
    else window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    /* storage unavailable: the conversation is still open in memory */
  }
}

let counter = 0;
const newId = () => `${Date.now().toString(36)}-${(counter++).toString(36)}`;

const FAILED_TURN: Record<string, string> = {
  llm_provider_error: "The language model failed to generate an answer.",
  embedding_provider_error: "The question could not be embedded.",
  vector_index_error: "The vector index could not be queried.",
};

/** A stored turn as an exchange (stored turns carry the same fields as a fresh answer). */
export function turnToExchange(turn: ConversationTurn): Exchange {
  const scope = (turn.document_ids ?? []).map((id) => ({ id, filename: id }));
  return {
    id: turn.query_id ?? newId(),
    query: turn.query,
    k: turn.k,
    scope,
    domain: turn.domain_id ? { id: turn.domain_id, name: "selected area" } : null,
    askedAt: turn.asked_at,
    answeredAt: turn.asked_at,
    status: turn.status === "ok" ? "done" : "error",
    result: turn.status === "ok" ? turn : undefined,
    error: turn.status === "ok" ? undefined : {
      status: 0, code: turn.error_code ?? "error",
      detail: FAILED_TURN[turn.error_code ?? ""] ?? "This question could not be answered.",
    },
  };
}

export function AskSessionProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient();
  const [conversationId, setConversationId] = React.useState<string | null>(null);
  const [exchanges, setExchanges] = React.useState<Exchange[]>([]);
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [loadError, setLoadError] = React.useState<unknown>(null);
  // Which conversation answers belong to: a reply that arrives after switching chats is dropped.
  const current = React.useRef<string | null>(null);

  const open = React.useCallback(async (id: string) => {
    current.current = id;
    setConversationId(id);
    remember(id);
    setLoading(true);
    setLoadError(null);
    setExchanges([]);
    try {
      const detail = await api.getConversation(id);
      if (current.current !== id) return;
      const loaded = detail.turns.map(turnToExchange);
      setExchanges(loaded);
      setActiveId(loaded[loaded.length - 1]?.id ?? null);
    } catch (err) {
      if (current.current !== id) return;
      setLoadError(err);
      if (err instanceof ApiError && err.status === 404) remember(null);
    } finally {
      if (current.current === id) setLoading(false);
    }
  }, []);

  const newChat = React.useCallback(() => {
    current.current = null;
    setConversationId(null);
    remember(null);
    setExchanges([]);
    setActiveId(null);
    setLoadError(null);
    setLoading(false);
  }, []);

  // Reopen the conversation this tab had open.
  React.useEffect(() => {
    const id = remembered();
    if (id) void open(id);
  }, [open]);

  const ask = React.useCallback(async (query: string, k: number, scope: ScopedDocument[] = [], domain: { id: string; name: string } | null = null) => {
    const id = newId();
    const startedIn = current.current;
    const pending: Exchange = { id, query, k, scope, domain, askedAt: new Date().toISOString(), status: "pending" };
    setExchanges((prev) => [...prev, pending]);
    setActiveId(id);
    try {
      const result = await api.ask(query, k, scope.map((d) => d.id), domain?.id,
        startedIn ? { conversationId: startedIn } : { newConversation: true });
      if (current.current !== startedIn) return; // the user moved to another conversation meanwhile
      if (!startedIn && result.conversation_id) {
        current.current = result.conversation_id;
        setConversationId(result.conversation_id);
        remember(result.conversation_id);
      }
      setExchanges((prev) => prev.map((e) => (e.id === id ? { ...e, status: "done", result, answeredAt: new Date().toISOString() } : e)));
    } catch (err) {
      if (current.current !== startedIn) return;
      const error = err instanceof ApiError
        ? { status: err.status, code: err.code, detail: err.detail }
        : { status: 0, code: "unknown_error", detail: "Unexpected error while asking the question." };
      setExchanges((prev) => prev.map((e) => (e.id === id ? { ...e, status: "error", error, answeredAt: new Date().toISOString() } : e)));
    } finally {
      void queryClient.invalidateQueries({ queryKey: qk.conversations });
    }
  }, [queryClient]);

  const value = React.useMemo<AskSession>(() => ({
    conversationId, exchanges, loading, loadError, activeId, setActive: setActiveId, ask, open, newChat,
  }), [conversationId, exchanges, loading, loadError, activeId, ask, open, newChat]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAskSession() {
  const ctx = React.useContext(Ctx);
  if (!ctx) throw new Error("useAskSession must be used inside AskSessionProvider");
  return ctx;
}
