/**
 * Activity (workspace admins): what each member did - questions, sign-ins, uploads, document and
 * admin changes - from records SmartDocs already keeps. Viewing a member's activity is audited.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import {
  FileText, KeyRound, LogIn, LogOut, MessageSquareText, ShieldCheck, Upload, UserPlus, type LucideIcon,
} from "lucide-react";
import * as React from "react";
import { Link, useSearchParams } from "react-router";

import { Banner, EmptyState, ErrorState, PageHeader, Timestamp } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/overlays";
import { Badge, Card, Skeleton } from "@/components/ui/primitives";
import { api } from "@/lib/api/endpoints";
import type { ActivityEvent, ActivityKind, ActivityMember } from "@/lib/api/types";
import { formatNumber, formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";
import { ROLE_LABEL } from "../auth/UserMenu";

const KIND: Record<ActivityKind, { label: string; icon: LucideIcon; tone: string }> = {
  question: { label: "Question", icon: MessageSquareText, tone: "bg-brand-soft text-brand" },
  sign_in: { label: "Sign-in", icon: LogIn, tone: "bg-info-soft text-info-ink" },
  sign_out: { label: "Sign-out", icon: LogOut, tone: "bg-neutral-soft text-neutral-ink" },
  upload: { label: "Upload", icon: Upload, tone: "bg-good-soft text-good-ink" },
  document: { label: "Document", icon: FileText, tone: "bg-warn-soft text-warn-ink" },
  admin: { label: "Admin", icon: ShieldCheck, tone: "bg-bad-soft text-bad-ink" },
  access: { label: "Access request", icon: UserPlus, tone: "bg-neutral-soft text-neutral-ink" },
};
const FILTERS: { value: string; label: string; kinds?: ActivityKind[] }[] = [
  { value: "all", label: "Everything" },
  { value: "questions", label: "Questions", kinds: ["question"] },
  { value: "access", label: "Sign-ins", kinds: ["sign_in", "sign_out", "access"] },
  { value: "documents", label: "Uploads and documents", kinds: ["upload", "document"] },
  { value: "admin", label: "Admin changes", kinds: ["admin"] },
];

export function ActivityPage() {
  const [params, setParams] = useSearchParams();
  const [days, setDays] = React.useState(30);
  const members = useQuery({ queryKey: ["activity", days], queryFn: ({ signal }) => api.activityMembers(days, signal) });
  const list = members.data?.members ?? [];
  const selectedId = params.get("user") ?? list[0]?.user_id ?? null;
  const selected = list.find((m) => m.user_id === selectedId) ?? null;

  return (
    <>
      <PageHeader
        title="Activity"
        description="What each member of this workspace did: questions, sign-ins, uploads, and document and admin changes."
        actions={
          <Select ariaLabel="Period" prefix="Last" value={String(days)} onValueChange={(v) => setDays(Number(v))}
            options={[{ value: "7", label: "7 days" }, { value: "30", label: "30 days" }, { value: "90", label: "90 days" }]} />
        }
      />
      <Banner tone="info" className="mb-6" icon={<KeyRound />} title="Visible to workspace admins only">
        Members are told on the Ask page that their questions are visible to admins. Passwords, session tokens and document text are never shown,
        and opening a member's activity is itself recorded in the audit log.
      </Banner>
      {members.isError ? <ErrorState error={members.error} onRetry={() => members.refetch()} /> : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
          <Card className="self-start overflow-hidden">
            <div className="border-b border-border px-4 py-3 text-[12px] text-ink-muted">
              {members.data ? `${formatNumber(list.length)} members · counts for the last ${days} days` : "Loading members…"}
            </div>
            {!members.data ? <div className="space-y-2 p-4"><Skeleton className="h-14" /><Skeleton className="h-14" /></div> : (
              <ul aria-label="Members" className="max-h-[70vh] divide-y divide-border overflow-y-auto scrollbar-thin">
                {list.map((m) => (
                  <li key={m.user_id}>
                    <button type="button" onClick={() => setParams({ user: m.user_id }, { replace: true })}
                      aria-current={m.user_id === selectedId ? "true" : undefined}
                      className={cn("w-full px-4 py-3 text-left transition-colors", m.user_id === selectedId ? "bg-brand-softer" : "hover:bg-subtle")}>
                      <div className="flex items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-ink">{m.display_name}</span>
                        {m.status !== "active" && <Badge size="sm" variant="muted">{m.status === "pending" ? "Pending" : "Disabled"}</Badge>}
                      </div>
                      <div className="truncate text-[12px] text-ink-muted">{m.email} · {ROLE_LABEL[m.role]}</div>
                      <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11.5px] text-ink-muted">
                        <span>{formatNumber(m.questions)} questions</span>
                        <span>{formatNumber(m.uploads)} uploads</span>
                        <span>{formatNumber(m.sign_ins)} sign-ins</span>
                        <span className="ml-auto">
                          {m.status === "pending" ? "awaiting approval" : m.last_active_at ? `active ${formatRelative(m.last_active_at)}` : "never active"}
                        </span>
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          {selected ? <Timeline key={selected.user_id} member={selected} /> : members.data && (
            <EmptyState icon={<MessageSquareText />} title="No members" description="Members appear here once they have an account in this workspace." />
          )}
        </div>
      )}
    </>
  );
}

function Timeline({ member }: { member: ActivityMember }) {
  const [filter, setFilter] = React.useState("all");
  const kinds = FILTERS.find((f) => f.value === filter)?.kinds;
  const timeline = useInfiniteQuery({
    queryKey: ["activity-timeline", member.user_id, filter],
    queryFn: ({ pageParam, signal }) => api.activityTimeline(member.user_id, { before: pageParam, kinds }, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_before ?? undefined,
  });
  const events = timeline.data?.pages.flatMap((p) => p.events) ?? [];
  const byDay = groupByDay(events);

  return (
    <Card className="min-w-0 overflow-hidden">
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-4">
        <div className="min-w-0 flex-1">
          <h2 className="text-[15px] font-semibold text-ink">{member.display_name}</h2>
          <p className="text-[12.5px] text-ink-muted">{member.email} · {ROLE_LABEL[member.role]}
            {member.failed_questions > 0 && <> · {formatNumber(member.failed_questions)} questions failed</>}
            {member.document_changes > 0 && <> · {formatNumber(member.document_changes)} document changes</>}
          </p>
        </div>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Show">
          {FILTERS.map((f) => (
            <Button key={f.value} size="sm" variant={filter === f.value ? "secondary" : "ghost"} aria-pressed={filter === f.value}
              onClick={() => setFilter(f.value)}>{f.label}</Button>
          ))}
        </div>
      </div>
      {timeline.isError ? <ErrorState compact error={timeline.error} onRetry={() => timeline.refetch()} /> : !timeline.data ? (
        <div className="space-y-3 p-5"><Skeleton className="h-10" /><Skeleton className="h-10" /><Skeleton className="h-10" /></div>
      ) : events.length === 0 ? (
        <EmptyState compact icon={<MessageSquareText />} title="Nothing recorded" description="No activity of this kind for this member." />
      ) : (
        <div className="px-5 py-4">
          {byDay.map(([day, items]) => (
            <section key={day} className="mb-5 last:mb-0">
              <h3 className="mb-2 text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">{day}</h3>
              <ol className="space-y-1">
                {items.map((e, i) => <EventRow key={`${e.at}-${i}`} event={e} />)}
              </ol>
            </section>
          ))}
          {timeline.hasNextPage && (
            <Button variant="outline" size="sm" className="mt-2" disabled={timeline.isFetchingNextPage} onClick={() => timeline.fetchNextPage()}>
              {timeline.isFetchingNextPage ? "Loading…" : "Load older activity"}
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}

function EventRow({ event }: { event: ActivityEvent }) {
  const k = KIND[event.kind];
  return (
    <li className="flex items-start gap-3 rounded-lg px-2 py-2 hover:bg-subtle/60">
      <span className={cn("mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full", k.tone)} title={k.label}>
        <k.icon className="size-3.5" aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <p className={cn("text-[13.5px] break-words text-ink", event.kind === "question" && "font-medium")}>
          <span className="sr-only">{k.label}: </span>
          {event.document_id ? <Link to={`/documents/${event.document_id}`} className="hover:text-brand hover:underline">{event.title}</Link> : event.title}
        </p>
        {event.detail && (
          <p className={cn("text-[12px]", event.status === "error" ? "text-bad-ink" : "text-ink-muted")}>{event.detail}</p>
        )}
      </div>
      <Timestamp value={event.at} mode="absolute" className="shrink-0 text-[11.5px] text-ink-faint" />
    </li>
  );
}

function groupByDay(events: ActivityEvent[]): [string, ActivityEvent[]][] {
  const out = new Map<string, ActivityEvent[]>();
  for (const e of events) {
    const day = new Date(e.at).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
    out.set(day, [...(out.get(day) ?? []), e]);
  }
  return [...out.entries()];
}
