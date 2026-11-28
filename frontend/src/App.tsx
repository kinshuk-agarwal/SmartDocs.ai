import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { Compass } from "lucide-react";
import * as React from "react";
import { createBrowserRouter, Link, Navigate, RouterProvider, type RouteObject, useRouteError } from "react-router";
import { Toaster } from "sonner";

import { EmptyState, PageHeader } from "./components/common";
import { AppShell } from "./components/layout/AppShell";
import { Button } from "./components/ui/button";
import { TooltipProvider } from "./components/ui/overlays";
import { Card, Skeleton } from "./components/ui/primitives";
import { AskSessionProvider } from "./features/ask/session";
import { HomeRoute, RequireAuth, RequirePermission } from "./features/auth/guards";
import { LoginPage } from "./features/auth/LoginPage";
import { createQueryClient } from "./lib/hooks";

function NotFoundPage() {
  return (
    <>
      <PageHeader title="Page not found" />
      <Card>
        <EmptyState icon={<Compass />} title="There's nothing at this address" action={<Button variant="outline" asChild><Link to="/">Go to overview</Link></Button>} />
      </Card>
    </>
  );
}

// Each screen is its own chunk, so the first load only pulls in the page being opened.
const OverviewPage = React.lazy(() => import("./features/dashboard/OverviewPage").then((m) => ({ default: m.OverviewPage })));
const AskPage = React.lazy(() => import("./features/ask/AskPage").then((m) => ({ default: m.AskPage })));
const DocumentsPage = React.lazy(() => import("./features/documents/DocumentsPage").then((m) => ({ default: m.DocumentsPage })));
const DocumentDetailPage = React.lazy(() => import("./features/documents/DocumentDetailPage").then((m) => ({ default: m.DocumentDetailPage })));
const PipelinePage = React.lazy(() => import("./features/pipeline/PipelinePage").then((m) => ({ default: m.PipelinePage })));
const JobDetailPage = React.lazy(() => import("./features/pipeline/JobDetailPage").then((m) => ({ default: m.JobDetailPage })));
const ActivityPage = React.lazy(() => import("./features/activity/ActivityPage").then((m) => ({ default: m.ActivityPage })));
const SystemHealthPage = React.lazy(() => import("./features/system/SystemHealthPage").then((m) => ({ default: m.SystemHealthPage })));
const SettingsPage = React.lazy(() => import("./features/settings/SettingsPage").then((m) => ({ default: m.SettingsPage })));
const MembersPage = React.lazy(() => import("./features/members/MembersPage").then((m) => ({ default: m.MembersPage })));
const HistoryPage = React.lazy(() => import("./features/history/HistoryPage").then((m) => ({ default: m.HistoryPage })));
const EvaluationPage = React.lazy(() => import("./features/evaluation/EvaluationPage").then((m) => ({ default: m.EvaluationPage })));
const TaxonomyPage = React.lazy(() => import("./features/taxonomy/TaxonomyPage").then((m) => ({ default: m.TaxonomyPage })));

function PageFallback() {
  return (
    <div aria-label="Loading page" aria-busy="true">
      <Skeleton className="mb-3 h-9 w-72 max-w-full" />
      <Skeleton className="mb-8 h-4 w-96 max-w-full" />
      <Skeleton className="h-72" />
    </div>
  );
}

function Titled({ title, children }: { title: string; children: React.ReactNode }) {
  React.useEffect(() => {
    document.title = `${title} · SmartDocs.ai`;
  }, [title]);
  return <React.Suspense fallback={<PageFallback />}>{children}</React.Suspense>;
}

/** Last-resort boundary for render errors: keeps the shell and never shows a stack trace. */
function RouteError() {
  const error = useRouteError();
  React.useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <div className="flex min-h-dvh items-center justify-center bg-background p-6">
      <Card className="w-full max-w-md">
        <EmptyState
          icon={<Compass />}
          title="This page failed to load"
          description="An unexpected error occurred in the interface. Reloading usually fixes it."
          action={<Button onClick={() => window.location.reload()}>Reload</Button>}
        />
      </Card>
    </div>
  );
}

export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage />, errorElement: <RouteError /> },
  {
    // Every page below needs a session; each declares the permission it needs. The API enforces the
    // same rules, so these only decide what to render.
    element: <RequireAuth><AppShell /></RequireAuth>,
    errorElement: <RouteError />,
    children: [
      { index: true, element: <Titled title="Overview"><HomeRoute overview={<OverviewPage />} /></Titled> },
      { path: "ask", element: <Titled title="Ask"><RequirePermission permission="use_assistant"><AskPage /></RequirePermission></Titled> },
      { path: "history", element: <Titled title="History"><RequirePermission permission="view_own_history"><HistoryPage /></RequirePermission></Titled> },
      { path: "documents", element: <Titled title="Documents"><RequirePermission permission="read_documents"><DocumentsPage /></RequirePermission></Titled> },
      { path: "documents/:documentId", element: <Titled title="Document"><RequirePermission permission="read_documents"><DocumentDetailPage /></RequirePermission></Titled> },
      { path: "pipeline", element: <Titled title="Pipeline"><RequirePermission permission="view_ingestion"><PipelinePage /></RequirePermission></Titled> },
      { path: "pipeline/jobs/:jobId", element: <Titled title="Job"><RequirePermission permission="view_ingestion"><JobDetailPage /></RequirePermission></Titled> },
      { path: "system", element: <Titled title="System health"><RequirePermission permission="view_analytics"><SystemHealthPage /></RequirePermission></Titled> },
      // The former Index & Storage page: its checks now live in the Chroma component of System health.
      { path: "index", element: <Navigate to="/system?component=chroma" replace /> },
      { path: "evaluation", element: <Titled title="Evaluation"><RequirePermission permission="view_analytics"><EvaluationPage /></RequirePermission></Titled> },
      { path: "taxonomy", element: <Titled title="Taxonomy"><RequirePermission permission="manage_taxonomy_content"><TaxonomyPage /></RequirePermission></Titled> },
      { path: "activity", element: <Titled title="Activity"><RequirePermission permission="manage_users"><ActivityPage /></RequirePermission></Titled> },
      { path: "members", element: <Titled title="Members"><RequirePermission permission="manage_users"><MembersPage /></RequirePermission></Titled> },
      { path: "settings", element: <Titled title="Settings"><SettingsPage /></Titled> },
      { path: "*", element: <Titled title="Not found"><NotFoundPage /></Titled> },
    ],
  },
];

export function Providers({ client, children }: { client: QueryClient; children: React.ReactNode }) {
  return (
    <QueryClientProvider client={client}>
      <TooltipProvider delayDuration={250}>
        <AskSessionProvider>
          {children}
          <Toaster
            position="bottom-right"
            toastOptions={{
              classNames: {
                toast: "!rounded-xl !border-border !bg-surface !text-ink !shadow-overlay !font-sans",
                description: "!text-ink-muted",
                actionButton: "!bg-brand !text-white",
              },
            }}
          />
        </AskSessionProvider>
      </TooltipProvider>
    </QueryClientProvider>
  );
}

export default function App() {
  const [client] = React.useState(createQueryClient);
  const [router] = React.useState(() => createBrowserRouter(routes));
  return (
    <Providers client={client}>
      <RouterProvider router={router} />
    </Providers>
  );
}
