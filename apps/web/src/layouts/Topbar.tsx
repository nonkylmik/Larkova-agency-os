import { LogOut, Menu } from "lucide-react";
import { useLocation, useNavigate } from "react-router";

import { findNavItem } from "@/app/navigation";
import { StatusDot, type StatusTone } from "@/components/StatusDot";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useSession, useSetSession } from "@/hooks/use-session";
import { useOverallStatus, useSystemInfo, type OverallStatus } from "@/hooks/use-system";
import { QuickSearch } from "@/layouts/QuickSearch";
import { authService } from "@/services/auth";

const statusDisplay: Record<OverallStatus, { tone: StatusTone; label: string; short: string }> = {
  checking: { tone: "neutral", label: "Checking status…", short: "Checking" },
  operational: { tone: "ok", label: "All systems operational", short: "Operational" },
  degraded: { tone: "warning", label: "Degraded", short: "Degraded" },
  unreachable: { tone: "error", label: "API unreachable", short: "Offline" },
};

/** Up to two initials for the avatar: first and last word of the display name. */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const first = parts.at(0) ?? "?";
  const last = parts.length > 1 ? (parts.at(-1) ?? "") : "";
  return (last ? first.charAt(0) + last.charAt(0) : first.slice(0, 2)).toUpperCase();
}

export function Topbar({ onOpenMenu }: { onOpenMenu: () => void }) {
  const { pathname } = useLocation();
  const title = findNavItem(pathname)?.label ?? "Larkova";
  const status = statusDisplay[useOverallStatus()];
  const environment = useSystemInfo().data?.environment;
  const session = useSession().data;
  const setSession = useSetSession();
  const navigate = useNavigate();

  const signOut = async () => {
    try {
      await authService.logout();
    } finally {
      setSession(null);
      navigate("/login", { replace: true });
    }
  };

  return (
    <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b bg-surface px-4 sm:px-6">
      <Button
        variant="ghost"
        size="icon"
        className="lg:hidden"
        onClick={onOpenMenu}
        aria-label="Open navigation"
      >
        <Menu aria-hidden="true" />
      </Button>

      <p className="flex min-w-0 items-center gap-2.5 text-sm font-medium text-muted-foreground">
        <span className="hidden max-w-48 truncate lg:inline">{session?.organization?.name ?? "Larkova"}</span>
        <span className="hidden text-faint lg:inline" aria-hidden="true">
          /
        </span>
        <span className="size-1.5 shrink-0 rounded-full bg-primary shadow-glow-soft" aria-hidden="true" />
        <span className="truncate text-foreground">{title}</span>
      </p>

      <div className="ml-auto flex shrink-0 items-center gap-2">
        <QuickSearch />
        {environment && environment !== "production" && (
          <Badge variant="outline" className="hidden capitalize xl:inline-flex">
            {environment}
          </Badge>
        )}
        <span
          role="status"
          className="inline-flex items-center gap-2 rounded-md border bg-card px-2.5 py-1.5 text-xs font-medium"
        >
          <StatusDot tone={status.tone} />
          <span className="sm:hidden" aria-hidden="true">
            {status.short}
          </span>
          <span className="sr-only sm:not-sr-only">{status.label}</span>
        </span>
        {session && (
          <div className="flex items-center gap-2 border-l pl-2 sm:ml-1 sm:pl-3">
            <span className="hidden text-right leading-tight md:block">
              <span className="block text-xs font-medium">{session.user.display_name}</span>
              <span className="block text-[11px] text-muted-foreground capitalize">
                {session.role ?? "no organization"}
              </span>
            </span>
            <span
              aria-hidden="true"
              className="hidden size-9 place-items-center rounded-full border border-primary/60 bg-secondary text-xs font-semibold sm:grid"
            >
              {initials(session.user.display_name)}
            </span>
            <Button variant="ghost" size="icon" onClick={() => void signOut()} aria-label="Sign out">
              <LogOut aria-hidden="true" />
            </Button>
          </div>
        )}
      </div>
    </header>
  );
}
