import type { LucideIcon } from "lucide-react";

/** Neutral framed icon used in panel headers and list rows. Decorative only. */
export function IconTile({ icon: Icon }: { icon: LucideIcon }) {
  return (
    <span className="grid size-8 shrink-0 place-items-center rounded-md border bg-surface text-muted-foreground">
      <Icon className="size-4" aria-hidden="true" />
    </span>
  );
}
