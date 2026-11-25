/** Tenant admins: who can read this document, why, and per-member allow / deny overrides. */
import { ShieldCheck } from "lucide-react";
import * as React from "react";
import { toast } from "sonner";

import { ApiErrorText, Banner, EmptyState, ErrorState, SectionCard } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/overlays";
import { Badge, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api/endpoints";
import type { DocumentAccessEntry } from "@/lib/api/types";
import { useAdminMutation, useDocumentAccess } from "@/lib/hooks";
import { ROLE_LABEL } from "../auth/UserMenu";

const REASON: Record<DocumentAccessEntry["reason"], string> = {
  tenant_admin: "Tenant admin",
  all_domains: "Has all knowledge domains",
  allowed_override: "Allowed on this document",
  denied_override: "Denied on this document",
  domains: "Granted every domain of this document",
  missing_domains: "Missing domain access",
  unclassified: "Document is unclassified",
  owner: "Uploaded this document",
  not_owner: "Not their upload",
};

type Override = "none" | "allow" | "deny";

export function AccessPanel({ documentId }: { documentId: string }) {
  const access = useDocumentAccess(documentId);
  const [draft, setDraft] = React.useState<Record<string, Override> | null>(null);
  const save = useAdminMutation((entries: { membership_id: string; effect: "allow" | "deny" }[]) =>
    api.setDocumentAccess(documentId, entries));

  if (access.isError) return <ErrorState error={access.error} onRetry={() => access.refetch()} />;
  if (!access.data) return <Skeleton className="h-64" />;
  const saved: Record<string, Override> = Object.fromEntries(access.data.members.map((m) => [m.membership_id, m.override ?? "none"]));
  const current = draft ?? saved;
  const dirty = access.data.members.some((m) => current[m.membership_id] !== saved[m.membership_id]);

  const submit = async () => {
    const entries = Object.entries(current).filter(([, e]) => e !== "none")
      .map(([membership_id, effect]) => ({ membership_id, effect: effect as "allow" | "deny" }));
    try {
      await save.mutateAsync(entries);
      setDraft(null);
      toast.success("Document access updated");
    } catch (err) {
      toast.error("Couldn't update access", { description: <ApiErrorText error={err} /> });
    }
  };

  return (
    <SectionCard
      title="Who can read this document"
      description={access.data.policy}
      actions={dirty ? (
        <>
          <Button variant="outline" size="sm" onClick={() => setDraft(null)} disabled={save.isPending}>Reset</Button>
          <Button size="sm" onClick={submit} disabled={save.isPending}>Save overrides</Button>
        </>
      ) : undefined}
      flush
    >
      {access.data.members.length === 0 ? (
        <EmptyState compact icon={<ShieldCheck />} title="No members" />
      ) : (
        <>
          <Banner tone="info" className="mx-5 mb-4">Overrides apply to one member and this document only. “Deny” always wins, except for tenant admins.</Banner>
          <Table aria-label="Document access">
            <TableHeader>
              <TableRow>
                <TableHead>Member</TableHead>
                <TableHead>Access</TableHead>
                <TableHead className="w-44">Override</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {access.data.members.map((m) => (
                <TableRow key={m.membership_id}>
                  <TableCell>
                    <div className="font-medium text-ink">{m.display_name}</div>
                    <div className="text-[12px] text-ink-muted">{m.email} · {ROLE_LABEL[m.role]}{m.status === "disabled" ? " · disabled" : ""}</div>
                  </TableCell>
                  <TableCell>
                    <Badge size="sm" variant={m.can_read ? "brand" : "muted"}>{m.can_read ? "Can read" : "No access"}</Badge>
                    <div className="mt-1 text-[12px] text-ink-muted">
                      {REASON[m.reason]}
                      {m.missing_domains.length > 0 && `: ${m.missing_domains.map((d) => d.name).join(", ")}`}
                    </div>
                  </TableCell>
                  <TableCell>
                    {m.role === "tenant_admin" ? (
                      <span className="text-[12px] text-ink-faint">Not applicable</span>
                    ) : (
                      <Select
                        ariaLabel={`Override for ${m.display_name}`}
                        value={current[m.membership_id]}
                        onValueChange={(v) => setDraft({ ...current, [m.membership_id]: v as Override })}
                        options={[{ value: "none", label: "No override" }, { value: "allow", label: "Allow" }, { value: "deny", label: "Deny" }]}
                        className="h-8 w-full"
                      />
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      )}
    </SectionCard>
  );
}
