/**
 * The uploader's knowledge scope: one top-level domain and, optionally, one of its subdomains,
 * or an explicit "unclassified". Options come from the tenant's taxonomy (never hard-coded).
 * The scope classifies newly created documents only; it never affects who can read them.
 */
import { RefreshCw } from "lucide-react";
import * as React from "react";

import { ApiErrorText, Banner } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/overlays";
import { Skeleton } from "@/components/ui/primitives";
import type { UploadScope } from "@/lib/api/client";
import type { DomainOut } from "@/lib/api/types";
import { useDomains } from "@/lib/hooks";

export type ScopeChoice =
  | { kind: "unset" }
  | { kind: "unclassified" }
  | { kind: "domain"; primaryId: string; subId: string | null };

const UNSET = "__unset";
const UNCLASSIFIED = "__unclassified";
const NO_SUB = "__none";

/** What the API receives: null for "unclassified". Only call when the choice is not "unset". */
export function scopeForUpload(choice: ScopeChoice): UploadScope | null {
  return choice.kind === "domain" ? { primaryDomainId: choice.primaryId, subdomainId: choice.subId } : null;
}

/** "Security & Compliance › Identity and access management", or null when unclassified / unknown. */
export function scopeLabel(choice: ScopeChoice, domains: DomainOut[] | undefined): string | null {
  if (choice.kind !== "domain" || !domains) return null;
  const chosen = domains.find((d) => d.id === (choice.subId ?? choice.primaryId));
  return chosen ? chosen.path.join(" › ") : null;
}

/** Enabled descendants of ``rootId`` in tree order (the API returns domains depth-first). */
function descendants(domains: DomainOut[], rootId: string): DomainOut[] {
  const inside = new Set([rootId]);
  const out: DomainOut[] = [];
  for (const d of domains) {
    if (d.parent_id && inside.has(d.parent_id)) {
      inside.add(d.id);
      if (d.effective_enabled) out.push(d);
    }
  }
  return out;
}

export function UploadScopePicker({ value, onChange, disabled }: {
  value: ScopeChoice;
  onChange: (choice: ScopeChoice) => void;
  disabled?: boolean;
}) {
  const domains = useDomains();
  const all = domains.data?.domains;
  const topLevel = (all ?? []).filter((d) => d.depth === 1 && d.effective_enabled);
  const noTaxonomy = domains.isSuccess && topLevel.length === 0;

  // Without any assignable domain there is nothing to choose: uploads are unclassified.
  React.useEffect(() => {
    if (noTaxonomy && value.kind === "unset") onChange({ kind: "unclassified" });
  }, [noTaxonomy, value.kind, onChange]);

  const primaryValue = value.kind === "domain" ? value.primaryId : value.kind === "unclassified" ? UNCLASSIFIED : UNSET;
  const subOptions = value.kind === "domain" && all ? descendants(all, value.primaryId) : [];

  const primaryOptions = [
    ...(value.kind === "unset" ? [{ value: UNSET, label: "Choose a knowledge domain…" }] : []),
    { value: UNCLASSIFIED, label: "Unclassified — I'm not sure" },
    ...topLevel.map((d) => ({ value: d.id, label: d.name })),
  ];

  return (
    <section aria-label="Knowledge scope" className="space-y-2 rounded-lg border border-border bg-subtle/30 px-4 py-3.5">
      <div>
        <p className="text-[13px] font-medium text-ink">Knowledge domain</p>
        <p className="text-[12px] text-ink-muted">
          Classifies the new documents in this upload. It never changes who can read them. New versions of existing documents keep their classification.
        </p>
      </div>

      {domains.isError ? (
        <Banner
          tone="bad"
          title="Couldn't load knowledge domains"
          action={<Button variant="outline" size="sm" onClick={() => domains.refetch()}><RefreshCw /> Retry</Button>}
        >
          <ApiErrorText error={domains.error} /> You can still upload the documents unclassified.
        </Banner>
      ) : null}

      {domains.isLoading ? (
        <div className="space-y-1.5" aria-busy="true">
          <Skeleton className="h-9 w-full" />
          <p className="text-[12px] text-ink-muted">Loading knowledge domains…</p>
        </div>
      ) : noTaxonomy ? (
        <p className="text-[12.5px] text-ink-secondary">No knowledge domains are configured yet, so documents are uploaded unclassified.</p>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2">
          <Select
            ariaLabel="Primary knowledge domain"
            value={primaryValue}
            disabled={disabled}
            onValueChange={(v) => onChange(
              v === UNCLASSIFIED ? { kind: "unclassified" } : v === UNSET ? { kind: "unset" } : { kind: "domain", primaryId: v, subId: null },
            )}
            options={primaryOptions}
            className="w-full"
          />
          {value.kind === "domain" && subOptions.length > 0 && (
            <Select
              ariaLabel="Subdomain (optional)"
              value={value.subId ?? NO_SUB}
              disabled={disabled}
              onValueChange={(v) => onChange({ ...value, subId: v === NO_SUB ? null : v })}
              options={[
                { value: NO_SUB, label: "No subdomain" },
                ...subOptions.map((d) => ({ value: d.id, label: `${"  ".repeat(Math.max(0, d.depth - 2))}${d.name}` })),
              ]}
              className="w-full"
            />
          )}
        </div>
      )}
    </section>
  );
}
