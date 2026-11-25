import { KeyRound, MoreHorizontal, Pencil, Plus, ShieldCheck, Trash2, UserX, Users } from "lucide-react";
import * as React from "react";
import { toast } from "sonner";

import { ApiErrorText, EmptyState, ErrorState, PageHeader, Timestamp } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DropdownMenu,
  DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, Select,
} from "@/components/ui/overlays";
import { Badge, Card, Input, Skeleton } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api/endpoints";
import type { DomainOut, MemberOut, Role, ScopeIn } from "@/lib/api/types";
import { useAdminMutation, useDomains, useMembers, useSession } from "@/lib/hooks";
import { ROLE_LABEL } from "../auth/UserMenu";
import { ConfirmDeleteDialog, DialogError, FormField } from "../taxonomy/shared";

const ROLES: { value: Role; label: string; description: string }[] = [
  { value: "member", label: "Member", description: "Asks questions over the documents they may read." },
  { value: "knowledge_manager", label: "Knowledge manager", description: "Manages documents, ingestion and classification." },
  { value: "tenant_admin", label: "Tenant admin", description: "Everything, including members, access and taxonomy." },
];

export function MembersPage() {
  const members = useMembers();
  const domains = useDomains();
  const session = useSession();
  const ownerMode = session.data?.document_visibility === "owner";
  const [adding, setAdding] = React.useState(false);
  const [editing, setEditing] = React.useState<MemberOut | null>(null);
  const [resetting, setResetting] = React.useState<MemberOut | null>(null);
  const [removing, setRemoving] = React.useState<MemberOut | null>(null);
  const remove = useAdminMutation((id: string) => api.removeMember(id));
  const update = useAdminMutation(({ id, status }: { id: string; status: "active" | "disabled" }) => api.updateMember(id, { status }));

  const toggle = async (m: MemberOut) => {
    const status = m.status === "active" ? "disabled" : "active";
    try {
      await update.mutateAsync({ id: m.membership_id, status });
      toast.success(`${m.display_name} ${status === "disabled" ? "disabled; their sessions ended" : "re-enabled"}`);
    } catch (err) {
      toast.error(`Couldn't update ${m.display_name}`, { description: <ApiErrorText error={err} /> });
    }
  };

  return (
    <>
      <PageHeader
        title="Members"
        description={ownerMode
          ? "Who can sign in to this workspace and their role. Members see only the documents they upload."
          : "Who can sign in to this workspace, their role, and which knowledge domains they may read."}
        actions={<Button onClick={() => setAdding(true)}><Plus /> Add member</Button>}
      />
      <Card className="overflow-hidden">
        {members.isError ? (
          <ErrorState error={members.error} onRetry={() => members.refetch()} />
        ) : !members.data ? (
          <div className="space-y-2 p-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-12" />)}</div>
        ) : members.data.members.length === 0 ? (
          <EmptyState icon={<Users />} title="No members" />
        ) : (
          <Table aria-label="Members">
            <TableHeader>
              <TableRow>
                <TableHead>Member</TableHead>
                <TableHead>Role</TableHead>
                <TableHead className="hidden md:table-cell">Knowledge access</TableHead>
                <TableHead className="hidden lg:table-cell">Last sign-in</TableHead>
                <TableHead className="w-12"><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {members.data.members.map((m) => (
                <TableRow key={m.membership_id} className={m.status === "disabled" ? "text-ink-muted" : undefined}>
                  <TableCell>
                    <div className="font-medium text-ink">{m.display_name}{m.user_id === session.data?.user.id && <span className="ml-1.5 text-[12px] font-normal text-ink-muted">(you)</span>}</div>
                    <div className="text-[12px] text-ink-muted">{m.email}</div>
                  </TableCell>
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge size="sm" variant={m.role === "tenant_admin" ? "brand" : "outline"}>{ROLE_LABEL[m.role]}</Badge>
                      {m.status === "disabled" && <Badge size="sm" variant="muted">Disabled</Badge>}
                    </div>
                  </TableCell>
                  <TableCell className="hidden md:table-cell"><AccessSummary member={m} /></TableCell>
                  <TableCell className="hidden text-ink-muted lg:table-cell"><Timestamp value={m.last_login_at} /></TableCell>
                  <TableCell>
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${m.display_name}`}><MoreHorizontal /></Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem onSelect={() => setEditing(m)}><Pencil /> Edit role and access…</DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => setResetting(m)}><KeyRound /> Reset password…</DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => toggle(m)}>{m.status === "active" ? <><UserX /> Disable</> : <><ShieldCheck /> Enable</>}</DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem tone="danger" onSelect={() => setRemoving(m)}><Trash2 /> Remove from workspace…</DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Card>
      <p className="mt-3 max-w-3xl text-[12.5px] text-ink-muted">
        {ownerMode ? (
          <>Access rule: everyone except tenant admins sees only the documents they uploaded, plus documents an admin shares with
            them from a document’s Access tab. Only the uploader or a tenant admin can reindex or delete a document. Tenant admins
            see and manage everything.</>
        ) : (
          <>Access rule: a member without “all domains” reads a document only when every knowledge domain it is classified under is
            among their granted domains (or a document-level “allow” is set). A “deny” on a document always wins. Tenant admins read everything.</>
        )}
      </p>
      {adding && <AddMemberDialog domains={domains.data?.domains ?? []} onClose={() => setAdding(false)} />}
      {editing && <EditMemberDialog key={editing.membership_id} member={editing} domains={domains.data?.domains ?? []} onClose={() => setEditing(null)} />}
      {resetting && <ResetPasswordDialog member={resetting} onClose={() => setResetting(null)} />}
      <ConfirmDeleteDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={`Remove ${removing?.display_name ?? "member"}?`}
        description="They lose access to this workspace immediately and their sessions here end. Their account and other workspaces are not affected."
        onConfirm={async () => {
          await remove.mutateAsync(removing!.membership_id);
          toast.success(`Removed ${removing!.display_name}`);
        }}
      />
    </>
  );
}

function AccessSummary({ member }: { member: MemberOut }) {
  const ownerMode = useSession().data?.document_visibility === "owner";
  if (ownerMode) {
    return <span className="text-[12.5px] text-ink-secondary">{member.role === "tenant_admin" ? "Every document" : "Own uploads and shared documents"}</span>;
  }
  if (member.role === "tenant_admin" || member.all_domains) return <span className="text-[12.5px] text-ink-secondary">All knowledge domains</span>;
  if (member.scopes.length === 0) return <span className="text-[12.5px] text-warn-ink">No domains: only explicitly shared documents</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {member.scopes.map((s) => (
        <Badge key={s.domain_id} size="sm" variant="outline" title={s.path.join(" › ")}>
          {s.name}{s.include_subdomains ? "" : " (only)"}
        </Badge>
      ))}
    </span>
  );
}

/** Domain grants: a checkbox tree; each granted domain can include or exclude its subdomains. */
function ScopeEditor({ domains, value, onChange, disabled }: {
  domains: DomainOut[];
  value: ScopeIn[];
  onChange: (scopes: ScopeIn[]) => void;
  disabled?: boolean;
}) {
  const granted = new Map(value.map((s) => [s.domain_id, s.include_subdomains ?? true]));
  // Covered through a granted ancestor that includes its subdomains.
  const covered = new Set(domains.filter((d) => [...granted].some(([id, deep]) => deep && isAncestor(domains, id, d.id))).map((d) => d.id));
  const set = (id: string, on: boolean, deep = true) => {
    const next = new Map(granted);
    if (on) next.set(id, deep); else next.delete(id);
    onChange([...next].map(([domain_id, include_subdomains]) => ({ domain_id, include_subdomains })));
  };
  if (domains.length === 0) return <p className="text-[12.5px] text-ink-muted">No knowledge domains are configured yet.</p>;
  return (
    <ul aria-label="Domain access" className="max-h-72 divide-y divide-border overflow-y-auto rounded-lg border border-border scrollbar-thin">
      {domains.map((d) => {
        const direct = granted.has(d.id);
        const inherited = !direct && covered.has(d.id);
        return (
          <li key={d.id} className="flex items-center gap-3 py-2 pr-3" style={{ paddingLeft: `${12 + (d.depth - 1) * 20}px` }}>
            <input
              type="checkbox"
              aria-label={d.name}
              checked={direct || inherited}
              disabled={disabled || inherited}
              onChange={(e) => set(d.id, e.target.checked)}
              className="size-4 shrink-0 accent-[var(--color-brand)]"
            />
            <span className={d.depth === 1 ? "flex-1 text-[13px] font-medium text-ink" : "flex-1 text-[13px] text-ink-secondary"}>
              {d.name}{inherited && <span className="ml-2 text-[11.5px] text-ink-faint">via parent</span>}
            </span>
            {direct && d.subdomain_count > 0 && (
              <label className="flex items-center gap-1.5 text-[12px] text-ink-muted">
                <input type="checkbox" checked={granted.get(d.id)} disabled={disabled} onChange={(e) => set(d.id, true, e.target.checked)} className="size-3.5 accent-[var(--color-brand)]" />
                incl. subdomains
              </label>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function isAncestor(domains: DomainOut[], ancestorId: string, id: string): boolean {
  let current = domains.find((d) => d.id === id);
  while (current?.parent_id) {
    if (current.parent_id === ancestorId) return true;
    current = domains.find((d) => d.id === current!.parent_id);
  }
  return false;
}

function AccessFields({ role, allDomains, setAllDomains, scopes, setScopes, domains }: {
  role: Role;
  allDomains: boolean;
  setAllDomains: (v: boolean) => void;
  scopes: ScopeIn[];
  setScopes: (s: ScopeIn[]) => void;
  domains: DomainOut[];
}) {
  const ownerMode = useSession().data?.document_visibility === "owner";
  if (role === "tenant_admin") return <p className="text-[12.5px] text-ink-muted">Tenant admins can read every document in the workspace.</p>;
  if (ownerMode) {
    return <p className="text-[12.5px] text-ink-muted">They will see the documents they upload, plus any an admin shares with them.</p>;
  }
  return (
    <div className="space-y-3">
      <label className="flex items-start gap-2 text-[13px] text-ink">
        <input type="checkbox" checked={allDomains} onChange={(e) => setAllDomains(e.target.checked)} className="mt-0.5 size-4 accent-[var(--color-brand)]" />
        <span>All knowledge domains<span className="block text-[12px] text-ink-muted">Reads every document except ones explicitly denied to them.</span></span>
      </label>
      {!allDomains && <ScopeEditor domains={domains} value={scopes} onChange={setScopes} />}
    </div>
  );
}

function AddMemberDialog({ domains, onClose }: { domains: DomainOut[]; onClose: () => void }) {
  const [email, setEmail] = React.useState("");
  const [name, setName] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [role, setRole] = React.useState<Role>("member");
  const [allDomains, setAllDomains] = React.useState(false);
  const [scopes, setScopes] = React.useState<ScopeIn[]>([]);
  const [error, setError] = React.useState<unknown>(null);
  const save = useAdminMutation(async () => {
    const member = await api.addMember({ email: email.trim(), display_name: name.trim() || null, role, password: password || null, all_domains: allDomains });
    if (role !== "tenant_admin" && !allDomains && scopes.length) await api.setMemberScopes(member.membership_id, scopes);
    return member;
  });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const m = await save.mutateAsync(undefined);
      toast.success(`Added ${m.display_name}`);
      onClose();
    } catch (err) {
      setError(err);
    }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent className="max-w-xl">
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>Add a member</DialogTitle>
            <DialogDescription>New accounts need an initial password; share it with the person, who can change it after signing in. For an existing account, leave the password empty.</DialogDescription>
          </DialogHeader>
          <div className="grid max-h-[62dvh] gap-4 overflow-y-auto px-6 py-5 sm:grid-cols-2">
            <FormField label="E-mail" htmlFor="m-email"><Input id="m-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus /></FormField>
            <FormField label="Name" htmlFor="m-name"><Input id="m-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} /></FormField>
            <FormField label="Initial password" htmlFor="m-password" hint="At least 10 characters.">
              <Input id="m-password" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </FormField>
            <FormField label="Role" hint={ROLES.find((r) => r.value === role)?.description}>
              <Select ariaLabel="Role" value={role} onValueChange={(v) => setRole(v as Role)} options={ROLES.map((r) => ({ value: r.value, label: r.label }))} className="w-full" />
            </FormField>
            <div className="sm:col-span-2">
              <p className="mb-2 text-[12.5px] font-medium text-ink-secondary">Knowledge access</p>
              <AccessFields role={role} allDomains={allDomains} setAllDomains={setAllDomains} scopes={scopes} setScopes={setScopes} domains={domains} />
            </div>
            {error != null && <div className="sm:col-span-2"><DialogError error={error} /></div>}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>Cancel</Button>
            <Button type="submit" disabled={save.isPending || !email.trim()}>Add member</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function EditMemberDialog({ member, domains, onClose }: { member: MemberOut; domains: DomainOut[]; onClose: () => void }) {
  const [role, setRole] = React.useState<Role>(member.role);
  const [allDomains, setAllDomains] = React.useState(member.all_domains);
  const [scopes, setScopes] = React.useState<ScopeIn[]>(member.scopes.map((s) => ({ domain_id: s.domain_id, include_subdomains: s.include_subdomains })));
  const [error, setError] = React.useState<unknown>(null);
  const save = useAdminMutation(async () => {
    await api.updateMember(member.membership_id, { role, all_domains: allDomains });
    return api.setMemberScopes(member.membership_id, role === "tenant_admin" || allDomains ? [] : scopes);
  });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await save.mutateAsync(undefined);
      toast.success(`Saved ${member.display_name}`);
      onClose();
    } catch (err) {
      setError(err);
    }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent className="max-w-xl">
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{member.display_name}</DialogTitle>
            <DialogDescription>{member.email}</DialogDescription>
          </DialogHeader>
          <div className="max-h-[62dvh] space-y-4 overflow-y-auto px-6 py-5">
            <FormField label="Role" hint={ROLES.find((r) => r.value === role)?.description}>
              <Select ariaLabel="Role" value={role} onValueChange={(v) => setRole(v as Role)} options={ROLES.map((r) => ({ value: r.value, label: r.label }))} className="w-full" />
            </FormField>
            <div>
              <p className="mb-2 text-[12.5px] font-medium text-ink-secondary">Knowledge access</p>
              <AccessFields role={role} allDomains={allDomains} setAllDomains={setAllDomains} scopes={scopes} setScopes={setScopes} domains={domains} />
            </div>
            <DialogError error={error} />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>Cancel</Button>
            <Button type="submit" disabled={save.isPending}>Save changes</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ResetPasswordDialog({ member, onClose }: { member: MemberOut; onClose: () => void }) {
  const [password, setPassword] = React.useState("");
  const [error, setError] = React.useState<unknown>(null);
  const save = useAdminMutation(() => api.resetMemberPassword(member.membership_id, password));
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await save.mutateAsync(undefined);
      toast.success(`Password reset for ${member.display_name}`, { description: "Their sessions were signed out." });
      onClose();
    } catch (err) {
      setError(err);
    }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent>
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>Reset password</DialogTitle>
            <DialogDescription>For {member.email}. Accounts that also belong to other workspaces can only be changed by their owner.</DialogDescription>
          </DialogHeader>
          <div className="space-y-4 px-6 py-5">
            <FormField label="New password" htmlFor="reset-pw" hint="At least 10 characters.">
              <Input id="reset-pw" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required autoFocus />
            </FormField>
            <DialogError error={error} />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>Cancel</Button>
            <Button type="submit" disabled={save.isPending || password.length < 10}>Reset password</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
