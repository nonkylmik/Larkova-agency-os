import { describe, expect, it, vi } from "vitest";

import { ApiError, api, call } from "@/services/api-client";
import { systemService } from "@/services/system";

import { mockApi } from "./test-utils";

describe("api client", () => {
  it("requests generated contract paths on the configured API origin", async () => {
    const fetchMock = mockApi({ "/api/v1/health": { status: 200, body: { status: "ok" } } });

    await expect(systemService.getHealth()).resolves.toEqual({ status: "ok" });
    const request = fetchMock.mock.calls[0]?.[0] as Request;
    expect(new URL(request.url).pathname).toBe("/api/v1/health");
    expect(request.method).toBe("GET");
  });

  it("converts the API error envelope into an ApiError", async () => {
    mockApi({
      "/api/v1/missing": {
        status: 404,
        body: { error: { code: "not_found", message: "Not Found", details: [], request_id: "abc" } },
      },
    });

    const error = await call(api.GET("/api/v1/missing" as "/api/v1/health")).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 404, code: "not_found", message: "Not Found", requestId: "abc" });
  });

  it("reports network failures as status 0", async () => {
    mockApi({ "/api/v1/health": "network-error" });

    const error = await systemService.getHealth().catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).isNetworkError).toBe(true);
  });

  it("treats a 503 readiness report as data, not an error", async () => {
    const report = { status: "not_ready", checks: { database: "ok", redis: "unavailable" } };
    mockApi({ "/api/v1/health/ready": { status: 503, body: report } });

    await expect(systemService.getReadiness()).resolves.toEqual(report);
  });

  it("handles non-JSON error bodies", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("Bad Gateway", { status: 502 })));

    await expect(systemService.getHealth()).rejects.toMatchObject({ status: 502, code: "http_error" });
  });
});
