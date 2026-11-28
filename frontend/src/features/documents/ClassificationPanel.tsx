/**
 * Document classification editor: the primary knowledge scope (usually chosen at upload), optional
 * secondary domains, document type,
 * external ID, custom metadata and the needs-classification flag, with provenance and history.
 * Saving sends one PATCH; the server patches vector metadata in place (no re-indexing).
 */
import { FolderTree, History, Loader2, RotateCcw, Save, Star } from "lucide-react";
import * as React from "react";
import { Link } from "react-router";
import { toast } from "sonner";

import { ApiErrorText, EmptyState, ErrorState, SectionCard, StatusBadge, Timestamp } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/overlays";
import { Badge, Card, Input, Skeleton, Textarea } from "@/components/ui/primitives";
import type {
  ClassificationEvent, ClassificationOut, ClassificationUpdate, DocumentDetail, DocumentTypeOut, DomainOut,
  MetadataFieldOut,
} from "@/lib/api/types";
import {
  useClassification, useClassificationHistory, useDocumentTypes, useDomains, useMetadataFields,
  useUpdateClassification, useViewer,
} from "@/lib/hooks";
import { CLASSIFICATION_SOURCE_LABEL, CLASSIFICATION_STATUS, statusMeta } from "@/lib/status";
import { cn } from "@/lib/utils";
import { FormField, NONE } from "../taxonomy/shared";

type Role = "primary" | "secondary";

interface Draft {
  domains: Map<string, Role>;
  documentTypeId: string;
  externalId: string;
  needsClassification: boolean;
  metadata: Record<string, unknown>;
}

function draftFrom(c: ClassificationOut): Draft {
  return {
    domains: new Map(c.domains.map((d) => [d.domain_id, d.role])),
    documentTypeId: c.document_type?.id ?? NONE,
    externalId: c.external_id ?? "",
    needsClassification: c.status === "needs_classification",
    metadata: Object.fromEntries(c.metadata.map((m) => [m.key, m.value])),
  };
}

/** The PATCH body for what changed; undefined when nothing did. */
export function buildUpdate(c: ClassificationOut, d: Draft): ClassificationUpdate | undefined {
  const body: ClassificationUpdate = { source: "manual" };
  const before = new Map(c.domains.map((x) => [x.domain_id, x.role]));
  const domainsChanged = before.size !== d.domains.size || [...d.domains].some(([id, role]) => before.get(id) !== role);
  if (domainsChanged) body.domains = [...d.domains].map(([domain_id, role]) => ({ domain_id, role }));
  const typeId = d.documentTypeId === NONE ? null : d.documentTypeId;
  if (typeId !== (c.document_type?.id ?? null)) body.document_type_id = typeId;
  const ext = d.externalId.trim() || null;
  if (ext !== (c.external_id ?? null)) body.external_id = ext;
  if (d.needsClassification !== (c.status === "needs_classification")) body.needs_classification = d.needsClassification;
  const current = Object.fromEntries(c.metadata.map((m) => [m.key, m.value]));
  const metadata: Record<string, unknown> = {};
  for (const key of new Set([...Object.keys(current), ...Object.keys(d.metadata)])) {
    const next = d.metadata[key] ?? null;
    if (next !== (current[key] ?? null)) metadata[key] = next;
  }
  if (Object.keys(metadata).length) body.metadata = metadata;
  return Object.keys(body).length > 1 ? body : undefined;
}

