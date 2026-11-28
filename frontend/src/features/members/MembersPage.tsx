import { Check, KeyRound, MoreHorizontal, Pencil, Plus, ShieldCheck, Trash2, UserPlus, UserX, Users, X } from "lucide-react";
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
import type { MemberOut, Role } from "@/lib/api/types";
import { useAdminMutation, useMembers, useSession } from "@/lib/hooks";
import { ROLE_LABEL } from "../auth/UserMenu";
import { ConfirmDeleteDialog, DialogError, FormField } from "../taxonomy/shared";

const ROLES: { value: Role; label: string; description: string }[] = [
  { value: "member", label: "Member", description: "Asks questions over the documents they may read." },
  { value: "knowledge_manager", label: "Knowledge manager", description: "Manages documents, ingestion and classification." },
  { value: "tenant_admin", label: "Tenant admin", description: "Everything, including members, access and taxonomy." },
];

export function MembersPage() {
  const members = useMembers();
  const session = useSession();
  const [adding, setAdding] = React.useState(false);
  const [editing, setEditing] = React.useState<MemberOut | null>(null);
  const [resetting, setResetting] = React.useState<MemberOut | null>(null);
  const [removing, setRemoving] = React.useState<MemberOut | null>(null);
  const remove = useAdminMutation((id: string) => api.removeMember(id));
  const update = useAdminMutation(({ id, status }: { id: string; status: "active" | "disabled" }) => api.updateMember(id, { status }));
  const requests = (members.data?.members ?? []).filter((m) => m.status === "pending");
  const people = (members.data?.members ?? []).filter((m) => m.status !== "pending");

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
        description="Who can sign in to this workspace, their role, and which documents they may read."
        actions={<Button onClick={() => setAdding(true)}><Plus /> Add member</Button>}
      />
      {requests.length > 0 && <AccessRequests requests={requests} />}
      <Card className="overflow-hidden">
        {members.isError ? (
          <ErrorState error={members.error} onRetry={() => members.refetch()} />
        ) : !members.data ? (
          <div className="space-y-2 p-5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-12" />)}</div>
        ) : people.length === 0 ? (
          <EmptyState icon={<Users />} title="No members" />
        ) : (
          <Table aria-label="Members">
            <TableHeader>
              <TableRow>
                <TableHead>Member</TableHead>
                <TableHead>Role</TableHead>
                <TableHead className="hidden md:table-cell">Document access</TableHead>
                <TableHead className="hidden lg:table-cell">Last sign-in</TableHead>
                <TableHead className="w-12"><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {people.map((m) => (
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
        Access rule: everyone sees the documents they uploaded. Members with “access to all documents” see every other document
        unless a tenant admin denied it; everyone else sees a document only when an admin shares it from the document’s Access
        tab. Knowledge domains classify documents and never grant or remove access. Only the uploader or a tenant admin can
        reindex or delete a document.
      </p>
      {adding && <AddMemberDialog onClose={() => setAdding(false)} />}
      {editing && <EditMemberDialog key={editing.membership_id} member={editing} onClose={() => setEditing(null)} />}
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

/** People who asked for an account on the sign-in page; they cannot sign in until approved. */
function AccessRequests({ requests }: { requests: MemberOut[] }) {
  const [roles, setRoles] = React.useState<Record<string, Role>>({});
  const approve = useAdminMutation(({ id, role }: { id: string; role: Role }) => api.approveMember(id, role));
  const reject = useAdminMutation((id: string) => api.rejectMember(id));
  const busy = approve.isPending || reject.isPending;
  return (
    <Card className="mb-6 overflow-hidden border-warn/40">
      <div className="flex items-center gap-2 border-b border-border bg-warn-soft/60 px-5 py-3">
        <UserPlus className="size-4 text-warn-ink" />
        <h2 className="text-[13.5px] font-semibold text-ink">Access requests</h2>
        <Badge size="sm" variant="muted">{requests.length}</Badge>
        <span className="ml-auto text-[12px] text-ink-muted">Requested on the sign-in page. They cannot sign in until you approve.</span>
      </div>
      <ul className="divide-y divide-border" aria-label="Access requests">
        {requests.map((m) => {
          const role = roles[m.membership_id] ?? "member";
          return (
            <li key={m.membership_id} className="flex flex-wrap items-center gap-3 px-5 py-3">
              <div className="min-w-0 flex-1">
                <div className="font-medium text-ink">{m.display_name}</div>
                <div className="text-[12px] text-ink-muted">{m.email} · requested <Timestamp value={m.created_at} /></div>
              </div>
              <Select
                ariaLabel={`Role for ${m.display_name}`}
                prefix="Role"
                value={role}
                onValueChange={(v) => setRoles((r) => ({ ...r, [m.membership_id]: v as Role }))}
                options={ROLES.map((r) => ({ value: r.value, label: r.label }))}
                className="h-8 w-[13.5rem]"
                disabled={busy}
              />
              <Button size="sm" disabled={busy} onClick={async () => {
                try {
                  await approve.mutateAsync({ id: m.membership_id, role });
                  toast.success(`${m.display_name} approved as ${ROLE_LABEL[role]}`);
                } catch (err) {
                  toast.error(`Couldn't approve ${m.display_name}`, { description: <ApiErrorText error={err} /> });
                }
              }}><Check /> Approve</Button>
              <Button size="sm" variant="destructive-outline" disabled={busy} onClick={async () => {
                try {
                  await reject.mutateAsync(m.membership_id);
                  toast.success(`Request from ${m.email} rejected`);
                } catch (err) {
                  toast.error(`Couldn't reject ${m.display_name}`, { description: <ApiErrorText error={err} /> });
                }
              }}><X /> Reject</Button>
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

function AccessSummary({ member }: { member: MemberOut }) {
  if (member.role === "tenant_admin") return <span className="text-[12.5px] text-ink-secondary">Every document</span>;
  if (member.all_domains) return <span className="text-[12.5px] text-ink-secondary">All documents (except denied)</span>;
  return <span className="text-[12.5px] text-ink-secondary">Own uploads and shared documents</span>;
}

/** The one explicit, member-wide grant. Knowledge domains play no part in access. */
function AccessFields({ role, allDomains, setAllDomains }: {
  role: Role;
  allDomains: boolean;
  setAllDomains: (v: boolean) => void;
}) {
  if (role === "tenant_admin") return <p className="text-[12.5px] text-ink-muted">Tenant admins can read every document in the workspace.</p>;
  return (
    <label className="flex items-start gap-2 text-[13px] text-ink">
      <input type="checkbox" checked={allDomains} onChange={(e) => setAllDomains(e.target.checked)} className="mt-0.5 size-4 accent-[var(--color-brand)]" />
      <span>
        Access to all documents
        <span className="block text-[12px] text-ink-muted">
          Reads every document except ones explicitly denied to them. Without it they see their own uploads plus documents an admin shares with them.
        </span>
      </span>
    </label>
  );
}

function AddMemberDialog({ onClose }: { onClose: () => void }) {
  const [email, setEmail] = React.useState("");
  const [name, setName] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [role, setRole] = React.useState<Role>("member");
  const [allDomains, setAllDomains] = React.useState(false);
  const [error, setError] = React.useState<unknown>(null);
  const save = useAdminMutation(() =>
    api.addMember({ email: email.trim(), display_name: name.trim() || null, role, password: password || null, all_domains: allDomains }));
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
              <p className="mb-2 text-[12.5px] font-medium text-ink-secondary">Document access</p>
              <AccessFields role={role} allDomains={allDomains} setAllDomains={setAllDomains} />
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

function EditMemberDialog({ member, onClose }: { member: MemberOut; onClose: () => void }) {
  const [role, setRole] = React.useState<Role>(member.role);
  const [allDomains, setAllDomains] = React.useState(member.all_domains);
  const [error, setError] = React.useState<unknown>(null);
  const save = useAdminMutation(() => api.updateMember(member.membership_id, { role, all_domains: allDomains }));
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
              <p className="mb-2 text-[12.5px] font-medium text-ink-secondary">Document access</p>
              <AccessFields role={role} allDomains={allDomains} setAllDomains={setAllDomains} />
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
