import {
  Building2,
  ChartColumn,
  LayoutDashboard,
  ListChecks,
  Megaphone,
  Network,
  PenTool,
  Settings,
  TrendingUp,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  path: string;
  label: string;
  icon: LucideIcon;
  /** Milestone in which the area becomes functional (see docs/ROADMAP.md). */
  milestone: string;
  /** True once the area is real; false renders a clearly labelled placeholder. */
  implemented: boolean;
  description: string;
  planned: readonly string[];
}

export interface NavGroup {
  label: string;
  items: readonly NavItem[];
}

export const dashboardItem: NavItem = {
  path: "/dashboard",
  label: "Overview",
  icon: LayoutDashboard,
  milestone: "M0",
  implemented: true,
  description: "Agency overview and platform status.",
  planned: [],
};

export const moduleItems: readonly NavItem[] = [
  {
    path: "/workforce",
    label: "AI Employees",
    icon: Network,
    milestone: "M3",
    implemented: false,
    description: "The AI employees working across Larkova's departments.",
    planned: [
      "Roster of AI employees by department",
      "Live run status and execution history",
      "Per-agent tool permissions and model policy",
    ],
  },
  {
    path: "/clients",
    label: "Clients",
    icon: Building2,
    milestone: "M1",
    implemented: true,
    description: "Client accounts, brand profiles and access.",
    planned: [
      "Client accounts and brand profiles",
      "Client-scoped access control",
      "Onboarding workflow",
    ],
  },
  {
    path: "/campaigns",
    label: "Campaigns",
    icon: Megaphone,
    milestone: "M5",
    implemented: false,
    description: "Advertising campaigns from plan to performance.",
    planned: [
      "Campaign planning and budgets",
      "Approval workflow before anything goes live",
      "Ad platform synchronisation (sandbox accounts first)",
    ],
  },
  {
    path: "/creative-studio",
    label: "Creative Intelligence",
    icon: PenTool,
    milestone: "M4",
    implemented: false,
    description: "Briefs, copy and creative assets grounded in each client's brand.",
    planned: [
      "Creative briefs",
      "Copy and asset drafts grounded in the brand profile",
      "Review, revision and approval history",
    ],
  },
  {
    path: "/tasks",
    label: "Tasks & Workflows",
    icon: ListChecks,
    milestone: "M2",
    implemented: false,
    description: "The work queue behind every AI employee, with a record of each run.",
    planned: [
      "Task queue with status and history",
      "Execution record for every attempt",
      "Human approval checkpoints for externally visible actions",
    ],
  },
  {
    path: "/analytics",
    label: "Analytics",
    icon: ChartColumn,
    milestone: "M5",
    implemented: false,
    description: "Campaign performance, usage and AI cost reporting.",
    planned: ["Campaign performance", "Token usage and provider cost", "Client reports"],
  },
  {
    path: "/sales",
    label: "Sales",
    icon: TrendingUp,
    milestone: "M6",
    implemented: false,
    description: "Larkova's own lead generation and pipeline.",
    planned: [
      "Lead pipeline",
      "Prospect research",
      "Outreach drafts that require human approval",
    ],
  },
];

export const settingsItem: NavItem = {
  path: "/settings",
  label: "Settings",
  icon: Settings,
  milestone: "M1",
  implemented: true,
  description: "Users, roles, integrations and workspace preferences.",
  planned: ["User and role management", "Integration connections", "Workspace preferences"],
};

export const navGroups: readonly NavGroup[] = [
  { label: "Workspace", items: [dashboardItem] },
  { label: "Agency", items: moduleItems },
  { label: "System", items: [settingsItem] },
];

export const allNavItems: readonly NavItem[] = navGroups.flatMap((group) => group.items);

export function findNavItem(pathname: string): NavItem | undefined {
  return allNavItems.find(
    (item) => pathname === item.path || pathname.startsWith(`${item.path}/`),
  );
}
