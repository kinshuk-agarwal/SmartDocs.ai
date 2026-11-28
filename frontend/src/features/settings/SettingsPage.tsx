import { KeyRound } from "lucide-react";
import { Link } from "react-router";

import { ErrorState, KeyValueList, PageHeader, SectionCard, Unavailable } from "@/components/common";
import { Badge, Skeleton } from "@/components/ui/primitives";
import { formatBytes } from "@/lib/format";
import { useSystemInfo, useViewer } from "@/lib/hooks";
import { ROLE_LABEL } from "../auth/UserMenu";

export function SettingsPage() {
  const system = useSystemInfo();
  const canManageUsers = useViewer().can("manage_users");
  const s = system.data;
  return (
    <>
      <PageHeader
        title="Settings"
        description="Configuration reported by the server. It is set in the backend environment (.env) and is read-only here."
      />
      {system.isError ? <ErrorState error={system.error} onRetry={() => system.refetch()} /> : !s ? <Skeleton className="h-96" /> : (
        <div className="grid gap-6 lg:grid-cols-2">
          <SectionCard title="Workspace">
            <KeyValueList items={[
              { label: "Workspace", value: <span className="capitalize">{s.tenant_id}</span> },
              { label: "Name", value: s.viewer?.tenant_name ?? s.tenant_id },
              { label: "Signed in as", value: s.viewer?.actor },
              { label: "Your role", value: s.viewer ? ROLE_LABEL[s.viewer.role] : "—" },
              { label: "Your knowledge access", value: s.viewer?.all_domains ? "All documents" : "Own uploads and documents shared with you" },
              { label: "Ingestion", value: <Badge variant="muted" size="sm">{s.ingestion_mode}</Badge> },
              { label: "API version", value: s.app_version, mono: true },
            ]} />
          </SectionCard>
          <SectionCard title="Models">
            <KeyValueList items={[
              { label: "Embedding provider", value: s.embedding_provider },
              { label: "Embedding model", value: s.embedding_model, mono: true },
              { label: "Answer provider", value: s.llm_provider },
              { label: "Answer model", value: s.llm_model, mono: true },
            ]} />
          </SectionCard>
          <SectionCard title="Index">
            <KeyValueList items={[
              { label: "Collection", value: s.collection, mono: true },
              { label: "Index version", value: s.index_version, mono: true },
              { label: "Chunking strategy", value: s.chunking_strategy, mono: true },
            ]} />
          </SectionCard>
          <SectionCard title="Chunking" description="Sizes are approximate tokens (words and punctuation).">
            <KeyValueList items={!s.chunking ? [] : s.chunking.mode === "parent_child" ? [
              { label: "Mode", value: "Parent-child" },
              { label: "Section (parent) size", value: `~${s.chunking.parent_tokens} tokens` },
              { label: "Section overlap", value: `${s.chunking.parent_overlap_tokens} tokens` },
              { label: "Passage (child) size", value: `~${s.chunking.child_tokens} tokens` },
              { label: "Passage overlap", value: `${s.chunking.child_overlap_tokens} tokens` },
              { label: "Embedded", value: "Passages only" },
            ] : [
              { label: "Mode", value: "Flat" },
              { label: "Chunk size", value: `${s.chunking.flat_chunk_size} characters` },
              { label: "Overlap", value: `${s.chunking.flat_chunk_overlap} characters` },
            ]} />
          </SectionCard>
          <SectionCard title="Limits">
            <KeyValueList items={[
              { label: "Max file size", value: formatBytes(s.limits.max_upload_bytes) },
              { label: "Files per upload", value: s.limits.max_files_per_request },
              { label: "Supported types", value: s.limits.supported_extensions.join(", ") },
              { label: "Max top-k", value: s.limits.max_top_k },
              { label: "Default top-k", value: s.limits.default_top_k },
            ]} />
          </SectionCard>
          <div className="grid gap-4 sm:grid-cols-3 lg:col-span-2">
            <SectionCard title="Members & access">
              <p className="text-[13px] text-ink-muted">
                {canManageUsers ? <>Add members, assign roles and grant knowledge domains under <Link to="/members" className="text-brand hover:underline">Members</Link>.</>
                  : "Roles and knowledge-domain access are managed by your workspace admins."}
              </p>
            </SectionCard>
            <SectionCard title="Authentication">
              <p className="text-[13px] text-ink-muted">Local accounts with passwords. Sessions end when idle or after a fixed time, and on sign-out or password change.</p>
            </SectionCard>
            <Unavailable icon={<KeyRound />} title="Editable configuration" description="Models and limits are changed in the server environment, then the API is restarted." />
          </div>
        </div>
      )}
    </>
  );
}
