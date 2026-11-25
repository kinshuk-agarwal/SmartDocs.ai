import { Dialog as D } from "radix-ui";
import { Leaf, Menu, Search } from "lucide-react";
import * as React from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { useIndexStats, useSystemInfo, useViewer } from "@/lib/hooks";
import { UserMenu } from "@/features/auth/UserMenu";
import { formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";
import { ToneDot } from "../common";
import { Button } from "../ui/button";
import { Dialog, SheetContent } from "../ui/overlays";
import { Kbd } from "../ui/primitives";
import { CommandSearch } from "./CommandSearch";
import { NAV_ITEMS } from "./nav";


const PRIMARY_PATHS = ["/", "/documents", "/ask", "/pipeline", "/history"];

/** Navigation entries the signed-in role may use. */
function useNavItems() {
  const { can } = useViewer();
  return NAV_ITEMS.filter((item) => !item.permission || can(item.permission));
}

export function AppShell() {
  const [searchOpen, setSearchOpen] = React.useState(false);
  const [mobileNavOpen, setMobileNavOpen] = React.useState(false);
  const location = useLocation();

  React.useEffect(() => setMobileNavOpen(false), [location.pathname]);

  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="min-h-dvh bg-background">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[60] focus:rounded-md focus:bg-surface focus:px-3 focus:py-2 focus:shadow-raised">
        Skip to content
      </a>
      <TopBar onOpenSearch={() => setSearchOpen(true)} onOpenNav={() => setMobileNavOpen(true)} />
      <div className="mx-auto flex w-full max-w-[1600px]">
        <aside className="sticky top-14 hidden h-[calc(100dvh-3.5rem)] w-60 shrink-0 border-r border-border lg:block">
          <Sidebar />
        </aside>
        <main id="main" className="min-w-0 flex-1 px-4 pt-7 pb-16 sm:px-6 lg:px-10 lg:pt-9">
          <div className="mx-auto w-full max-w-[1240px]">
            <Outlet />
          </div>
        </main>
      </div>
      <Dialog open={mobileNavOpen} onOpenChange={setMobileNavOpen}>
        <SheetContent aria-describedby={undefined}>
          <D.Title className="sr-only">Navigation</D.Title>
          <div className="flex h-14 items-center border-b border-border px-5"><Logo /></div>
          <Sidebar />
        </SheetContent>
      </Dialog>
      <CommandSearch open={searchOpen} onOpenChange={setSearchOpen} />
    </div>
  );
}

function Logo() {
  return (
    <NavLink to="/" className="flex items-center gap-2 rounded-md text-ink" aria-label="SmartDocs.ai home">
      <span className="flex size-7 items-center justify-center rounded-lg bg-brand text-white shadow-[0_1px_2px_rgb(23_61_46/0.3)]">
        <Leaf className="size-4" strokeWidth={2.2} />
      </span>
      <span className="font-display text-[19px] font-semibold tracking-[-0.02em]">SmartDocs<span className="text-brand">.ai</span></span>
    </NavLink>
  );
}

function TopBar({ onOpenSearch, onOpenNav }: { onOpenSearch: () => void; onOpenNav: () => void }) {
  const primary = useNavItems().filter((n) => PRIMARY_PATHS.includes(n.to)).slice(0, 4);
  return (
    <header className="sticky top-0 z-40 h-14 border-b border-border bg-background/85 backdrop-blur-md supports-[backdrop-filter]:bg-background/75">
      <div className="mx-auto flex h-full max-w-[1600px] items-center gap-3 px-4 sm:px-6">
        <Button variant="ghost" size="icon-sm" className="lg:hidden" aria-label="Open navigation" onClick={onOpenNav}>
          <Menu />
        </Button>
        <div className="lg:w-[13.5rem] lg:shrink-0"><Logo /></div>
        <nav aria-label="Primary" className="hidden items-center gap-0.5 md:flex">
          {primary.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) => cn(
                "rounded-md px-3 py-1.5 text-[13.5px] font-medium transition-colors",
                isActive ? "bg-brand-soft text-brand" : "text-ink-secondary hover:bg-muted/70 hover:text-ink",
              )}
            >
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-2.5">
          <button
            type="button"
            onClick={onOpenSearch}
            className="flex h-9 items-center gap-2 rounded-lg border border-border bg-surface pr-1.5 pl-3 text-[13px] text-ink-faint shadow-card transition-colors hover:border-border-strong hover:text-ink-muted sm:w-64"
            aria-label="Search documents"
          >
            <Search className="size-4 text-ink-muted" />
            <span className="hidden flex-1 text-left sm:inline">Search documents…</span>
            <Kbd className="hidden sm:inline-flex">Ctrl K</Kbd>
          </button>
          <UserMenu />
        </div>
      </div>
    </header>
  );
}

function Sidebar() {
  const items = useNavItems();
  const { canViewAnalytics } = useViewer();
  return (
    <div className="flex h-full flex-col overflow-y-auto px-3 py-5 scrollbar-thin">
      <p className="px-3 pb-2 text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">Workspace</p>
      <nav aria-label="Workspace" className="space-y-0.5">
        {items.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            className={({ isActive }) => cn(
              "group flex items-center gap-3 rounded-lg px-3 py-2 text-[13.5px] font-medium transition-colors",
              isActive ? "bg-brand-soft text-brand" : "text-ink-secondary hover:bg-muted/70 hover:text-ink",
            )}
          >
            {({ isActive }) => (
              <>
                <item.icon className={cn("size-[17px]", isActive ? "text-brand" : "text-ink-muted group-hover:text-ink-secondary")} strokeWidth={1.9} />
                {item.label}
              </>
            )}
          </NavLink>
        ))}
      </nav>
      <div className="mt-auto pt-6">
        {canViewAnalytics && <IndexHealthCard />}
      </div>
    </div>
  );
}

/** Real index state from /index/stats - replaces the decorative card in the mockup. */
function IndexHealthCard() {
  const stats = useIndexStats();
  const system = useSystemInfo();
  return (
    <NavLink to="/index" className="block rounded-xl border border-border bg-surface p-4 shadow-card transition-colors hover:border-border-strong">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-medium tracking-[0.08em] text-ink-faint uppercase">Index health</span>
        {stats.data && (
          <span className={cn("flex items-center gap-1.5 text-[11.5px] font-medium", stats.data.consistent ? "text-good-ink" : "text-warn-ink")}>
            <ToneDot tone={stats.data.consistent ? "good" : "warn"} />
            {stats.data.consistent ? "Consistent" : "Needs attention"}
          </span>
        )}
      </div>
      {stats.isError ? (
        <p className="mt-2 text-[12.5px] text-ink-muted">Index statistics unavailable.</p>
      ) : (
        <>
          <div className="mt-2 font-display text-[24px] leading-none font-semibold text-ink tabular">
            {stats.data ? formatNumber(stats.data.served_vectors) : "—"}
          </div>
          <p className="mt-1 text-[12px] text-ink-muted">searchable vectors</p>
          <p className="mt-3 truncate font-mono text-[11px] text-ink-muted" title={system.data?.embedding_model}>
            {system.data ? `${system.data.collection} · ${system.data.index_version}` : " "}
          </p>
        </>
      )}
    </NavLink>
  );
}
