import { isRouteErrorResponse, useRouteError } from "react-router";

import { Wordmark } from "@/components/Wordmark";

/** Rendered when a route fails to render. Never shows stack traces to the user. */
export function RouteErrorPage() {
  const error = useRouteError();
  const message = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`
    : "Something went wrong while displaying this page.";

  if (import.meta.env.DEV) console.error(error);

  return (
    <div className="grid min-h-dvh place-items-center bg-background px-4">
      <div role="alert" className="flex max-w-md flex-col items-start gap-4">
        <Wordmark />
        <h1 className="text-xl font-semibold tracking-tight">Unexpected error</h1>
        <p className="text-sm text-muted-foreground">{message}</p>
        <a href="/dashboard" className="text-sm font-medium text-primary hover:underline">
          Reload the dashboard
        </a>
      </div>
    </div>
  );
}
