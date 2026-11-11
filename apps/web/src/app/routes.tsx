import { Navigate, type RouteObject } from "react-router";

import { moduleItems, settingsItem } from "@/app/navigation";
import { AppLayout } from "@/layouts/AppLayout";
import { DashboardPage } from "@/pages/DashboardPage";
import { ModulePage } from "@/pages/ModulePage";
import { NotFoundPage } from "@/pages/NotFoundPage";
import { RouteErrorPage } from "@/pages/RouteErrorPage";

export const routes: RouteObject[] = [
  {
    path: "/",
    element: <AppLayout />,
    errorElement: <RouteErrorPage />,
    children: [
      { index: true, element: <Navigate to="/dashboard" replace /> },
      { path: "dashboard", element: <DashboardPage /> },
      ...[...moduleItems, settingsItem].map((item) => ({
        path: item.path.slice(1),
        element: <ModulePage item={item} />,
      })),
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
