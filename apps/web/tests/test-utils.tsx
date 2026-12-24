import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";

import { routes } from "@/app/routes";
import { setCsrfToken } from "@/services/api-client";

export interface MockResponse {
  status: number;
  body?: unknown;
  headers?: Record<string, string>;
}

export interface RecordedRequest {
  method: string;
  path: string;
  headers: Headers;
  body: string;
}

type Handler = MockResponse | "network-error" | ((request: RecordedRequest) => MockResponse);

/**
 * Stub global fetch. Keys are "/path" (any method) or "METHOD /path".
 * Returns the fetch mock and the list of requests received.
 */
export function mockApi(responses: Record<string, Handler>) {
  const requests: RecordedRequest[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : new Request(new URL(String(input), "http://localhost"), init);
    const path = new URL(request.url).pathname;
    const recorded: RecordedRequest = {
      method: request.method,
      path,
      headers: request.headers,
      body: request.method === "GET" ? "" : await request.clone().text(),
    };
    requests.push(recorded);
    const handler = responses[`${request.method} ${path}`] ?? responses[path];
    if (handler === undefined) throw new Error(`Unexpected request to ${request.method} ${path}`);
    if (handler === "network-error") throw new TypeError("Failed to fetch");
    const response = typeof handler === "function" ? handler(recorded) : handler;
    return new Response(response.body === undefined ? null : JSON.stringify(response.body), {
      status: response.status,
      headers: { "Content-Type": "application/json", ...response.headers },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return Object.assign(fetchMock, { requests });
}

export const ORG = { id: "00000000-0000-0000-0000-0000000000a1", name: "Larkova", slug: "larkova" };

export function sessionBody(role: "owner" | "admin" | "member" = "owner", permissions?: string[]) {
  const defaults: Record<string, string[]> = {
    owner: ["audit:read", "client_access:manage", "clients:archive", "clients:create", "members:manage",
            "members:read", "org:manage", "org:read", "owners:manage"],
    admin: ["audit:read", "client_access:manage", "clients:create", "members:manage", "members:read", "org:read"],
    member: ["members:read", "org:read"],
  };
  return {
    user: { id: "00000000-0000-0000-0000-0000000000u1", email: `${role}@example.com`, display_name: `Test ${role}` },
    organization: ORG,
    role,
    permissions: permissions ?? defaults[role],
    csrf_token: "csrf-test-token-0000000000000000000000",
    idle_expires_at: "2026-11-11T12:30:00Z",
    absolute_expires_at: "2026-11-12T00:00:00Z",
  };
}

export const signedOut = {
  "GET /api/v1/auth/session": {
    status: 401,
    body: { error: { code: "unauthorized", message: "Authentication required.", details: [], request_id: "r" } },
  },
} satisfies Record<string, MockResponse>;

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
  "GET /api/v1/auth/session": { status: 200, body: sessionBody("owner") },
  "GET /api/v1/clients": { status: 200, body: [] },
  "GET /api/v1/audit-logs": { status: 200, body: [] },
} satisfies Record<string, MockResponse>;

export function renderApp(initialPath = "/dashboard") {
  setCsrfToken(null);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchInterval: false } },
  });
  const router = createMemoryRouter(routes, { initialEntries: [initialPath] });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...view, router, queryClient };
}