export function ClassificationPanel({ doc }: { doc: DocumentDetail }) {
  const classification = useClassification(doc.id);
  const domains = useDomains();
  const types = useDocumentTypes();
  const fields = useMetadataFields();
  const { canClassify, canManageTaxonomy } = useViewer();
  const deleted = doc.status === "deleted";

  if (classification.isError) return <Card><ErrorState error={classification.error} onRetry={() => classification.refetch()} /></Card>;
  if (domains.isError) return <Card><ErrorState error={domains.error} onRetry={() => domains.refetch()} /></Card>;
  if (!classification.data || !domains.data || !types.data || !fields.data) {
    return <div className="grid gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]"><Skeleton className="h-96" /><Skeleton className="h-72" /></div>;
  }
  return (
    <div className="space-y-5">
      <ScopeSummary classification={classification.data} />
      <Editor
      // Re-initialise the form whenever the server's classification changes.
      key={`${classification.data.revision}-${classification.dataUpdatedAt}`}
      doc={doc}
      classification={classification.data}
      domains={domains.data.domains}
      types={types.data.document_types}
      fields={fields.data.fields}
      readOnly={!canClassify || deleted}
      canManageTaxonomy={canManageTaxonomy}
      />
    </div>
  );
}

/** The document's assigned scope at a glance: primary domain path and its provenance. */
function ScopeSummary({ classification }: { classification: ClassificationOut }) {
  const primary = classification.domains.find((d) => d.role === "primary");
  const secondary = classification.domains.filter((d) => d.role !== "primary").length;
  return (
    <Card className="px-5 py-4" aria-label="Assigned classification">
      <p className="text-[12px] font-medium uppercase tracking-wide text-ink-muted">Primary knowledge domain</p>
      {primary ? (
        <>
          <p className="mt-1 text-[15px] font-medium text-ink">{primary.path.join(" › ")}</p>
          <p className="mt-0.5 text-[12px] text-ink-muted">
            {CLASSIFICATION_SOURCE_LABEL[primary.source] ?? primary.source} · {primary.assigned_by} · <Timestamp value={primary.assigned_at} />
            {secondary > 0 && ` · ${secondary} secondary domain${secondary === 1 ? "" : "s"}`}
          </p>
        </>
      ) : (
        <p className="mt-1 text-[13.5px] text-ink-secondary">
          {classification.domains.length === 0
            ? "Unclassified — no knowledge domain has been assigned."
            : `No primary domain · ${classification.domains.length} secondary domain${classification.domains.length === 1 ? "" : "s"}`}
        </p>
      )}
      <p className="mt-2 text-[12px] text-ink-faint">Classification describes the document. It never changes who can read it.</p>
    </Card>
  );
}

