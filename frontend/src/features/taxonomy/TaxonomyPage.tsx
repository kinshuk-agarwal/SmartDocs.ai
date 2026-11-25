import {
  ArrowDown, ArrowUp, Ban, CheckCircle2, FolderTree, LayoutTemplate, ListPlus, Lock, MoreHorizontal, Pencil,
  Plus, Shapes, SlidersHorizontal, Tags, Trash2,
} from "lucide-react";
import * as React from "react";
import { Link, useSearchParams } from "react-router";
import { toast } from "sonner";

import { ApiErrorText, Banner, EmptyState, ErrorState, PageHeader, SectionCard } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DropdownMenu,
  DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, Select, Tabs, TabsContent,
  TabsList, TabsTrigger,
} from "@/components/ui/overlays";
import { Badge, Card, Input, Skeleton, Textarea } from "@/components/ui/primitives";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api/endpoints";
import type {
  DocumentTypeOut, DomainOut, DomainTemplate, MetadataFieldOut, MetadataFieldType,
} from "@/lib/api/types";
import { formatNumber, pluralize } from "@/lib/format";
import {
  useDocumentTypes, useDomains, useMetadataFields, useTaxonomyMutation, useTemplates, useViewer,
} from "@/lib/hooks";
import { FIELD_TYPE_LABEL } from "@/lib/status";
import { cn } from "@/lib/utils";
import { ConfirmDeleteDialog, descendantIds, DialogError, domainOptions, FormField, NONE, parseList } from "./shared";

const TABS = ["domains", "templates", "types", "fields"] as const;
type Tab = (typeof TABS)[number];

export function TaxonomyPage() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = (TABS as readonly string[]).includes(params.get("tab") ?? "") ? (params.get("tab") as Tab) : "domains";
  const { canManageTaxonomy, loading } = useViewer();

  return (
    <>
      <PageHeader
        title="Taxonomy"
        description="How this workspace organises knowledge: knowledge domains, document types and custom metadata. Everything here belongs to this workspace and can be changed without code changes."
      />
      {!loading && !canManageTaxonomy && (
        <Banner tone="neutral" icon={<Lock />} className="mb-6" title="Read-only">
          Only workspace admins can change the taxonomy. You can still classify documents from the document pages.
        </Banner>
      )}
      <Tabs value={tab} onValueChange={(t) => setParams((p) => { const n = new URLSearchParams(p); if (t === "domains") n.delete("tab"); else n.set("tab", t); return n; }, { replace: true })}>
        <TabsList className="mb-6">
          <TabsTrigger value="domains"><FolderTree /> Knowledge domains</TabsTrigger>
          {canManageTaxonomy && <TabsTrigger value="templates"><LayoutTemplate /> Templates</TabsTrigger>}
          <TabsTrigger value="types"><Shapes /> Document types</TabsTrigger>
          <TabsTrigger value="fields"><SlidersHorizontal /> Metadata fields</TabsTrigger>
        </TabsList>
        <TabsContent value="domains"><DomainsTab canEdit={canManageTaxonomy} /></TabsContent>
        {canManageTaxonomy && <TabsContent value="templates"><TemplatesTab /></TabsContent>}
        <TabsContent value="types"><DocumentTypesTab canEdit={canManageTaxonomy} /></TabsContent>
        <TabsContent value="fields"><MetadataFieldsTab canEdit={canManageTaxonomy} /></TabsContent>
      </Tabs>
    </>
  );
}

// =========================================================================== domains

