/**
 * API contract types for the endpoints implemented in M0.
 * Mirrors apps/api/app/modules/system/schemas.py. From M1 these are planned to be
 * generated from the OpenAPI schema into packages/shared-types.
 */

export type CheckStatus = "ok" | "unavailable";

export interface HealthResponse {
  status: "ok";
}

export interface ReadinessResponse {
  status: "ready" | "not_ready";
  checks: {
    database: CheckStatus;
    redis: CheckStatus;
  };
}

export interface SystemInfoResponse {
  name: string;
  version: string;
  api_version: string;
  environment: string;
}

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details: unknown[];
    request_id: string;
  };
}
