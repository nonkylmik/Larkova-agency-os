import { Building2, Coins, History, ListChecks, Network } from "lucide-react";

import { PageHeader } from "@/components/PageHeader";
import { PlaceholderPanel } from "@/components/PlaceholderPanel";
import { Badge } from "@/components/ui/badge";
import { SystemStatusCard } from "@/pages/dashboard/SystemStatusCard";

export function DashboardPage() {
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Agency overview"
        description="Platform foundation is live. Agency functionality arrives milestone by milestone."
        actions={<Badge variant="default">Milestone M0 · Foundation</Badge>}
      />

      <div className="grid gap-4 lg:grid-cols-3">
        <SystemStatusCard className="lg:col-span-1" />
        <PlaceholderPanel
          className="lg:col-span-2"
          title="Workforce overview"
          icon={Network}
          milestone="M3"
          metrics={[{ label: "AI employees" }, { label: "Active runs" }, { label: "Departments" }]}
          message="No AI employees exist yet. The agent runtime (M2) must be in place — with tasks, permissions and execution records — before the first AI employees are introduced in M3."
        />
      </div>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        <PlaceholderPanel
          title="Task overview"
          icon={ListChecks}
          milestone="M2"
          metrics={[{ label: "Queued" }, { label: "Running" }, { label: "Awaiting approval" }]}
          message="The task system and background workers are built in M2a."
        />
        <PlaceholderPanel
          title="Client overview"
          icon={Building2}
          milestone="M1"
          metrics={[{ label: "Active clients" }, { label: "Onboarding" }]}
          message="Client accounts and brand profiles are introduced in M1."
        />
        <PlaceholderPanel
          title="Usage & cost"
          icon={Coins}
          milestone="M2"
          metrics={[{ label: "Tokens (30d)" }, { label: "Provider cost (30d)" }]}
          message="Every model call will be metered per client and task once the provider gateway exists."
          className="md:col-span-2 lg:col-span-1"
        />
      </div>

      <PlaceholderPanel
        title="Recent activity"
        icon={History}
        milestone="M1"
        message="Activity will appear here once audit logging (M1) and task events (M2) are recording real actions. Nothing is shown until then."
      />
    </div>
  );
}
