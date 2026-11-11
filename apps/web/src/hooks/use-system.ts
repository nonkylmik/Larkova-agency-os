import { useQuery } from "@tanstack/react-query";

import { systemService } from "@/services/system";

const STATUS_REFRESH_MS = 30_000;

export const systemKeys = {
  health: ["system", "health"] as const,
  readiness: ["system", "readiness"] as const,
  info: ["system", "info"] as const,
};

export function useHealth() {
  return useQuery({
    queryKey: systemKeys.health,
    queryFn: ({ signal }) => systemService.getHealth(signal),
    refetchInterval: STATUS_REFRESH_MS,
  });
}

export function useReadiness() {
  return useQuery({
    queryKey: systemKeys.readiness,
    queryFn: ({ signal }) => systemService.getReadiness(signal),
    refetchInterval: STATUS_REFRESH_MS,
  });
}

export function useSystemInfo() {
  return useQuery({
    queryKey: systemKeys.info,
    queryFn: ({ signal }) => systemService.getSystemInfo(signal),
    staleTime: 5 * 60_000,
  });
}

export type OverallStatus = "checking" | "operational" | "degraded" | "unreachable";

/** Single summary used by the top bar and the dashboard. */
export function useOverallStatus(): OverallStatus {
  const readiness = useReadiness();
  if (readiness.isPending) return "checking";
  if (readiness.isError) return "unreachable";
  return readiness.data.status === "ready" ? "operational" : "degraded";
}
