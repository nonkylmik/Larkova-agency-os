import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { ErrorState } from "@/components/ErrorState";
import { Skeleton } from "@/components/ui/skeleton";
import { useSession } from "@/hooks/use-session";

/** Client-side route guard. The API independently rejects every unauthenticated request. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const session = useSession();
  const location = useLocation();

  if (session.isPending) {
    return (
      <div className="grid min-h-dvh place-items-center bg-background" aria-busy="true" aria-label="Loading session">
        <Skeleton className="h-8 w-48" />
      </div>
    );
  }
  if (session.isError) {
    return (
      <div className="grid min-h-dvh place-items-center bg-background px-4">
        <ErrorState title="Cannot verify your session" message="The Larkova API could not be reached."
                    onRetry={() => void session.refetch()} />
      </div>
    );
  }
  if (!session.data) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return children;
}
