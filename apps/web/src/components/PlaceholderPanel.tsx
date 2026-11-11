import type { LucideIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";

export interface PlaceholderMetric {
  label: string;
}

/**
 * A clearly labelled placeholder for functionality that does not exist yet.
 * Metrics always render as "—": no invented numbers.
 */
export function PlaceholderPanel({
  title,
  icon: Icon,
  milestone,
  message,
  metrics = [],
  className,
}: {
  title: string;
  icon: LucideIcon;
  milestone: string;
  message: string;
  metrics?: readonly PlaceholderMetric[];
  className?: string;
}) {
  return (
    <Card className={className} aria-label={title}>
      <CardHeader>
        <div className="flex items-center gap-2.5">
          <span className="grid size-8 place-items-center rounded-lg border bg-surface text-muted-foreground">
            <Icon className="size-4" aria-hidden="true" />
          </span>
          <CardTitle>{title}</CardTitle>
        </div>
        <Badge variant="outline" title={`Arrives in milestone ${milestone}`}>
          Planned · {milestone}
        </Badge>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {metrics.length > 0 && (
          <dl
            className={cn(
              "grid gap-3",
              metrics.length >= 3 ? "grid-cols-3" : metrics.length === 2 ? "grid-cols-2" : "grid-cols-1",
            )}
          >
            {metrics.map((metric) => (
              <div
                key={metric.label}
                className="flex flex-col justify-between rounded-lg border border-dashed px-3 py-2.5"
              >
                <dt className="text-xs leading-snug text-muted-foreground">{metric.label}</dt>
                <dd className="mt-1 text-lg font-semibold text-muted-foreground/60" aria-label="No data">
                  —
                </dd>
              </div>
            ))}
          </dl>
        )}
        <p className="text-sm leading-relaxed text-muted-foreground">{message}</p>
      </CardContent>
    </Card>
  );
}