function Editor({ doc, classification, domains, types, fields, readOnly, canManageTaxonomy }: {
  doc: DocumentDetail;
  classification: ClassificationOut;
  domains: DomainOut[];
  types: DocumentTypeOut[];
  fields: MetadataFieldOut[];
  readOnly: boolean;
  canManageTaxonomy: boolean;
}) {
  const [draft, setDraft] = React.useState<Draft>(() => draftFrom(classification));
  const mutation = useUpdateClassification(doc.id);
  const update = buildUpdate(classification, draft);
  const assigned = new Map(classification.domains.map((d) => [d.domain_id, d]));

  const setRole = (id: string, role: Role | null) => setDraft((d) => {
    const next = new Map(d.domains);
    if (role === null) next.delete(id);
    else {
      if (role === "primary") for (const [k, r] of next) if (r === "primary") next.set(k, "secondary");
      next.set(id, role);
    }
    return { ...d, domains: next };
  });

  const save = async () => {
    if (!update) return;
    try {
      const result = await mutation.mutateAsync(update);
      if (result.index_sync.attempted && !result.index_sync.synced) {
        toast.warning("Classification saved, search index not updated yet", {
          description: "The change is stored. Use “Sync now” on the document to update the search index.",
        });
      } else {
        toast.success("Classification saved", {
          description: result.index_sync.chunks_updated ? `${result.index_sync.chunks_updated} indexed passages updated in place.` : undefined,
        });
      }
    } catch (err) {
      toast.error("Couldn't save the classification", { description: <ApiErrorText error={err} /> });
    }
  };

  // Domains that can be chosen: enabled ones, plus any already assigned (even if since disabled).
  const visible = domains.filter((d) => d.effective_enabled || assigned.has(d.id));
  const typeOptions = [
    { value: NONE, label: "No type" },
    ...types.filter((t) => t.enabled || t.id === classification.document_type?.id)
      .map((t) => ({ value: t.id, label: t.enabled ? t.name : `${t.name} (disabled)` })),
  ];
  const statusPreview = draft.needsClassification ? "needs_classification" : draft.domains.size ? "classified" : "unclassified";

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <div className="space-y-5">
        <SectionCard
          title="Knowledge domains"
          description="The primary domain is the document's main scope, usually chosen at upload. Further secondary domains are optional."
          actions={canManageTaxonomy ? <Button variant="ghost" size="sm" asChild><Link to="/taxonomy"><FolderTree /> Manage</Link></Button> : undefined}
          flush
        >
          {visible.length === 0 ? (
            <EmptyState compact icon={<FolderTree />} title="No knowledge domains configured" description={canManageTaxonomy ? "Set them up under Taxonomy." : "Ask an admin to set up the taxonomy."} />
          ) : (
            <ul aria-label="Domain assignments" className="divide-y divide-border border-t border-border">
              {visible.map((d) => {
                const role = draft.domains.get(d.id);
                const saved = assigned.get(d.id);
                return (
                  <li key={d.id} className="flex items-center gap-3 py-2 pr-4" style={{ paddingLeft: `${20 + (d.depth - 1) * 22}px` }}>
                    <input
                      type="checkbox"
                      id={`domain-${d.id}`}
                      aria-label={d.name}
                      checked={role !== undefined}
                      disabled={readOnly || (!d.effective_enabled && role === undefined)}
                      onChange={(e) => setRole(d.id, e.target.checked ? "secondary" : null)}
                      className="size-4 shrink-0 accent-[var(--color-brand)]"
                    />
                    <label htmlFor={`domain-${d.id}`} className="min-w-0 flex-1">
                      <span className={cn("text-[13px]", d.depth === 1 ? "font-medium text-ink" : "text-ink-secondary")}>{d.name}</span>
                      {!d.effective_enabled && <span className="ml-2 text-[11.5px] text-ink-faint">disabled</span>}
                      {saved && (
                        <span className="block text-[11.5px] text-ink-muted">
                          {CLASSIFICATION_SOURCE_LABEL[saved.source] ?? saved.source} · {saved.assigned_by} · <Timestamp value={saved.updated_at} />
                          {saved.confidence != null && ` · confidence ${Math.round(saved.confidence * 100)}%`}
                        </span>
                      )}
                    </label>
                    {role !== undefined && (
                      <Button
                        type="button"
                        variant={role === "primary" ? "secondary" : "ghost"}
                        size="sm"
                        aria-pressed={role === "primary"}
                        disabled={readOnly}
                        onClick={() => setRole(d.id, role === "primary" ? "secondary" : "primary")}
                        title={role === "primary" ? "Primary domain (click to make secondary)" : "Make primary"}
                      >
                        <Star className={cn(role === "primary" && "fill-current")} /> {role === "primary" ? "Primary" : "Secondary"}
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </SectionCard>

        <SectionCard title="Custom metadata" description="Workspace-defined properties of this document." contentClassName="space-y-4">
          {fields.length === 0 ? (
            <p className="text-[13px] text-ink-muted">No custom fields are defined{canManageTaxonomy ? <> — add them under <Link to="/taxonomy?tab=fields" className="text-brand hover:underline">Taxonomy</Link>.</> : "."}</p>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2">
              {fields.filter((f) => f.enabled || draft.metadata[f.key] != null).map((f) => (
                <MetadataInput
                  key={f.id}
                  field={f}
                  value={draft.metadata[f.key]}
                  disabled={readOnly || !f.enabled}
                  onChange={(v) => setDraft((d) => ({ ...d, metadata: { ...d.metadata, [f.key]: v } }))}
                />
              ))}
            </div>
          )}
        </SectionCard>
      </div>

      <div className="space-y-5">
        <SectionCard title="Classification" contentClassName="space-y-4">
          <div className="flex items-center gap-2">
            <StatusBadge meta={statusMeta(CLASSIFICATION_STATUS, statusPreview)} />
            {update && <span className="text-[12px] text-ink-muted">Unsaved changes</span>}
          </div>
          <FormField label="Document type">
            <Select ariaLabel="Document type" value={draft.documentTypeId} onValueChange={(v) => setDraft((d) => ({ ...d, documentTypeId: v }))} options={typeOptions} className="w-full" disabled={readOnly} />
          </FormField>
          <FormField label="External ID" htmlFor="external-id" hint="Optional identifier of this document in another system.">
            <Input id="external-id" value={draft.externalId} onChange={(e) => setDraft((d) => ({ ...d, externalId: e.target.value }))} maxLength={255} disabled={readOnly} />
          </FormField>
          <label className="flex items-start gap-2 text-[13px] text-ink">
            <input
              type="checkbox"
              checked={draft.needsClassification}
              disabled={readOnly}
              onChange={(e) => setDraft((d) => ({ ...d, needsClassification: e.target.checked }))}
              className="mt-0.5 size-4 accent-[var(--color-brand)]"
            />
            <span>Needs classification<span className="block text-[12px] text-ink-muted">Flag this document for review, whatever its current domains.</span></span>
          </label>
          {!readOnly && (
            <div className="flex gap-2 border-t border-border pt-4">
              <Button onClick={save} disabled={!update || mutation.isPending}>
                {mutation.isPending ? <><Loader2 className="animate-spin" /> Saving…</> : <><Save /> Save classification</>}
              </Button>
              <Button variant="outline" onClick={() => setDraft(draftFrom(classification))} disabled={!update || mutation.isPending}>
                <RotateCcw /> Reset
              </Button>
            </div>
          )}
          {readOnly && doc.status === "deleted" && <p className="text-[12.5px] text-ink-muted">Deleted documents keep their history but can't be reclassified.</p>}
        </SectionCard>
        <HistoryCard documentId={doc.id} domains={domains} types={types} />
      </div>
    </div>
  );
}

function MetadataInput({ field, value, onChange, disabled }: {
  field: MetadataFieldOut;
  value: unknown;
  onChange: (value: unknown) => void;
  disabled: boolean;
}) {
  const id = `meta-${field.key}`;
  const text = value == null ? "" : String(value);
  const hint = field.description ?? (field.enabled ? undefined : "This field is disabled.");
  let control: React.ReactNode;
  switch (field.field_type) {
    case "text":
      control = <Textarea id={id} rows={3} value={text} disabled={disabled} onChange={(e) => onChange(e.target.value || null)} />;
      break;
    case "number":
      control = <Input id={id} type="number" value={text} disabled={disabled} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} />;
      break;
    case "date":
      control = <Input id={id} type="date" value={text} disabled={disabled} onChange={(e) => onChange(e.target.value || null)} />;
      break;
    case "url":
      control = <Input id={id} type="url" value={text} disabled={disabled} placeholder="https://" onChange={(e) => onChange(e.target.value || null)} />;
      break;
    case "boolean":
      control = (
        <Select ariaLabel={field.label} value={value === true ? "yes" : value === false ? "no" : NONE} disabled={disabled}
          onValueChange={(v) => onChange(v === "yes" ? true : v === "no" ? false : null)}
          options={[{ value: NONE, label: "Not set" }, { value: "yes", label: "Yes" }, { value: "no", label: "No" }]} className="w-full" />
      );
      break;
    case "enum":
      control = (
        <Select ariaLabel={field.label} value={typeof value === "string" ? value : NONE} disabled={disabled}
          onValueChange={(v) => onChange(v === NONE ? null : v)}
          options={[{ value: NONE, label: "Not set" }, ...(field.options ?? []).map((o) => ({ value: o, label: o }))]} className="w-full" />
      );
      break;
    default:
      control = <Input id={id} value={text} disabled={disabled} maxLength={500} onChange={(e) => onChange(e.target.value || null)} />;
  }
  return <FormField label={field.label} htmlFor={id} hint={hint} className={field.field_type === "text" ? "sm:col-span-2" : undefined}>{control}</FormField>;
}

// --------------------------------------------------------------------------- history

interface Snapshot {
  status?: string;
  domains?: { domain_id: string; role: string; source: string }[];
  document_type_id?: string | null;
  external_id?: string | null;
  metadata?: Record<string, unknown>;
}

function describeEvent(e: ClassificationEvent, domainName: (id: string) => string, typeName: (id: string | null | undefined) => string): string[] {
  const details = (e.details ?? {}) as { before?: Snapshot; after?: Snapshot; reason?: string };
  if (e.action === "document.classification_cleared") return ["Classification released because the document was deleted"];
  const before = details.before ?? {};
  const after = details.after ?? {};
  const lines: string[] = [];
  const b = new Map((before.domains ?? []).map((d) => [d.domain_id, d.role]));
  const a = new Map((after.domains ?? []).map((d) => [d.domain_id, d.role]));
  for (const [id, role] of a) {
    if (!b.has(id)) lines.push(`Added ${domainName(id)}${role === "primary" ? " (primary)" : ""}`);
    else if (b.get(id) !== role) lines.push(`${domainName(id)} → ${role}`);
  }
  for (const id of b.keys()) if (!a.has(id)) lines.push(`Removed ${domainName(id)}`);
  if (before.document_type_id !== after.document_type_id) lines.push(`Type: ${typeName(before.document_type_id)} → ${typeName(after.document_type_id)}`);
  if (before.external_id !== after.external_id) lines.push(`External ID: ${before.external_id ?? "none"} → ${after.external_id ?? "none"}`);
  const keys = new Set([...Object.keys(before.metadata ?? {}), ...Object.keys(after.metadata ?? {})]);
  const changed = [...keys].filter((k) => JSON.stringify(before.metadata?.[k]) !== JSON.stringify(after.metadata?.[k]));
  if (changed.length) lines.push(`Metadata: ${changed.join(", ")}`);
  if (before.status !== after.status && after.status) lines.push(`Status: ${statusMeta(CLASSIFICATION_STATUS, after.status).label}`);
  return lines.length ? lines : ["Updated"];
}

function HistoryCard({ documentId, domains, types }: { documentId: string; domains: DomainOut[]; types: DocumentTypeOut[] }) {
  const history = useClassificationHistory(documentId);
  const domainName = (id: string) => domains.find((d) => d.id === id)?.name ?? "a deleted domain";
  const typeName = (id: string | null | undefined) => (id ? types.find((t) => t.id === id)?.name ?? "a deleted type" : "none");
  return (
    <SectionCard title="Classification history" description="Every change, who made it and where it came from." flush>
      {history.isError ? (
        <ErrorState compact error={history.error} onRetry={() => history.refetch()} />
      ) : !history.data ? (
        <div className="px-5 pb-5"><Skeleton className="h-24" /></div>
      ) : history.data.events.length === 0 ? (
        <EmptyState compact icon={<History />} title="Not classified yet" />
      ) : (
        <ol aria-label="Classification history" className="divide-y divide-border border-t border-border">
          {history.data.events.map((e) => {
            const source = (e.details as { source?: string } | null)?.source;
            return (
              <li key={e.id} className="px-5 py-3 text-[12.5px]">
                <div className="flex flex-wrap items-center gap-x-2 text-ink-muted">
                  <span className="font-medium text-ink">{e.actor}</span>
                  {source && <Badge size="sm" variant="muted">{CLASSIFICATION_SOURCE_LABEL[source] ?? source}</Badge>}
                  <Timestamp value={e.created_at} className="ml-auto" />
                </div>
                <ul className="mt-1 space-y-0.5 text-ink-secondary">
                  {describeEvent(e, domainName, typeName).map((line, i) => <li key={i}>{line}</li>)}
                </ul>
              </li>
            );
          })}
        </ol>
      )}
    </SectionCard>
  );
}
