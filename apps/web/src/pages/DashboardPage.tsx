import { ChevronRight, Coins, ListChecks, Network, Sparkles } from "lucide-react";
import { Link } from "react-router";

import { PlaceholderPanel } from "@/components/PlaceholderPanel";
import { Badge } from "@/components/ui/badge";
import { ClientOverviewPanel, RecentActivityPanel } from "@/pages/dashboard/LivePanels";
import { SystemStatusCard } from "@/pages/dashboard/SystemStatusCard";

export function DashboardPage() {
  return (
    <div className="flex flex-col gap-6">
      <header className="relative overflow-hidden rounded-xl border border-primary/50 bg-brand-banner px-5 py-5 shadow-[0_18px_50px_-20px_rgb(91_61_245/0.7)] sm:px-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex min-w-0 items-center gap-4">
            <span className="grid size-12 shrink-0 place-items-center rounded-full border border-white/25 bg-white/10 shadow-[0_0_24px_-4px_rgb(167_139_250/0.8)]">
              <Sparkles className="size-5 text-white" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <h1 className="text-xl font-semibold tracking-tight text-white sm:text-2xl">Agency overview</h1>
              <p className="mt-1 text-sm text-violet-100/80">
                Identity, access control and clients are live. Agency functionality arrives milestone by milestone.
              </p>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Badge className="hidden border-white/25 bg-white/10 text-white md:inline-flex">
              Milestone M1 · Identity &amp; access
            </Badge>
            <Link
              to="/clients"
              className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-white/25 bg-white/10 px-4 text-sm font-medium text-white transition-colors hover:bg-white/20"
            >
              View clients
              <ChevronRight className="size-4" aria-hidden="true" />
            </Link>
          </div>
        </div>
      </header>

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
        <ClientOverviewPanel />
        <PlaceholderPanel
          title="Usage & cost"
          icon={Coins}
          milestone="M2"
          metrics={[{ label: "Tokens (30d)" }, { label: "Provider cost (30d)" }]}
          message="Every model call will be metered per client and task once the provider gateway exists."
          className="md:col-span-2 lg:col-span-1"
        />
      </div>

      <RecentActivityPanel />
    </div>
  );
}
