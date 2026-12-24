import { api, call } from "@/services/api-client";

export const systemService = {
  getHealth: (signal?: AbortSignal) => call(api.GET("/api/v1/health", { signal })),

  /** 503 means "not ready" and still carries a valid readiness report. */
  getReadiness: (signal?: AbortSignal) =>
    call(api.GET("/api/v1/health/ready", { signal }), { acceptStatuses: [503] }),

  getSystemInfo: (signal?: AbortSignal) => call(api.GET("/api/v1/system/info", { signal })),
};
