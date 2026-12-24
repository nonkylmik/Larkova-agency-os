import { Navigate, type RouteObject } from "react-router";

import { moduleItems } from "@/app/navigation";
import { RequireAuth } from "@/components/RequireAuth";
import { AppLayout } from "@/layouts/AppLayout";
import { LoginPage } from "@/pages/auth/LoginPage";
import { SetupPage } from "@/pages/auth/SetupPage";
import { ClientDetailPage } from "@/pages/clients/ClientDetailPage";
import { ClientsPage } from "@/pages/clients/ClientsPage";
import { DashboardPage } from "@/pages/DashboardPage";
import { ModulePage } from "@/pages/ModulePage";
import { NotFoundPage } from "@/pages/NotFoundPage";
import { RouteErrorPage } from "@/pages/RouteErrorPage";
import { SettingsPage } from "@/pages/settings/SettingsPage";

export const routes: RouteObject[] = [
  // Public, signed-out pages.
  { path: "/login", element: <LoginPage />, errorElement: <RouteErrorPage /> },
  { path: "/setup", element: <SetupPage />, errorElement: <RouteErrorPage /> },
  // Everything else requires a session (the API enforces this independently).
  {
    path: "/",
    element: (
      <RequireAuth>
        <AppLayout />
      </RequireAuth>
    ),
    errorElement: <RouteErrorPage />,
    children: [
      { index: true, element: <Navigate to="/dashboard" replace /> },
      { path: "dashboard", element: <DashboardPage /> },
      { path: "clients", element: <ClientsPage /> },
      { path: "clients/:clientId", element: <ClientDetailPage /> },
      { path: "settings", element: <SettingsPage /> },
      ...moduleItems
        .filter((item) => !item.implemented)
        .map((item) => ({ path: item.path.slice(1), element: <ModulePage item={item} /> })),
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
