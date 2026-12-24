import { cn } from "@/lib/utils";

/** Minimal typographic wordmark. A placeholder until the final brand mark exists. */
export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <svg viewBox="0 0 32 32" className="size-7 shrink-0 drop-shadow-[0_0_8px_rgb(139_108_255/0.55)]" aria-hidden="true">
        <defs>
          <linearGradient id="larkova-mark" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="var(--primary-from)" />
            <stop offset="1" stopColor="var(--primary-to)" />
          </linearGradient>
        </defs>
        <rect width="32" height="32" rx="8" fill="url(#larkova-mark)" />
        <path d="M10 8v16h12" fill="none" stroke="#ffffff" strokeWidth="3" />
        <path d="M15 8l7 7" fill="none" stroke="#d8ccff" strokeWidth="3" />
      </svg>
      <span className="flex flex-col leading-none">
        <span className="text-[15px] font-bold tracking-[0.22em]">LARKOVA</span>
        <span className="mt-1 text-[10px] font-medium tracking-[0.18em] text-muted-foreground">
          AGENCY OS
        </span>
      </span>
    </span>
  );
}
