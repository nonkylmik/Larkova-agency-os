import { config } from "@/app/config";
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

export interface RequestOptions {
  signal?: AbortSignal;
  /** Non-2xx statuses whose body is a valid response rather than an error (e.g. 503 readiness). */
  acceptStatuses?: readonly number[];
}

function isErrorEnvelope(body: unknown): body is ApiErrorEnvelope {
  if (typeof body !== "object" || body === null || !("error" in body)) return false;
  const error = (body as { error: unknown }).error;
  return typeof error === "object" && error !== null && "code" in error && "message" in error;
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

export async function apiGet<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { signal, acceptStatuses = [] } = options;

  let response: Response;
  try {
    response = await fetch(`${config.apiBaseUrl}${path}`, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "network_error", "The Larkova API could not be reached.");
  }

  const body = await readJson(response);

  if (!response.ok && !acceptStatuses.includes(response.status)) {
    if (isErrorEnvelope(body)) {
      const { code, message, request_id } = body.error;
      throw new ApiError(response.status, code, message, request_id);
    }
    throw new ApiError(response.status, "http_error", `Request failed with status ${response.status}.`);
  }

  if (body === undefined) {
    throw new ApiError(response.status, "invalid_response", "The API returned an unreadable response.");
  }
  return body as T;
}
