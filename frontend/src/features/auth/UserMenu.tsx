/** Top-bar account menu: who is signed in, workspace switching, password change and sign-out. */
import { useQueryClient } from "@tanstack/react-query";
import { Building2, Check, ChevronDown, KeyRound, Loader2, LogOut } from "lucide-react";
import * as React from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";

import { ApiErrorText } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DropdownMenu,
  DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/overlays";
import { Input } from "@/components/ui/primitives";
import { api, qk } from "@/lib/api/endpoints";
import { useSession } from "@/lib/hooks";
import { DialogError, FormField } from "../taxonomy/shared";

export const ROLE_LABEL: Record<string, string> = {
  tenant_admin: "Tenant admin",
  knowledge_manager: "Knowledge manager",
  member: "Member",
};

export function UserMenu() {
  const session = useSession();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [passwordOpen, setPasswordOpen] = React.useState(false);
  const info = session.data;
  if (!info) return null;

  const switchTo = async (tenantId: string) => {
    try {
      const next = await api.switchTenant(tenantId);
      client.clear();
      client.setQueryData(qk.session, next);
      navigate("/", { replace: true });
      toast.success(`Switched to ${next.tenant_name}`);
    } catch (err) {
      toast.error("Couldn't switch workspace", { description: <ApiErrorText error={err} /> });
    }
  };

  const signOut = async () => {
    try {
      await api.logout();
    } catch {
      // Sign out locally even if the server can't be reached; the session expires on its own.
    } finally {
      client.clear();
      navigate("/login", { replace: true });
    }
  };

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            aria-label="Account and workspace"
            className="flex h-9 items-center gap-2.5 rounded-lg border border-border bg-surface px-3 shadow-card transition-colors hover:border-border-strong"
          >
            <span className="hidden text-left leading-tight sm:block">
              <span className="block text-[10.5px] font-medium tracking-wide text-ink-muted uppercase">{info.tenant_name}</span>
              <span className="block max-w-36 truncate text-[12.5px] font-semibold text-ink">{info.user.display_name}</span>
            </span>
            <span className="flex size-6 items-center justify-center rounded-full bg-brand-soft text-[11px] font-semibold text-brand sm:hidden">
              {info.user.display_name.slice(0, 1).toUpperCase()}
            </span>
            <ChevronDown className="size-3.5 text-ink-muted" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-64">
          <div className="px-2 py-2">
            <p className="text-[13px] font-semibold text-ink">{info.user.display_name}</p>
            <p className="truncate text-[12px] text-ink-muted">{info.user.email}</p>
            <p className="mt-1 text-[12px] text-ink-secondary">{ROLE_LABEL[info.role] ?? info.role} · {info.tenant_name}</p>
          </div>
          {info.memberships.length > 1 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>Workspaces</DropdownMenuLabel>
              {info.memberships.map((m) => (
                <DropdownMenuItem key={m.tenant_id} onSelect={() => m.tenant_id !== info.tenant_id && switchTo(m.tenant_id)}>
                  <Building2 />
                  <span className="flex-1">{m.tenant_name}<span className="block text-[11.5px] text-ink-muted">{ROLE_LABEL[m.role]}</span></span>
                  {m.tenant_id === info.tenant_id && <Check className="text-brand" />}
                </DropdownMenuItem>
              ))}
            </>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => setPasswordOpen(true)}><KeyRound /> Change password…</DropdownMenuItem>
          <DropdownMenuItem onSelect={signOut}><LogOut /> Sign out</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {passwordOpen && <ChangePasswordDialog onClose={() => setPasswordOpen(false)} />}
    </>
  );
}

function ChangePasswordDialog({ onClose }: { onClose: () => void }) {
  const [current, setCurrent] = React.useState("");
  const [next, setNext] = React.useState("");
  const [repeat, setRepeat] = React.useState("");
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState<unknown>(null);
  const mismatch = repeat.length > 0 && next !== repeat;
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setPending(true);
    setError(null);
    try {
      await api.changePassword(current, next);
      toast.success("Password changed", { description: "Your other sessions were signed out." });
      onClose();
    } catch (err) {
      setError(err);
    } finally {
      setPending(false);
    }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !pending && onClose()}>
      <DialogContent>
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>Change password</DialogTitle>
            <DialogDescription>At least 10 characters. Other sessions are signed out.</DialogDescription>
          </DialogHeader>
          <div className="space-y-4 px-6 py-5">
            <FormField label="Current password" htmlFor="pw-current">
              <Input id="pw-current" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
            </FormField>
            <FormField label="New password" htmlFor="pw-new">
              <Input id="pw-new" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} required minLength={10} />
            </FormField>
            <FormField label="Repeat new password" htmlFor="pw-repeat" error={mismatch ? "The passwords don't match." : undefined}>
              <Input id="pw-repeat" type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} required />
            </FormField>
            <DialogError error={error} />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>Cancel</Button>
            <Button type="submit" disabled={pending || !current || next.length < 10 || next !== repeat}>
              {pending ? <><Loader2 className="animate-spin" /> Saving…</> : "Change password"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
