/** The user's chat conversations: open, start, rename and delete. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, MessageSquarePlus, MessagesSquare, Pencil, Trash2, X } from "lucide-react";
import * as React from "react";
import { toast } from "sonner";

import { ApiErrorText, ErrorState } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogTitle,
} from "@/components/ui/overlays";
import { Card, Input, Skeleton } from "@/components/ui/primitives";
import { api, qk } from "@/lib/api/endpoints";
import type { ConversationOut } from "@/lib/api/types";
import { formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

import { useAskSession } from "./session";

export function ConversationList({ className }: { className?: string }) {
  const session = useAskSession();
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: qk.conversations, queryFn: ({ signal }) => api.listConversations(signal) });
  const [editing, setEditing] = React.useState<string | null>(null);
  const [deleting, setDeleting] = React.useState<ConversationOut | null>(null);
  const busy = session.exchanges.some((e) => e.status === "pending");

  const rename = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) => api.renameConversation(id, title),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: qk.conversations }),
    onError: (err) => toast.error("Couldn't rename the conversation", { description: <ApiErrorText error={err} /> }),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteConversation(id),
    onSuccess: (_, id) => {
      if (session.conversationId === id) session.newChat();
      setDeleting(null);
      void queryClient.invalidateQueries({ queryKey: qk.conversations });
    },
    onError: (err) => toast.error("Couldn't delete the conversation", { description: <ApiErrorText error={err} /> }),
  });

  const conversations = list.data?.conversations ?? [];
  return (
    <Card className={cn("flex flex-col overflow-hidden", className)}>
      <div className="px-2 pt-2 pb-1">
        <Button variant="outline" className="w-full justify-start" onClick={session.newChat} disabled={busy || session.exchanges.length === 0}>
          <MessageSquarePlus /> New chat
        </Button>
        <h2 className="mt-3 flex items-center gap-2 px-2 text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">
          <MessagesSquare className="size-3.5" /> Chats
        </h2>
      </div>
      {list.isError ? <ErrorState compact error={list.error} onRetry={() => list.refetch()} /> : !list.data ? (
        <div className="space-y-2 px-4 pb-4"><Skeleton className="h-9" /><Skeleton className="h-9" /></div>
      ) : conversations.length === 0 ? (
        <p className="px-4 pb-4 text-[12.5px] text-ink-muted">No conversations yet. Your questions and their follow-ups are saved here.</p>
      ) : (
        <ul aria-label="Conversations" className="min-h-0 flex-1 overflow-y-auto px-2 pb-2 scrollbar-thin">
          {conversations.map((c) => (
            <li key={c.id} className="group">
              {editing === c.id ? (
                <RenameForm
                  initial={c.title}
                  onCancel={() => setEditing(null)}
                  onSave={(title) => { rename.mutate({ id: c.id, title }); setEditing(null); }}
                />
              ) : (
                <div className={cn("flex items-center rounded-lg", c.id === session.conversationId ? "bg-brand-softer" : "hover:bg-subtle")}>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => c.id !== session.conversationId && void session.open(c.id)}
                    aria-current={c.id === session.conversationId ? "true" : undefined}
                    className="min-w-0 flex-1 px-3 py-2 text-left disabled:cursor-not-allowed"
                  >
                    <span className="line-clamp-2 text-[12.5px] text-ink">{c.title}</span>
                    <span className="text-[11px] text-ink-muted">{c.turn_count} {c.turn_count === 1 ? "question" : "questions"} · {formatRelative(c.updated_at)}</span>
                  </button>
                  <div className="flex shrink-0 pr-1 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                    <Button variant="ghost" size="icon-sm" aria-label={`Rename ${c.title}`} onClick={() => setEditing(c.id)}><Pencil /></Button>
                    <Button variant="ghost" size="icon-sm" aria-label={`Delete ${c.title}`} onClick={() => setDeleting(c)}><Trash2 /></Button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <AlertDialog open={deleting !== null} onOpenChange={(o) => !o && !remove.isPending && setDeleting(null)}>
        <AlertDialogContent>
          <div className="px-6 pt-5 pb-4">
            <AlertDialogTitle>Delete this conversation?</AlertDialogTitle>
            <AlertDialogDescription className="mt-2">
              “{deleting?.title}” and its {deleting?.turn_count ?? 0} questions and answers are removed, including from your query history. Documents are not affected.
            </AlertDialogDescription>
          </div>
          <div className="flex justify-end gap-2 border-t border-border bg-subtle/60 px-6 py-3.5">
            <AlertDialogCancel disabled={remove.isPending}>Cancel</AlertDialogCancel>
            <Button variant="destructive" disabled={remove.isPending} onClick={() => deleting && remove.mutate(deleting.id)}>Delete</Button>
          </div>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}

function RenameForm({ initial, onSave, onCancel }: { initial: string; onSave: (title: string) => void; onCancel: () => void }) {
  const [title, setTitle] = React.useState(initial);
  return (
    <form
      className="flex items-center gap-1 px-2 py-1.5"
      onSubmit={(e) => { e.preventDefault(); if (title.trim()) onSave(title.trim()); }}
    >
      <Input autoFocus aria-label="Conversation title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)}
        onKeyDown={(e) => e.key === "Escape" && onCancel()} className="h-8 text-[12.5px]" />
      <Button type="submit" variant="ghost" size="icon-sm" aria-label="Save title" disabled={!title.trim()}><Check /></Button>
      <Button type="button" variant="ghost" size="icon-sm" aria-label="Cancel rename" onClick={onCancel}><X /></Button>
    </form>
  );
}