function DomainsTab({ canEdit }: { canEdit: boolean }) {
  const query = useDomains();
  const [editing, setEditing] = React.useState<{ domain?: DomainOut; parentId?: string | null } | null>(null);
  const [deleting, setDeleting] = React.useState<DomainOut | null>(null);
  const update = useTaxonomyMutation(({ id, body }: { id: string; body: Parameters<typeof api.updateDomain>[1] }) => api.updateDomain(id, body));
  const reorder = useTaxonomyMutation(({ parentId, ids }: { parentId: string | null; ids: string[] }) => api.reorderDomains(parentId, ids));
  const remove = useTaxonomyMutation((id: string) => api.deleteDomain(id));
  const domains = query.data?.domains ?? [];

  const toggle = async (d: DomainOut) => {
    try {
      await update.mutateAsync({ id: d.id, body: { enabled: !d.enabled } });
      toast.success(`${d.enabled ? "Disabled" : "Enabled"} ${d.name}`, {
        description: d.enabled ? "Existing classifications are kept; it can't be assigned to more documents." : undefined,
      });
    } catch (err) {
      toast.error(`Couldn't update ${d.name}`, { description: <ApiErrorText error={err} /> });
    }
  };

  const move = async (d: DomainOut, delta: -1 | 1) => {
    const siblings = domains.filter((x) => x.parent_id === d.parent_id);
    const i = siblings.findIndex((x) => x.id === d.id);
    const j = i + delta;
    if (j < 0 || j >= siblings.length) return;
    const ids = siblings.map((x) => x.id);
    [ids[i], ids[j]] = [ids[j], ids[i]];
    try {
      await reorder.mutateAsync({ parentId: d.parent_id, ids });
    } catch (err) {
      toast.error("Couldn't reorder", { description: <ApiErrorText error={err} /> });
    }
  };

  return (
    <SectionCard
      title="Knowledge domains"
      description="Areas of knowledge a document can belong to. A document can be in several domains; subdomains can be nested."
      actions={canEdit ? <Button size="sm" onClick={() => setEditing({ parentId: null })}><Plus /> Add domain</Button> : undefined}
      flush
    >
      {query.isError ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} compact />
      ) : query.isLoading ? (
        <div className="space-y-2 px-5 pb-5">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-12" />)}</div>
      ) : domains.length === 0 ? (
        <EmptyState
          compact
          icon={<FolderTree />}
          title="No knowledge domains yet"
          description={canEdit ? "Add your own domains, or start from the templates." : "An admin hasn't set up any domains yet."}
          action={canEdit ? <Button variant="outline" size="sm" asChild><Link to="?tab=templates"><LayoutTemplate /> Browse templates</Link></Button> : undefined}
        />
      ) : (
        <ul aria-label="Knowledge domains" className="divide-y divide-border border-t border-border">
          {domains.map((d) => {
            const siblings = domains.filter((x) => x.parent_id === d.parent_id);
            const index = siblings.findIndex((x) => x.id === d.id);
            return (
              <li key={d.id} className={cn("flex items-start gap-3 py-3 pr-4", !d.effective_enabled && "bg-subtle/50")} style={{ paddingLeft: `${20 + (d.depth - 1) * 24}px` }}>
                <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", d.depth === 1 ? "bg-brand" : "bg-border-strong")} aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className={cn("text-[13.5px] font-medium", d.effective_enabled ? "text-ink" : "text-ink-muted")}>{d.name}</span>
                    <code className="font-mono text-[11px] text-ink-faint">{d.key}</code>
                    {!d.enabled && <Badge size="sm" variant="muted"><Ban /> Disabled</Badge>}
                    {d.enabled && !d.effective_enabled && <Badge size="sm" variant="muted">Parent disabled</Badge>}
                    {d.external_id && <Badge size="sm" variant="outline" title="External ID">{d.external_id}</Badge>}
                  </div>
                  {d.description && <p className="mt-0.5 text-[12.5px] text-ink-muted">{d.description}</p>}
                  {d.aliases.length > 0 && (
                    <p className="mt-1 text-[12px] text-ink-muted">Also known as: {d.aliases.join(", ")}</p>
                  )}
                </div>
                <span className="shrink-0 pt-0.5 text-[12px] text-ink-muted tabular">{pluralize(d.document_count, "document")}</span>
                {canEdit && (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${d.name}`}><MoreHorizontal /></Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onSelect={() => setEditing({ domain: d })}><Pencil /> Edit…</DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => setEditing({ parentId: d.id })} disabled={d.depth >= (query.data?.max_depth ?? 5)}>
                        <ListPlus /> Add subdomain…
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => move(d, -1)} disabled={index <= 0}><ArrowUp /> Move up</DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => move(d, 1)} disabled={index >= siblings.length - 1}><ArrowDown /> Move down</DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => toggle(d)}>{d.enabled ? <><Ban /> Disable</> : <><CheckCircle2 /> Enable</>}</DropdownMenuItem>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem tone="danger" onSelect={() => setDeleting(d)}><Trash2 /> Delete…</DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {editing && (
        <DomainDialog
          key={editing.domain?.id ?? `new-${editing.parentId ?? "root"}`}
          domain={editing.domain}
          parentId={editing.parentId ?? null}
          domains={domains}
          onClose={() => setEditing(null)}
        />
      )}
      <ConfirmDeleteDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.name ?? "domain"}?`}
        description="Only unused domains can be deleted. If documents are assigned to it or it has subdomains, reclassify or move them first, or disable the domain instead."
        onConfirm={async () => {
          await remove.mutateAsync(deleting!.id);
          toast.success(`Deleted ${deleting!.name}`);
        }}
      />
    </SectionCard>
  );
}

function DomainDialog({ domain, parentId, domains, onClose }: {
  domain?: DomainOut;
  parentId: string | null;
  domains: DomainOut[];
  onClose: () => void;
}) {
  const [name, setName] = React.useState(domain?.name ?? "");
  const [key, setKey] = React.useState(domain?.key ?? "");
  const [description, setDescription] = React.useState(domain?.description ?? "");
  const [aliases, setAliases] = React.useState((domain?.aliases ?? []).join(", "));
  const [parent, setParent] = React.useState<string>(domain ? domain.parent_id ?? NONE : parentId ?? NONE);
  const [externalId, setExternalId] = React.useState(domain?.external_id ?? "");
  const [error, setError] = React.useState<unknown>(null);
  const save = useTaxonomyMutation(async () => {
    const body = {
      name: name.trim(), description: description.trim() || null, aliases: parseList(aliases),
      parent_id: parent === NONE ? null : parent, external_id: externalId.trim() || null,
    };
    return domain
      ? api.updateDomain(domain.id, { ...body, key: key.trim() || undefined })
      : api.createDomain({ ...body, key: key.trim() || null, enabled: true });
  });
  const exclude = domain ? descendantIds(domains, domain.id) : new Set<string>();
  const parentName = domains.find((d) => d.id === parentId)?.name;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const saved = await save.mutateAsync(undefined);
      toast.success(domain ? `Saved ${saved.name}` : `Added ${saved.name}`);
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
            <DialogTitle>{domain ? `Edit ${domain.name}` : parentName ? `Add a subdomain to ${parentName}` : "Add a knowledge domain"}</DialogTitle>
            <DialogDescription>Renaming or moving a domain never changes documents or re-indexes anything: classifications refer to the domain itself.</DialogDescription>
          </DialogHeader>
          <div className="grid max-h-[60dvh] gap-4 overflow-y-auto px-6 py-5 sm:grid-cols-2">
            <FormField label="Name" htmlFor="domain-name" className="sm:col-span-2">
              <Input id="domain-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required autoFocus />
            </FormField>
            <FormField label="Parent" hint="Nest it under another domain, or keep it top-level.">
              <Select
                ariaLabel="Parent domain"
                value={parent}
                onValueChange={setParent}
                options={[{ value: NONE, label: "Top level" }, ...domainOptions(domains, { exclude })]}
                className="w-full"
              />
            </FormField>
            <FormField label="Key" htmlFor="domain-key" hint={domain ? "Stable identifier used by integrations." : "Optional; derived from the name."}>
              <Input id="domain-key" value={key} onChange={(e) => setKey(e.target.value)} maxLength={64} placeholder="e.g. data_platform" className="font-mono" />
            </FormField>
            <FormField label="Description" htmlFor="domain-description" className="sm:col-span-2">
              <Textarea id="domain-description" value={description} onChange={(e) => setDescription(e.target.value)} rows={3} maxLength={2000} />
            </FormField>
            <FormField label="Aliases" htmlFor="domain-aliases" hint="Comma-separated alternative names.">
              <Input id="domain-aliases" value={aliases} onChange={(e) => setAliases(e.target.value)} />
            </FormField>
            <FormField label="External ID" htmlFor="domain-external" hint="Optional ID in another system.">
              <Input id="domain-external" value={externalId} onChange={(e) => setExternalId(e.target.value)} maxLength={255} />
            </FormField>
            {error != null && <div className="sm:col-span-2"><DialogError error={error} /></div>}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>Cancel</Button>
            <Button type="submit" disabled={save.isPending || !name.trim()}>{domain ? "Save changes" : "Add domain"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// =========================================================================== templates

const TEMPLATE_STATUS: Record<DomainTemplate["status"], { label: string; variant: "brand" | "outline" | "muted" }> = {
  applied: { label: "In use", variant: "brand" },
  partial: { label: "Partly in use", variant: "outline" },
  not_applied: { label: "Not in use", variant: "muted" },
};

function TemplatesTab() {
  const query = useTemplates();
  const apply = useTaxonomyMutation((keys: string[]) => api.applyTemplates(keys));

  const run = async (t: DomainTemplate) => {
    try {
      const result = await apply.mutateAsync([t.key]);
      const skipped = result.skipped.length ? `; ${pluralize(result.skipped.length, "entry", "entries")} skipped (name already used)` : "";
      toast.success(`${t.name}: ${pluralize(result.created.length, "domain")} added${skipped}`);
    } catch (err) {
      toast.error(`Couldn't apply ${t.name}`, { description: <ApiErrorText error={err} /> });
    }
  };

  return (
    <div className="space-y-4">
      <p className="max-w-3xl text-[13px] text-ink-muted">
        Starter templates are optional starting points, not fixed categories. Applying one adds only the domains this workspace
        doesn't have yet; existing domains, including renamed or reorganised ones, are never changed.
      </p>
      {query.isError ? (
        <Card><ErrorState error={query.error} onRetry={() => query.refetch()} /></Card>
      ) : !query.data ? (
        <div className="grid gap-4 md:grid-cols-2">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-52" />)}</div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2" aria-label="Domain templates">
          {query.data.templates.map((t) => {
            const status = TEMPLATE_STATUS[t.status];
            return (
              <Card key={t.key} className="flex flex-col px-5 py-4">
                <div className="flex items-start justify-between gap-3">
                  <h3 className="text-[14px] font-semibold text-ink">{t.name}</h3>
                  <Badge size="sm" variant={status.variant}>{status.label}</Badge>
                </div>
                <p className="mt-1 text-[12.5px] text-ink-muted">{t.description}</p>
                <ul className="mt-3 flex-1 space-y-1 text-[12.5px] text-ink-secondary">
                  {t.subdomains.map((s) => <li key={s.key} className="flex gap-2"><span aria-hidden className="text-ink-faint">└</span>{s.name}</li>)}
                </ul>
                <div className="mt-4 flex items-center justify-between gap-3">
                  <span className="text-[12px] text-ink-muted tabular">{t.nodes_present} of {t.nodes_total} in this workspace</span>
                  <Button size="sm" variant={t.status === "applied" ? "outline" : "default"} disabled={t.status === "applied" || apply.isPending} onClick={() => run(t)}>
                    {t.status === "partial" ? "Add missing" : t.status === "applied" ? "Applied" : "Apply template"}
                  </Button>
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}

// =========================================================================== document types

function DocumentTypesTab({ canEdit }: { canEdit: boolean }) {
  const query = useDocumentTypes();
  const [editing, setEditing] = React.useState<DocumentTypeOut | "new" | null>(null);
  const [deleting, setDeleting] = React.useState<DocumentTypeOut | null>(null);
  const remove = useTaxonomyMutation((id: string) => api.deleteDocumentType(id));
  const types = query.data?.document_types ?? [];
  return (
    <SectionCard
      title="Document types"
      description="What kind of document it is: a policy, a runbook, a design document… Independent of the knowledge domains it belongs to."
      actions={canEdit ? <Button size="sm" onClick={() => setEditing("new")}><Plus /> Add type</Button> : undefined}
      flush
    >
      {query.isError ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} compact />
      ) : query.isLoading ? (
        <div className="px-5 pb-5"><Skeleton className="h-40" /></div>
      ) : types.length === 0 ? (
        <EmptyState compact icon={<Shapes />} title="No document types" description={canEdit ? "Add the types your organisation uses." : undefined} />
      ) : (
        <Table aria-label="Document types">
          <TableHeader>
            <TableRow>
              <TableHead>Type</TableHead>
              <TableHead className="hidden md:table-cell">Description</TableHead>
              <TableHead className="text-right">Documents</TableHead>
              <TableHead>Status</TableHead>
              {canEdit && <TableHead className="w-24"><span className="sr-only">Actions</span></TableHead>}
            </TableRow>
          </TableHeader>
          <TableBody>
            {types.map((t) => (
              <TableRow key={t.id}>
                <TableCell>
                  <div className="font-medium text-ink">{t.name}</div>
                  <code className="font-mono text-[11px] text-ink-faint">{t.key}</code>
                  {t.aliases.length > 0 && <div className="text-[12px] text-ink-muted">Also: {t.aliases.join(", ")}</div>}
                </TableCell>
                <TableCell className="hidden max-w-md text-[12.5px] text-ink-muted md:table-cell">{t.description}</TableCell>
                <TableCell className="text-right tabular">{formatNumber(t.document_count)}</TableCell>
                <TableCell>{t.enabled ? <Badge size="sm" variant="outline">Enabled</Badge> : <Badge size="sm" variant="muted"><Ban /> Disabled</Badge>}</TableCell>
                {canEdit && (
                  <TableCell className="text-right">
                    <Button variant="ghost" size="icon-sm" aria-label={`Edit ${t.name}`} onClick={() => setEditing(t)}><Pencil /></Button>
                    <Button variant="ghost" size="icon-sm" aria-label={`Delete ${t.name}`} onClick={() => setDeleting(t)}><Trash2 /></Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      {editing && <DocumentTypeDialog key={editing === "new" ? "new" : editing.id} type={editing === "new" ? undefined : editing} onClose={() => setEditing(null)} />}
      <ConfirmDeleteDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.name ?? "document type"}?`}
        description="Only types no document uses can be deleted. Disable it instead to stop new use while keeping existing documents as they are."
        onConfirm={async () => {
          await remove.mutateAsync(deleting!.id);
          toast.success(`Deleted ${deleting!.name}`);
        }}
      />
    </SectionCard>
  );
}

function DocumentTypeDialog({ type, onClose }: { type?: DocumentTypeOut; onClose: () => void }) {
  const [name, setName] = React.useState(type?.name ?? "");
  const [key, setKey] = React.useState(type?.key ?? "");
  const [description, setDescription] = React.useState(type?.description ?? "");
  const [aliases, setAliases] = React.useState((type?.aliases ?? []).join(", "));
  const [enabled, setEnabled] = React.useState(type?.enabled ?? true);
  const [error, setError] = React.useState<unknown>(null);
  const save = useTaxonomyMutation(async () => {
    const body = { name: name.trim(), description: description.trim() || null, aliases: parseList(aliases), enabled };
    return type ? api.updateDocumentType(type.id, { ...body, key: key.trim() || undefined }) : api.createDocumentType({ ...body, key: key.trim() || null });
  });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const saved = await save.mutateAsync(undefined);
      toast.success(type ? `Saved ${saved.name}` : `Added ${saved.name}`);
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
            <DialogTitle>{type ? `Edit ${type.name}` : "Add a document type"}</DialogTitle>
          </DialogHeader>
          <div className="grid gap-4 px-6 py-5 sm:grid-cols-2">
            <FormField label="Name" htmlFor="type-name">
              <Input id="type-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required autoFocus />
            </FormField>
            <FormField label="Key" htmlFor="type-key" hint={type ? undefined : "Optional; derived from the name."}>
              <Input id="type-key" value={key} onChange={(e) => setKey(e.target.value)} maxLength={64} className="font-mono" />
            </FormField>
            <FormField label="Description" htmlFor="type-description" className="sm:col-span-2">
              <Textarea id="type-description" value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={2000} />
            </FormField>
            <FormField label="Aliases" htmlFor="type-aliases" hint="Comma-separated." className="sm:col-span-2">
              <Input id="type-aliases" value={aliases} onChange={(e) => setAliases(e.target.value)} />
            </FormField>
            <label className="flex items-center gap-2 text-[13px] text-ink sm:col-span-2">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} className="size-4 accent-[var(--color-brand)]" />
              Enabled (can be assigned to documents)
            </label>
            {error != null && <div className="sm:col-span-2"><DialogError error={error} /></div>}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>Cancel</Button>
            <Button type="submit" disabled={save.isPending || !name.trim()}>{type ? "Save changes" : "Add type"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// =========================================================================== metadata fields

const FIELD_TYPES: MetadataFieldType[] = ["string", "text", "number", "boolean", "date", "enum", "url"];

function MetadataFieldsTab({ canEdit }: { canEdit: boolean }) {
  const query = useMetadataFields();
  const [editing, setEditing] = React.useState<MetadataFieldOut | "new" | null>(null);
  const [deleting, setDeleting] = React.useState<MetadataFieldOut | null>(null);
  const remove = useTaxonomyMutation((id: string) => api.deleteMetadataField(id));
  const fields = query.data?.fields ?? [];
  return (
    <SectionCard
      title="Custom metadata fields"
      description="Extra document properties this workspace tracks, such as an owner or a review date. Values are edited on each document."
      actions={canEdit ? <Button size="sm" onClick={() => setEditing("new")}><Plus /> Add field</Button> : undefined}
      flush
    >
      {query.isError ? (
        <ErrorState error={query.error} onRetry={() => query.refetch()} compact />
      ) : query.isLoading ? (
        <div className="px-5 pb-5"><Skeleton className="h-40" /></div>
      ) : fields.length === 0 ? (
        <EmptyState compact icon={<Tags />} title="No custom fields yet" description={canEdit ? "Add fields for the properties your organisation tracks." : undefined} />
      ) : (
        <Table aria-label="Metadata fields">
          <TableHeader>
            <TableRow>
              <TableHead>Field</TableHead>
              <TableHead>Type</TableHead>
              <TableHead className="text-right">Documents</TableHead>
              <TableHead>Status</TableHead>
              {canEdit && <TableHead className="w-24"><span className="sr-only">Actions</span></TableHead>}
            </TableRow>
          </TableHeader>
          <TableBody>
            {fields.map((f) => (
              <TableRow key={f.id}>
                <TableCell>
                  <div className="font-medium text-ink">{f.label}</div>
                  <code className="font-mono text-[11px] text-ink-faint">{f.key}</code>
                  {f.description && <div className="text-[12px] text-ink-muted">{f.description}</div>}
                </TableCell>
                <TableCell>
                  {FIELD_TYPE_LABEL[f.field_type] ?? f.field_type}
                  {f.options && <div className="text-[12px] text-ink-muted">{f.options.join(" · ")}</div>}
                </TableCell>
                <TableCell className="text-right tabular">{formatNumber(f.document_count)}</TableCell>
                <TableCell>{f.enabled ? <Badge size="sm" variant="outline">Enabled</Badge> : <Badge size="sm" variant="muted"><Ban /> Disabled</Badge>}</TableCell>
                {canEdit && (
                  <TableCell className="text-right">
                    <Button variant="ghost" size="icon-sm" aria-label={`Edit ${f.label}`} onClick={() => setEditing(f)}><Pencil /></Button>
                    <Button variant="ghost" size="icon-sm" aria-label={`Delete ${f.label}`} onClick={() => setDeleting(f)}><Trash2 /></Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      {editing && <MetadataFieldDialog key={editing === "new" ? "new" : editing.id} field={editing === "new" ? undefined : editing} onClose={() => setEditing(null)} />}
      <ConfirmDeleteDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.label ?? "field"}?`}
        description="Only fields without values can be deleted. Clear the values on the documents first, or disable the field."
        onConfirm={async () => {
          await remove.mutateAsync(deleting!.id);
          toast.success(`Deleted ${deleting!.label}`);
        }}
      />
    </SectionCard>
  );
}

function MetadataFieldDialog({ field, onClose }: { field?: MetadataFieldOut; onClose: () => void }) {
  const [label, setLabel] = React.useState(field?.label ?? "");
  const [key, setKey] = React.useState(field?.key ?? "");
  const [type, setType] = React.useState<MetadataFieldType>(field?.field_type ?? "string");
  const [options, setOptions] = React.useState((field?.options ?? []).join(", "));
  const [description, setDescription] = React.useState(field?.description ?? "");
  const [enabled, setEnabled] = React.useState(field?.enabled ?? true);
  const [error, setError] = React.useState<unknown>(null);
  const save = useTaxonomyMutation(async () => {
    const body = {
      label: label.trim(), field_type: type, description: description.trim() || null, enabled,
      options: type === "enum" ? parseList(options) : null,
    };
    return field ? api.updateMetadataField(field.id, { ...body, key: key.trim() || undefined }) : api.createMetadataField({ ...body, key: key.trim() || null });
  });
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const saved = await save.mutateAsync(undefined);
      toast.success(field ? `Saved ${saved.label}` : `Added ${saved.label}`);
      onClose();
    } catch (err) {
      setError(err);
    }
  };
  const inUse = (field?.document_count ?? 0) > 0;
  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent>
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{field ? `Edit ${field.label}` : "Add a metadata field"}</DialogTitle>
          </DialogHeader>
          <div className="grid gap-4 px-6 py-5 sm:grid-cols-2">
            <FormField label="Label" htmlFor="field-label">
              <Input id="field-label" value={label} onChange={(e) => setLabel(e.target.value)} maxLength={120} required autoFocus />
            </FormField>
            <FormField label="Key" htmlFor="field-key" hint={field ? undefined : "Optional; derived from the label."}>
              <Input id="field-key" value={key} onChange={(e) => setKey(e.target.value)} maxLength={64} className="font-mono" />
            </FormField>
            <FormField label="Type" hint={inUse ? "The type can't change while documents have values." : undefined}>
              <Select
                ariaLabel="Field type"
                value={type}
                onValueChange={(v) => setType(v as MetadataFieldType)}
                options={FIELD_TYPES.map((t) => ({ value: t, label: FIELD_TYPE_LABEL[t] }))}
                className="w-full"
                disabled={inUse}
              />
            </FormField>
            {type === "enum" && (
              <FormField label="Options" htmlFor="field-options" hint="Comma-separated allowed values.">
                <Input id="field-options" value={options} onChange={(e) => setOptions(e.target.value)} required />
              </FormField>
            )}
            <FormField label="Description" htmlFor="field-description" className="sm:col-span-2">
              <Textarea id="field-description" value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={2000} />
            </FormField>
            <label className="flex items-center gap-2 text-[13px] text-ink sm:col-span-2">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} className="size-4 accent-[var(--color-brand)]" />
              Enabled (values can be set on documents)
            </label>
            {error != null && <div className="sm:col-span-2"><DialogError error={error} /></div>}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>Cancel</Button>
            <Button type="submit" disabled={save.isPending || !label.trim()}>{field ? "Save changes" : "Add field"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
