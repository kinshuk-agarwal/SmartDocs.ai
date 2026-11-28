import {
  Activity, FileText, ScrollText, FlaskConical, FolderTree, History, LayoutGrid, MessageSquareText, Settings, Users, Workflow, type LucideIcon,
} from "lucide-react";

import type { PermissionName } from "@/lib/hooks";

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  end: boolean;
  /** Shown only to signed-in users whose role has this permission. */
  permission?: PermissionName;
}

export const NAV_ITEMS: readonly NavItem[] = [
  { to: "/", label: "Overview", icon: LayoutGrid, end: true, permission: "view_analytics" },
  { to: "/ask", label: "Ask", icon: MessageSquareText, end: false, permission: "use_assistant" },
  { to: "/history", label: "History", icon: History, end: false, permission: "view_own_history" },
  { to: "/documents", label: "Documents", icon: FileText, end: false, permission: "read_documents" },
  { to: "/pipeline", label: "Pipeline", icon: Workflow, end: false, permission: "view_ingestion" },
  { to: "/system", label: "System health", icon: Activity, end: false, permission: "view_analytics" },
  { to: "/evaluation", label: "Evaluation", icon: FlaskConical, end: false, permission: "view_analytics" },
  { to: "/taxonomy", label: "Taxonomy", icon: FolderTree, end: false, permission: "manage_taxonomy_content" },
  { to: "/members", label: "Members", icon: Users, end: false, permission: "manage_users" },
  { to: "/activity", label: "Activity", icon: ScrollText, end: false, permission: "manage_users" },
  { to: "/settings", label: "Settings", icon: Settings, end: false },
];
