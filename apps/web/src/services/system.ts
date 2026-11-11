import { apiGet } from "@/services/api-client";
import type { HealthResponse, ReadinessResponse, SystemInfoResponse } from "@/types/api";

export const systemService = {
  getHealth: (signal?: AbortSignal) => apiGet<HealthResponse>("/health", { signal }),

  /** 503 means "not ready" and still carries a valid readiness report. */
  getReadiness: (signal?: AbortSignal) =>
    apiGet<ReadinessResponse>("/health/ready", { signal, acceptStatuses: [503] }),

  getSystemInfo: (signal?: AbortSignal) => apiGet<SystemInfoResponse>("/system/info", { signal }),
};
