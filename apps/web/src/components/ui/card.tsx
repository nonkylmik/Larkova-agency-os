import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/** `highlight` lights the panel's top edge. Use it on at most one panel per screen. */
export function Card({
  className,
  highlight = false,
  ...props
}: ComponentProps<"section"> & { highlight?: boolean }) {
  return (
    <section
      className={cn(
        "flex flex-col rounded-xl border bg-card text-card-foreground",
        highlight && "panel-highlight",
        className,
      )}
      {...props}
    />
  );
}

export function CardHeader({ className, ...props }: ComponentProps<"div">) {
  return (
    <div className={cn("flex items-start justify-between gap-4 p-5 pb-3", className)} {...props} />
  );
}

export function CardTitle({ className, ...props }: ComponentProps<"h2">) {
  return <h2 className={cn("text-sm font-semibold tracking-tight", className)} {...props} />;
}

export function CardDescription({ className, ...props }: ComponentProps<"p">) {
  return <p className={cn("text-sm text-muted-foreground", className)} {...props} />;
}

export function CardContent({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("flex-1 px-5 pb-5", className)} {...props} />;
}

export function CardFooter({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      className={cn("flex items-center gap-3 border-t px-5 py-3 text-xs text-muted-foreground", className)}
      {...props}
    />
  );
}
