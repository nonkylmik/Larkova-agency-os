import type { LucideIcon } from "lucide-react";

import { IconTile } from "@/components/IconTile";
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
  icon,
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
    <Card className={cn("bg-surface", className)} aria-label={title}>
      <CardHeader className="items-center">
        <div className="flex min-w-0 items-center gap-2.5">
          <IconTile icon={icon} />
          <CardTitle>{title}</CardTitle>
        </div>
        <Badge variant="outline" title={`Arrives in milestone ${milestone}`}>
          Planned · {milestone}
        </Badge>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <p className="text-sm leading-relaxed text-muted-foreground">{message}</p>
        {metrics.length > 0 && (
          <dl className="mt-auto divide-y border-t text-sm">
            {metrics.map((metric) => (
              <div key={metric.label} className="flex items-center justify-between gap-4 py-2 last:pb-0">
                <dt className="text-muted-foreground">{metric.label}</dt>
                <dd className="text-subtle" aria-label="No data">
                  —
                </dd>
              </div>
            ))}
          </dl>
        )}
      </CardContent>
    </Card>
  );
}
