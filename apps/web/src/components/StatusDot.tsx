import { cn } from "@/lib/utils";

export type StatusTone = "ok" | "warning" | "error" | "neutral";

const toneClasses: Record<StatusTone, string> = {
  ok: "bg-success shadow-[0_0_0_3px_rgb(52_211_153/0.15)]",
  warning: "bg-warning shadow-[0_0_0_3px_rgb(251_191_36/0.15)]",
  error: "bg-destructive shadow-[0_0_0_3px_rgb(248_113_113/0.15)]",
  neutral: "bg-muted-foreground/60",
};

export function StatusDot({ tone, className }: { tone: StatusTone; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn("inline-block size-2 shrink-0 rounded-full", toneClasses[tone], className)}
    />
  );
}
