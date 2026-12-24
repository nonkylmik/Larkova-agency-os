import createClient, { type Middleware } from "openapi-fetch";

import { config } from "@/app/config";
import type { paths } from "@/generated/api";
import type { ApiErrorEnvelope } from "@/types/api";

/** An error returned by, or while trying to reach, the Larkova API. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | undefined;

  constructor(status: number, code: string, message: string, requestId?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }

  get isNetworkError(): boolean {
    return this.status === 0;
  }
}

// --- CSRF (ADR-004) ------------------------------------------------------------
// The token lives in memory only. It is set from session responses and refreshed
// from the X-CSRF-Token header the API sends when it rotates a session.

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
let csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

const csrfMiddleware: Middleware = {
  onRequest({ request }) {
    if (csrfToken && UNSAFE_METHODS.has(request.method)) {
      request.headers.set("X-CSRF-Token", csrfToken);
    }
    return request;
  },
  onResponse({ response }) {
    const rotated = response.headers.get("X-CSRF-Token");
    if (rotated) csrfToken = rotated;
    return response;
  },
};

/** Typed client generated from the OpenAPI contract (ADR-007). Paths include /api/v1. */
export const api = createClient<paths>({
  baseUrl: config.apiOrigin,
  credentials: "same-origin",
  // Resolve fetch per call (not at import) so it can be replaced in tests.
  fetch: (request: Request) => globalThis.fetch(request),
});
api.use(csrfMiddleware);

function isErrorEnvelope(body: unknown): body is ApiErrorEnvelope {
  if (typeof body !== "object" || body === null || !("error" in body)) return false;
  const error = (body as { error: unknown }).error;
  return typeof error === "object" && error !== null && "code" in error && "message" in error;
}

interface FetchResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

export interface CallOptions {
  /** Non-2xx statuses whose body is a valid response rather than an error (e.g. 503 readiness). */
  acceptStatuses?: readonly number[];
}

/** Await an openapi-fetch call and return its data, or throw an ApiError. */
export async function call<T>(request: Promise<FetchResult<T>>, options: CallOptions = {}): Promise<T> {
  let result: FetchResult<T>;
  try {
    result = await request;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "network_error", "The Larkova API could not be reached.");
  }
  const { data, error, response } = result;

  if (response.ok) {
    if (data === undefined && response.status !== 204) {
      throw new ApiError(response.status, "invalid_response", "The API returned an unreadable response.");
    }
    return data as T;
  }
  if (options.acceptStatuses?.includes(response.status) && error !== undefined && !isErrorEnvelope(error)) {
    return error as T;
  }
  if (isErrorEnvelope(error)) {
    const { code, message, request_id } = error.error;
    throw new ApiError(response.status, code, message, request_id);
  }
  throw new ApiError(response.status, "http_error", `Request failed with status ${response.status}.`);
}
