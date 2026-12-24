import type { ReactNode } from "react";

import { Wordmark } from "@/components/Wordmark";

/** Minimal shell for signed-out pages: no navigation, no external resources. */
export function AuthShell({ title, subtitle, children }: { title: string; subtitle: string; children: ReactNode }) {
  return (
    <div className="grid min-h-dvh place-items-center ambient-auth bg-background px-4 py-10">
      <div className="w-full max-w-sm">
        <Wordmark className="mb-8" />
        <div className="rounded-xl border bg-card p-6">
          <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{subtitle}</p>
          <div className="mt-6">{children}</div>
        </div>
        <p className="mt-6 text-center text-xs text-subtle">Intelligence behind every campaign.</p>
      </div>
    </div>
  );
}
