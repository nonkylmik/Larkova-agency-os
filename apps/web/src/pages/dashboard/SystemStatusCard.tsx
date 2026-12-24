import { Activity, Database, Layers, Server, ShieldCheck } from "lucide-react";
import type { LucideIcon } from "lucide-react";

import { ErrorState } from "@/components/ErrorState";
import { StatusDot, type StatusTone } from "@/components/StatusDot";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useHealth, useReadiness, useSystemInfo } from "@/hooks/use-system";
import { ApiError } from "@/services/api-client";
import type { CheckStatus } from "@/types/api";

function describeError(error: unknown): string {
  if (error instanceof ApiError && error.isNetworkError) {
    return "The dashboard could not reach the Larkova API. Check that the api service is running.";
  }
  if (error instanceof ApiError) return `${error.message} (status ${error.status})`;
  return "An unexpected error occurred while checking system status.";
}

function ServiceRow({
  icon: Icon,
  name,
  detail,
  status,
}: {
  icon: LucideIcon;
  name: string;
  detail: string;
  status: CheckStatus;
}) {
  const tone: StatusTone = status === "ok" ? "ok" : "error";
  return (
    <li className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
      <span className="grid size-8 place-items-center rounded-lg border bg-surface text-muted-foreground">
        <Icon className="size-4" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium">{name}</p>
        <p className="truncate text-xs text-muted-foreground">{detail}</p>
      </div>
      <span className="inline-flex items-center gap-2 text-xs font-medium" aria-label={`${name}: ${status}`}>
        <StatusDot tone={tone} />
        {status === "ok" ? "Operational" : "Unavailable"}
      </span>
    </li>
  );
}

export function SystemStatusCard({ className }: { className?: string }) {
  const health = useHealth();
  const readiness = useReadiness();
  const info = useSystemInfo();

  const isLoading = health.isPending || readiness.isPending;
  const error = health.error ?? readiness.error;
  const ready = readiness.data?.status === "ready";

  return (
    <Card className={className} aria-label="System status">
      <CardHeader>
        <div className="flex items-center gap-2.5">
          <span className="grid size-8 place-items-center rounded-lg border border-primary/30 bg-primary/10 text-primary">
            <Activity className="size-4" aria-hidden="true" />
          </span>
          <CardTitle>System status</CardTitle>
        </div>
        {!isLoading && !error && (
          <Badge variant={ready ? "success" : "warning"}>{ready ? "Ready" : "Not ready"}</Badge>
        )}
      </CardHeader>

      <CardContent>
        {isLoading ? (
          <div className="flex flex-col gap-4" aria-busy="true" aria-label="Loading system status">
            {[0, 1, 2].map((row) => (
              <div key={row} className="flex items-center gap-3">
                <Skeleton className="size-8 rounded-lg" />
                <div className="flex-1 space-y-1.5">
                  <Skeleton className="h-3.5 w-28" />
                  <Skeleton className="h-3 w-40" />
                </div>
                <Skeleton className="h-3.5 w-20" />
              </div>
            ))}
          </div>
        ) : error ? (
          <ErrorState
            title="Status unavailable"
            message={describeError(error)}
            onRetry={() => {
              void health.refetch();
              void readiness.refetch();
            }}
          />
        ) : (
          <ul className="divide-y">
            <ServiceRow icon={Server} name="API" detail="FastAPI process" status="ok" />
            <ServiceRow
              icon={Database}
              name="Database"
              detail="PostgreSQL · system of record"
              status={readiness.data?.checks.database ?? "unavailable"}
            />
            <ServiceRow
              icon={ShieldCheck}
              name="Data isolation"
              detail="Row-level security self-check"
              status={readiness.data?.checks.database_security ?? "unavailable"}
            />
            <ServiceRow
              icon={Layers}
              name="Cache & queue"
              detail="Redis"
              status={readiness.data?.checks.redis ?? "unavailable"}
            />
          </ul>
        )}
      </CardContent>

      <CardFooter className="flex-wrap">
        {info.data ? (
          <>
            <span>v{info.data.version}</span>
            <span aria-hidden="true">·</span>
            <span>API {info.data.api_version}</span>
            <span aria-hidden="true">·</span>
            <span className="capitalize">{info.data.environment}</span>
          </>
        ) : (
          <span>{info.isError ? "Version unavailable" : "Loading version…"}</span>
        )}
        {readiness.dataUpdatedAt > 0 && (
          <span className="ml-auto">
            Checked {new Date(readiness.dataUpdatedAt).toLocaleTimeString()}
          </span>
        )}
      </CardFooter>
    </Card>
  );
}
