import { cn } from "@/lib/utils";

export type StatusTone = "ok" | "warning" | "error" | "neutral";

const toneClasses: Record<StatusTone, string> = {
  ok: "bg-success",
  warning: "bg-warning",
  error: "bg-destructive",
  neutral: "bg-faint",
};

export function StatusDot({ tone, className }: { tone: StatusTone; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn("inline-block size-2 shrink-0 rounded-full", toneClasses[tone], className)}
    />
  );
}
