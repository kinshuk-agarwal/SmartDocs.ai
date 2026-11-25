import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Eye, EyeOff, FileSearch, Leaf, Loader2, LockKeyhole, Quote, ShieldCheck } from "lucide-react";
import * as React from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";

import { ApiErrorText, Banner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/primitives";
import { api, qk } from "@/lib/api/endpoints";
import { useSession } from "@/lib/hooks";

/** Only same-app paths are followed after sign-in (no open redirects). */
export function safeNext(next: string | null): string {
  return next && next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login") ? next : "/";
}

const HIGHLIGHTS = [
  { icon: Quote, title: "Answers with sources", text: "Every answer cites the passages it came from." },
  { icon: LockKeyhole, title: "Private by default", text: "You see only the documents you upload, unless an admin shares one with you." },
  { icon: ShieldCheck, title: "Admin oversight", text: "Workspace admins manage members, documents and access in one place." },
];

function Brand({ inverted = false }: { inverted?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className={inverted
        ? "flex size-9 items-center justify-center rounded-xl bg-white/12 text-white ring-1 ring-white/20"
        : "flex size-9 items-center justify-center rounded-xl bg-brand text-white shadow-[0_1px_2px_rgb(23_61_46/0.3)]"}
      >
        <Leaf className="size-5" strokeWidth={2.2} />
      </span>
      <span className={`font-display text-[22px] font-semibold tracking-[-0.02em] ${inverted ? "text-white" : "text-ink"}`}>
        SmartDocs<span className={inverted ? "text-[#a9cdb6]" : "text-brand"}>.ai</span>
      </span>
    </div>
  );
}

export function LoginPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const client = useQueryClient();
  const session = useSession();
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [showPassword, setShowPassword] = React.useState(false);
  const [capsLock, setCapsLock] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState<unknown>(null);
  const passwordRef = React.useRef<HTMLInputElement>(null);
  const next = safeNext(params.get("next"));

  React.useEffect(() => {
    document.title = "Sign in · SmartDocs.ai";
  }, []);

  if (session.data) return <Navigate to={next} replace />;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setPending(true);
    setError(null);
    try {
      const info = await api.login(email.trim(), password);
      client.clear();
      client.setQueryData(qk.session, info);
      navigate(next, { replace: true });
    } catch (err) {
      setError(err);
      setPassword("");
      passwordRef.current?.focus();
    } finally {
      setPending(false);
    }
  };

  const trackCapsLock = (e: React.KeyboardEvent<HTMLInputElement>) => setCapsLock(e.getModifierState?.("CapsLock") ?? false);

  return (
    <main className="grid min-h-dvh bg-background lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]">
      {/* Brand panel (large screens) */}
      <section
        aria-hidden="true"
        className="relative hidden overflow-hidden bg-brand px-12 py-12 text-white lg:flex lg:flex-col lg:justify-between xl:px-16"
      >
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.07]"
          style={{ backgroundImage: "radial-gradient(circle at 1px 1px, white 1px, transparent 0)", backgroundSize: "22px 22px" }}
        />
        <div className="pointer-events-none absolute -right-32 -bottom-40 size-[28rem] rounded-full bg-white/[0.06]" />
        <div className="relative"><Brand inverted /></div>

        <div className="relative max-w-md">
          <div className="mb-6 inline-flex items-center gap-2 rounded-full bg-white/10 px-3 py-1 text-[12px] font-medium text-white/85 ring-1 ring-white/15">
            <FileSearch className="size-3.5" /> Document intelligence for your team
          </div>
          <h2 className="font-display text-[34px] leading-[1.15] font-semibold tracking-[-0.02em]">
            Ask your documents.<br />Get answers you can trust.
          </h2>
          <ul className="mt-9 space-y-5">
            {HIGHLIGHTS.map(({ icon: Icon, title, text }) => (
              <li key={title} className="flex gap-3.5">
                <span className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-white/10 ring-1 ring-white/15">
                  <Icon className="size-4" />
                </span>
                <span>
                  <span className="block text-[14px] font-semibold">{title}</span>
                  <span className="block text-[13px] leading-relaxed text-white/70">{text}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>

        <p className="relative text-[12px] text-white/50">© {new Date().getFullYear()} SmartDocs.ai</p>
      </section>

      {/* Sign-in form */}
      <section className="flex items-center justify-center px-4 py-10 sm:px-8">
        <div className="w-full max-w-[380px]">
          <div className="mb-10 lg:hidden"><Brand /></div>

          <h1 className="font-display text-[28px] font-semibold tracking-[-0.02em] text-ink">Sign in</h1>
          <p className="mt-1.5 text-[14px] text-ink-muted">Welcome back. Sign in to your workspace to continue.</p>

          {params.get("expired") === "1" && !error && (
            <Banner tone="info" className="mt-6" title="Your session ended">Sign in again to continue.</Banner>
          )}

          <form onSubmit={submit} className="mt-7 space-y-5">
            <div className="space-y-1.5">
              <Label htmlFor="login-email">E-mail</Label>
              <Input
                id="login-email" type="email" autoComplete="username" inputMode="email" placeholder="you@company.com"
                value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus className="h-10"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="login-password">Password</Label>
              <div className="relative">
                <Input
                  ref={passwordRef} id="login-password" type={showPassword ? "text" : "password"} autoComplete="current-password"
                  placeholder="••••••••••" value={password} onChange={(e) => setPassword(e.target.value)}
                  onKeyDown={trackCapsLock} onKeyUp={trackCapsLock} onBlur={() => setCapsLock(false)}
                  required className="h-10 pr-10" aria-describedby={capsLock ? "login-capslock" : undefined}
                />
                <button
                  type="button" onClick={() => setShowPassword((v) => !v)}
                  aria-label={showPassword ? "Hide password" : "Show password"} aria-pressed={showPassword}
                  className="absolute inset-y-0 right-0 flex w-10 items-center justify-center rounded-r-lg text-ink-faint hover:text-ink-secondary focus-visible:outline-2 focus-visible:outline-brand-ring"
                >
                  {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
              {capsLock && <p id="login-capslock" className="text-[12px] text-warn-ink">Caps Lock is on.</p>}
            </div>

            {error != null && (
              <div role="alert" className="rounded-lg border border-bad/25 bg-bad-soft px-3 py-2.5 text-[13px] text-bad-ink">
                <ApiErrorText error={error} />
              </div>
            )}

            <Button type="submit" className="h-10 w-full text-[14px]" disabled={pending || !email.trim() || !password}>
              {pending ? <><Loader2 className="animate-spin" /> Signing in…</> : <>Sign in <ArrowRight /></>}
            </Button>
          </form>

          <div className="mt-8 rounded-lg border border-border bg-subtle px-4 py-3 text-[12.5px] leading-relaxed text-ink-muted">
            <span className="font-medium text-ink-secondary">No account?</span> Accounts are created by your workspace admin.
            Forgot your password? Ask an admin to reset it.
          </div>
        </div>
      </section>
    </main>
  );
}
