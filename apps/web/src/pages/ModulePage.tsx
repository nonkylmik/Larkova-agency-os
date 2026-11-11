import { CircleDashed } from "lucide-react";

import type { NavItem } from "@/app/navigation";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

/** Development placeholder for an agency area that has not been built yet. */
export function ModulePage({ item }: { item: NavItem }) {
  const Icon = item.icon;
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={item.label}
        description={item.description}
        actions={<Badge variant="outline">Planned · {item.milestone}</Badge>}
      />

      <Card>
        <CardHeader>
          <div className="flex items-start gap-4">
            <span className="grid size-11 shrink-0 place-items-center rounded-xl border bg-surface text-primary">
              <Icon className="size-5" aria-hidden="true" />
            </span>
            <div>
              <CardTitle className="text-base">Not yet implemented</CardTitle>
              <CardDescription className="mt-1">
                This is a development placeholder. {item.label} becomes functional in milestone{" "}
                {item.milestone}. No data shown here is real until then.
              </CardDescription>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          <h2 className="mb-3 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground/80">
            Planned capabilities
          </h2>
          <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {item.planned.map((capability) => (
              <li
                key={capability}
                className="flex items-start gap-2.5 rounded-lg border border-dashed px-3 py-3 text-sm text-muted-foreground"
              >
                <CircleDashed className="mt-0.5 size-4 shrink-0 text-muted-foreground/60" aria-hidden="true" />
                {capability}
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>
    </div>
  );
}
