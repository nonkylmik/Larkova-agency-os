import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { allNavItems } from "@/app/navigation";

import { healthyApi, mockApi, renderApp } from "./test-utils";

const EXPECTED_ROUTES = [
  "/dashboard",
  "/workforce",
  "/clients",
  "/campaigns",
  "/creative-studio",
  "/tasks",
  "/analytics",
  "/sales",
  "/settings",
];

describe("navigation", () => {
  it("defines every route in the sidebar", () => {
    expect(allNavItems.map((item) => item.path)).toEqual(EXPECTED_ROUTES);
  });

  it("renders a sidebar link for every route", async () => {
    mockApi(healthyApi);
    renderApp();

    const nav = await screen.findByRole("navigation", { name: "Main" });
    for (const item of allNavItems) {
      expect(within(nav).getByRole("link", { name: item.label })).toHaveAttribute("href", item.path);
    }
  });

  it("redirects / to /dashboard", async () => {
    mockApi(healthyApi);
    const { router } = renderApp("/");

    expect(await screen.findByRole("heading", { level: 1, name: "Agency overview" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/dashboard");
  });

  it("navigates between pages and marks the active link", async () => {
    const user = userEvent.setup();
    mockApi(healthyApi);
    const { router } = renderApp();
    const nav = await screen.findByRole("navigation", { name: "Main" });

    await user.click(within(nav).getByRole("link", { name: "Clients" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Clients" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/clients");
    expect(within(nav).getByRole("link", { name: "Clients" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Overview" })).not.toHaveAttribute("aria-current");
  });

  it.each(allNavItems.filter((item) => !item.implemented))(
    "$label page is clearly marked as a placeholder",
    async (item) => {
      mockApi(healthyApi);
      renderApp(item.path);

      expect(await screen.findByRole("heading", { level: 1, name: item.label })).toBeVisible();
      expect(screen.getByText("Not yet implemented")).toBeVisible();
      expect(screen.getAllByText(`Planned · ${item.milestone}`).length).toBeGreaterThan(0);
    },
  );

  it("shows a not-found page for unknown routes", async () => {
    mockApi(healthyApi);
    renderApp("/does-not-exist");

    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeVisible();
  });

  it("opens and closes the mobile navigation drawer", async () => {
    const user = userEvent.setup();
    mockApi(healthyApi);
    renderApp();

    await user.click(await screen.findByRole("button", { name: "Open navigation" }));
    const drawer = screen.getByRole("dialog", { name: "Navigation" });
    await user.click(within(drawer).getByRole("link", { name: "Sales" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Sales" })).toBeVisible();
    expect(screen.queryByRole("dialog", { name: "Navigation" })).not.toBeInTheDocument();
  });

  it("keeps keyboard focus inside the mobile drawer and returns it on close", async () => {
    const user = userEvent.setup();
    mockApi(healthyApi);
    renderApp();

    const opener = await screen.findByRole("button", { name: "Open navigation" });
    await user.click(opener);
    const drawer = screen.getByRole("dialog", { name: "Navigation" });
    expect(drawer).toContainElement(document.activeElement as HTMLElement);

    await user.tab({ shift: true });
    expect(within(drawer).getByRole("link", { name: "Settings" })).toHaveFocus();
    await user.tab();
    expect(drawer).toContainElement(document.activeElement as HTMLElement);

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Navigation" })).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });
});
