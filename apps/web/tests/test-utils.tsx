import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";

import { routes } from "@/app/routes";

export interface MockResponse {
  status: number;
  body: unknown;
}

/** Stub global fetch so that each API path returns a fixed response. */
export function mockApi(responses: Record<string, MockResponse | "network-error">) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const path = new URL(url, "http://localhost").pathname;
    const response = responses[path];
    if (response === undefined) throw new Error(`Unexpected request to ${path}`);
    if (response === "network-error") throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(response.body), {
      status: response.status,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export const healthyApi = {
  "/api/v1/health": { status: 200, body: { status: "ok" } },
  "/api/v1/health/ready": {
    status: 200,
    body: { status: "ready", checks: { database: "ok", database_security: "ok", redis: "ok" } },
  },
  "/api/v1/system/info": {
    status: 200,
    body: { name: "Larkova Agency OS", version: "0.1.0", api_version: "v1", environment: "development" },
  },
} satisfies Record<string, MockResponse>;

export function renderApp(initialPath = "/dashboard") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchInterval: false } },
  });
  const router = createMemoryRouter(routes, { initialEntries: [initialPath] });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...view, router };
}
