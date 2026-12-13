import { cn } from "@/lib/utils";

/** Minimal typographic wordmark. A placeholder until the final brand mark exists. */
export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <svg viewBox="0 0 32 32" className="size-7 shrink-0 rounded-md shadow-glow-soft" aria-hidden="true">
        <rect width="32" height="32" rx="8" fill="var(--primary)" />
        <path d="M10 8v16h12" fill="none" stroke="var(--primary-foreground)" strokeWidth="3.5" />
        <path d="M15 8l7 7" fill="none" stroke="var(--primary-foreground)" strokeWidth="3.5" />
      </svg>
      <span className="flex flex-col leading-none">
        <span className="text-[15px] font-bold tracking-[0.22em]">LARKOVA</span>
        <span className="mt-1 text-[10px] font-medium tracking-[0.18em] text-subtle">
          AGENCY OS
        </span>
      </span>
    </span>
  );
}
