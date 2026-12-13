import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { healthyApi, mockApi, renderApp } from "./test-utils";

const client = (id: string, name: string) => ({
  id,
  name,
  slug: name.toLowerCase(),
  status: "active",
  access_role: "client_manager",
  access_basis: "owner",
});

const withClients = {
  ...healthyApi,
  "GET /api/v1/clients": { status: 200, body: [client("c-1", "Acme"), client("c-2", "Northwind")] },
};

async function openSearch() {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Search" }));
  const dialog = screen.getByRole("dialog", { name: "Search" });
  return { user, dialog, input: within(dialog).getByRole("combobox") };
}

describe("quick search", () => {
  it("finds an accessible client and opens it with the keyboard", async () => {
    mockApi(withClients);
    const { router } = renderApp("/settings");
    const { user, dialog, input } = await openSearch();
    expect(input).toHaveFocus();

    await within(dialog).findByRole("option", { name: /Northwind/ });
    await user.type(input, "north");
    expect(within(dialog).getAllByRole("option")).toHaveLength(1);
    await user.keyboard("{Enter}");

    expect(router.state.location.pathname).toBe("/clients/c-2");
    expect(screen.queryByRole("dialog", { name: "Search" })).not.toBeInTheDocument();
  });

  it("moves through results with the arrow keys and labels planned pages", async () => {
    mockApi(withClients);
    const { router } = renderApp();
    const { user, dialog } = await openSearch();

    expect(within(dialog).getByRole("option", { name: /AI Employees/ })).toHaveTextContent("Planned · M3");
    await user.keyboard("{ArrowDown}");
    expect(within(dialog).getByRole("option", { name: /AI Employees/ })).toHaveAttribute("aria-selected", "true");
    await user.keyboard("{Enter}");
    expect(router.state.location.pathname).toBe("/workforce");
  });

  it("closes on Escape and returns focus to the trigger", async () => {
    mockApi(withClients);
    renderApp();
    const { user } = await openSearch();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Search" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Search" })).toHaveFocus();
  });

  it("says when nothing matches and when clients cannot be loaded", async () => {
    mockApi({ ...healthyApi, "GET /api/v1/clients": { status: 500, body: {} } });
    renderApp("/settings");
    const { user, dialog, input } = await openSearch();

    expect(await within(dialog).findByText(/Clients could not be loaded/)).toBeVisible();
    await user.type(input, "zzz");
    expect(within(dialog).queryByRole("option")).not.toBeInTheDocument();
  });

  it("shows an empty state when no page or client matches", async () => {
    mockApi(withClients);
    renderApp();
    const { user, dialog, input } = await openSearch();

    await user.type(input, "zzz");
    expect(await within(dialog).findByText(/No pages or clients match/)).toBeVisible();
  });
});
