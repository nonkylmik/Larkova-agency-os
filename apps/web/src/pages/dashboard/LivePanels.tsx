import { useQuery } from "@tanstack/react-query";
import { Building2, History } from "lucide-react";
import { Link } from "react-router";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { can, useSession } from "@/hooks/use-session";
import { clientsKey } from "@/hooks/query-keys";
import { auditService, clientsService, membersService } from "@/services/clients";

function PanelIcon({ icon: Icon }: { icon: typeof Building2 }) {
  return (
    <span className="grid size-8 place-items-center rounded-lg border bg-surface text-muted-foreground">
      <Icon className="size-4" aria-hidden="true" />
    </span>
  );
}

/** Real data (M1): counts only clients this user can see. */
export function ClientOverviewPanel() {
  const clients = useQuery({ queryKey: clientsKey, queryFn: ({ signal }) => clientsService.list(signal) });
  const all = clients.data ?? [];
  const active = all.filter((c) => c.status === "active");
  const withData = active.filter((c) => c.access_basis !== "directory");

  return (
    <Card aria-label="Client overview">
      <CardHeader>
        <div className="flex items-center gap-2.5">
          <PanelIcon icon={Building2} />
          <CardTitle>Client overview</CardTitle>
        </div>
        <Link to="/clients" className="text-xs font-medium text-primary hover:underline">View all</Link>
      </CardHeader>
      <CardContent>
        {clients.isPending ? <Skeleton className="h-16" /> : clients.isError ? (
          <p className="text-sm text-muted-foreground">Clients could not be loaded.</p>
        ) : (
          <dl className="grid grid-cols-2 gap-3">
            <div className="rounded-lg border px-3 py-2.5">
              <dt className="text-xs text-muted-foreground">Active clients</dt>
              <dd className="mt-1 text-lg font-semibold tabular-nums">{active.length}</dd>
            </div>
            <div className="rounded-lg border px-3 py-2.5">
              <dt className="text-xs text-muted-foreground">With data access</dt>
              <dd className="mt-1 text-lg font-semibold tabular-nums">{withData.length}</dd>
            </div>
          </dl>
        )}
      </CardContent>
    </Card>
  );
}

const ACTION_LABELS: Record<string, string> = {
  "org.bootstrap": "Organization created",
  "auth.login": "Signed in",
  "auth.logout": "Signed out",
  "auth.setup": "Account activated",
  "auth.password_change": "Password changed",
  "auth.setup_link_issued": "Setup link issued",
  "session.rotated": "Session renewed after a permission change",
  "session.revoked": "Sessions ended",
  "user.create": "Member added",
  "user.disable": "Member disabled",
  "user.enable": "Member re-enabled",
  "membership.role_change": "Member role changed",
  "client.create": "Client created",
  "client.update": "Client updated",
  "client.archive": "Client archived",
  "client.access": "Client accessed",
  "brand_profile.update": "Brand profile updated",
  "client_access.grant": "Client access granted",
  "client_access.revoke": "Client access revoked",
};

/** Real data (M1): the organization's audit trail, for holders of audit:read. */
export function RecentActivityPanel() {
  const session = useSession().data;
  const allowed = can(session, "audit:read");
  const activity = useQuery({
    queryKey: ["audit", "recent"],
    queryFn: ({ signal }) => auditService.recent(8, signal),
    enabled: allowed,
  });
  const members = useQuery({
    queryKey: ["members"],
    queryFn: ({ signal }) => membersService.list(signal),
    enabled: allowed && can(session, "members:read"),
  });
  const names = new Map((members.data ?? []).map((m) => [m.user_id, m.display_name]));
  const actorName = (kind: string, id: string | null) =>
    kind === "user" ? (id && names.get(id)) || "A member"
      : kind === "system" ? "System"
        : kind === "unauthenticated" ? "Someone (not signed in)" : "An agent";

  return (
    <Card aria-label="Recent activity">
      <CardHeader>
        <div className="flex items-center gap-2.5">
          <PanelIcon icon={History} />
          <CardTitle>Recent activity</CardTitle>
        </div>
        <Badge variant="outline">Audit log</Badge>
      </CardHeader>
      <CardContent>
        {!allowed ? (
          <p className="text-sm text-muted-foreground">The audit log is visible to owners and admins.</p>
        ) : activity.isPending ? <Skeleton className="h-24" /> : activity.isError ? (
          <p className="text-sm text-muted-foreground">Activity could not be loaded.</p>
        ) : activity.data.length === 0 ? (
          <p className="text-sm text-muted-foreground">No activity recorded yet.</p>
        ) : (
          <ul className="divide-y text-sm" aria-label="Activity list">
            {activity.data.map((entry) => (
              <li key={entry.id} className="flex items-center gap-3 py-2">
                <span className="min-w-0 flex-1" title={entry.action}>
                  <span className="block truncate text-sm">{ACTION_LABELS[entry.action] ?? entry.action}</span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {actorName(entry.actor_kind, entry.actor_id)}
                    {entry.access_basis ? ` · via ${entry.access_basis}` : ""}
                  </span>
                </span>
                <Badge variant={entry.outcome === "success" ? "success" : "warning"}>{entry.outcome}</Badge>
                <time className="text-xs tabular-nums text-muted-foreground" dateTime={entry.occurred_at}>
                  {new Date(entry.occurred_at).toLocaleString()}
                </time>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
