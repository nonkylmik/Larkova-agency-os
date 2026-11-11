import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { healthyApi, mockApi, renderApp } from "./test-utils";

/** The global status pill in the top bar. */
const topbarStatus = () => screen.getByRole("status");

describe("dashboard", () => {
  it("shows a loading state, then live system status", async () => {
    mockApi(healthyApi);
    renderApp();

    expect(await screen.findByLabelText("Loading system status")).toBeInTheDocument();

    const card = await screen.findByRole("region", { name: "System status" });
    expect(await within(card).findByLabelText("Database: ok")).toBeVisible();
    expect(within(card).getByLabelText("Cache & queue: ok")).toBeVisible();
    expect(within(card).getByText("Ready")).toBeVisible();
    expect(await within(card).findByText("v0.1.0")).toBeVisible();
    await waitFor(() => expect(topbarStatus()).toHaveTextContent("All systems operational"));
  });

  it("reports degraded dependencies from a 503 readiness response", async () => {
    mockApi({
      ...healthyApi,
      "/api/v1/health/ready": {
        status: 503,
        body: {
          status: "not_ready",
          checks: { database: "unavailable", database_security: "ok", redis: "ok" },
        },
      },
    });
    renderApp();

    const card = await screen.findByRole("region", { name: "System status" });
    expect(await within(card).findByLabelText("Database: unavailable")).toBeVisible();
    expect(within(card).getByText("Not ready")).toBeVisible();
    expect(topbarStatus()).toHaveTextContent("Degraded");
  });

  it("shows an error state with retry when the API is unreachable", async () => {
    const user = userEvent.setup();
    const fetchMock = mockApi({
      ...healthyApi,
      "/api/v1/health": "network-error",
      "/api/v1/health/ready": "network-error",
      "/api/v1/system/info": "network-error",
    });
    renderApp();

    const card = await screen.findByRole("region", { name: "System status" });
    const alert = await within(card).findByRole("alert");
    expect(within(alert).getByText("Status unavailable")).toBeVisible();
    expect(within(alert).getByText(/could not reach the Larkova API/)).toBeVisible();
    expect(topbarStatus()).toHaveTextContent("API unreachable");

    const callsBefore = fetchMock.mock.calls.length;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(fetchMock.mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it("labels every unbuilt area as planned and shows no fabricated numbers", async () => {
    mockApi(healthyApi);
    renderApp();

    for (const [title, milestone] of [
      ["Workforce overview", "M3"],
      ["Task overview", "M2"],
      ["Usage & cost", "M2"],
    ] as const) {
      const panel = await screen.findByRole("region", { name: title });
      expect(within(panel).getByText(`Planned · ${milestone}`)).toBeVisible();
      expect(within(panel).queryByText(/\d/, { selector: "dd" })).not.toBeInTheDocument();
    }
  });
});
