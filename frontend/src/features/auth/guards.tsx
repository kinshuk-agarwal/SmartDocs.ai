/** Route protection. The server enforces every rule; these guards only decide what to render. */
import { useQueryClient } from "@tanstack/react-query";
import { Leaf, Lock } from "lucide-react";
import * as React from "react";
import { Link, Navigate, Outlet, useLocation, useNavigate } from "react-router";

import { EmptyState, ErrorState, PageHeader } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/primitives";
import { ApiError, UNAUTHORIZED_EVENT } from "@/lib/api/client";
import { type PermissionName, useSession, useViewer } from "@/lib/hooks";

function Splash() {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-background" aria-busy="true" aria-label="Loading">
      <span className="flex size-10 animate-pulse items-center justify-center rounded-xl bg-brand text-white"><Leaf className="size-5" /></span>
    </div>
  );
}

/** Everything inside requires a session; otherwise go to /login and come back afterwards. */
export function RequireAuth({ children }: { children?: React.ReactNode }) {
  const session = useSession();
  const location = useLocation();
  const navigate = useNavigate();
  const client = useQueryClient();

  // Any 401 from any request (expired, revoked, signed out elsewhere) ends the session here.
  React.useEffect(() => {
    const onUnauthorized = () => {
      client.clear();
      navigate(`/login?next=${encodeURIComponent(location.pathname + location.search)}&expired=1`, { replace: true });
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [client, navigate, location.pathname, location.search]);

  if (session.isLoading) return <Splash />;
  if (session.error instanceof ApiError && session.error.status === 401) {
    return <Navigate to={`/login?next=${encodeURIComponent(location.pathname + location.search)}`} replace />;
  }
  if (session.isError) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-background p-6">
        <Card className="w-full max-w-md"><ErrorState error={session.error} onRetry={() => session.refetch()} /></Card>
      </div>
    );
  }
  return <>{children ?? <Outlet />}</>;
}

export function NotAllowed() {
  return (
    <>
      <PageHeader title="Not available" />
      <Card>
        <EmptyState
          icon={<Lock />}
          title="Your role doesn't include this page"
          description="Ask a workspace admin if you need access."
          action={<Button variant="outline" asChild><Link to="/">Go to start</Link></Button>}
        />
      </Card>
    </>
  );
}

/** Renders ``children`` only when the signed-in role has ``permission``. */
export function RequirePermission({ permission, children }: { permission: PermissionName; children: React.ReactNode }) {
  const { can, loading } = useViewer();
  if (loading) return null;
  return can(permission) ? <>{children}</> : <NotAllowed />;
}

/** "/" is the analytics overview for those who may see it, otherwise the Ask workspace. */
export function HomeRoute({ overview }: { overview: React.ReactNode }) {
  const { canViewAnalytics, loading } = useViewer();
  if (loading) return null;
  return canViewAnalytics ? <>{overview}</> : <Navigate to="/ask" replace />;
}
