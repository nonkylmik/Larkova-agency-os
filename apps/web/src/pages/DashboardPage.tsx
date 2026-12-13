import { ChevronRight, Coins, ListChecks, Network } from "lucide-react";
import { Link } from "react-router";

import { PageHeader } from "@/components/PageHeader";
import { PlaceholderPanel } from "@/components/PlaceholderPanel";
import { buttonVariants } from "@/components/ui/button";
import { ClientOverviewPanel, RecentActivityPanel } from "@/pages/dashboard/LivePanels";
import { SystemStatusCard } from "@/pages/dashboard/SystemStatusCard";

export function DashboardPage() {
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Agency overview"
        description="Identity, access control and clients are live. Agency functionality arrives milestone by milestone."
        actions={
          <Link to="/clients" className={buttonVariants()}>
            View clients
            <ChevronRight aria-hidden="true" />
          </Link>
        }
      />

      {/* Live data first; everything that does not exist yet sits below, unlit. */}
      <div className="grid items-start gap-4 lg:grid-cols-3">
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-2">
          <ClientOverviewPanel />
          <RecentActivityPanel />
        </div>
        <SystemStatusCard />
      </div>

      <section aria-labelledby="planned-heading" className="flex flex-col gap-4">
        <div>
          <h2 id="planned-heading" className="text-base font-semibold tracking-tight">
            Planned
          </h2>
          <p className="mt-1 text-sm text-muted-foreground">Not available yet, so there is nothing to report here.</p>
        </div>
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          <PlaceholderPanel
            title="AI Employees"
            icon={Network}
            milestone="M3"
            metrics={[{ label: "AI employees" }, { label: "Active runs" }, { label: "Departments" }]}
            message="No AI employees exist yet. Tasks, permissions and execution records (M2) must be in place before the first ones are introduced in M3."
          />
          <PlaceholderPanel
            title="Tasks & approvals"
            icon={ListChecks}
            milestone="M2"
            metrics={[{ label: "Queued" }, { label: "Running" }, { label: "Awaiting approval" }]}
            message="The task system and background workers are built in M2a."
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
      </section>
    </div>
  );
}
