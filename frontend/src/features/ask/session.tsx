/**
 * The questions asked in this browser tab. Kept in memory (and mirrored to sessionStorage as a
 * per-viewer convenience) so the Ask workspace survives navigation. Nothing here is sent anywhere
 * or presented as server-side history.
 */
import * as React from "react";

import { ApiError } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import type { AskResponse } from "@/lib/api/types";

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
  exchanges: Exchange[];
  activeId: string | null;
  setActive: (id: string) => void;
  ask: (query: string, k: number, scope?: ScopedDocument[], domain?: { id: string; name: string } | null) => Promise<void>;
  clear: () => void;
}

const STORAGE_KEY = "smartdocs.ask-session.v1";
const MAX_EXCHANGES = 25;
const Ctx = React.createContext<AskSession | null>(null);

function load(): Exchange[] {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as Exchange[]) : [];
    // A request that was in flight when the tab reloaded has no result to show.
    return parsed.filter((e) => e.status !== "pending");
  } catch {
    return [];
  }
}

function save(exchanges: Exchange[]) {
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(exchanges.filter((e) => e.status !== "pending")));
  } catch {
    /* storage unavailable (private mode, quota): the session still works in memory */
  }
}

let counter = 0;
const newId = () => `${Date.now().toString(36)}-${(counter++).toString(36)}`;

export function AskSessionProvider({ children }: { children: React.ReactNode }) {
  const [exchanges, setExchanges] = React.useState<Exchange[]>(load);
  const [activeId, setActiveId] = React.useState<string | null>(() => exchanges[0]?.id ?? null);

  React.useEffect(() => save(exchanges), [exchanges]);

  const ask = React.useCallback(async (query: string, k: number, scope: ScopedDocument[] = [], domain: { id: string; name: string } | null = null) => {
    const id = newId();
    const pending: Exchange = { id, query, k, scope, domain, askedAt: new Date().toISOString(), status: "pending" };
    setExchanges((prev) => [pending, ...prev].slice(0, MAX_EXCHANGES));
    setActiveId(id);
    try {
      const result = await api.ask(query, k, scope.map((d) => d.id), domain?.id);
      setExchanges((prev) => prev.map((e) => (e.id === id ? { ...e, status: "done", result, answeredAt: new Date().toISOString() } : e)));
    } catch (err) {
      const error = err instanceof ApiError
        ? { status: err.status, code: err.code, detail: err.detail }
        : { status: 0, code: "unknown_error", detail: "Unexpected error while asking the question." };
      setExchanges((prev) => prev.map((e) => (e.id === id ? { ...e, status: "error", error, answeredAt: new Date().toISOString() } : e)));
    }
  }, []);

  const value = React.useMemo<AskSession>(() => ({
    exchanges,
    activeId,
    setActive: setActiveId,
    ask,
    clear: () => {
      setExchanges([]);
      setActiveId(null);
    },
  }), [exchanges, activeId, ask]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAskSession() {
  const ctx = React.useContext(Ctx);
  if (!ctx) throw new Error("useAskSession must be used inside AskSessionProvider");
  return ctx;
}
