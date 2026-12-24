import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { CONTENT_SECURITY_POLICY, securityHeadersPlugin, securityMetaTags } from "@/app/csp";
import { resetSetupTokenForTests } from "@/lib/setup-token";

import { healthyApi, mockApi, renderApp, sessionBody, signedOut } from "./test-utils";

const TOKEN = "SetupTokenAbcdefghijklmnopqrstuvwxyz0123456789";
const PASSWORD = "a-strong-test-passphrase";

const errorBody = (code: string, message: string) => ({
  error: { code, message, details: [], request_id: "req-1" },
});

describe("authentication guard", () => {
  it("redirects signed-out users to the login page", async () => {
    mockApi({ ...healthyApi, ...signedOut });
    const { router } = renderApp("/clients");

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/login");
  });

  it("signs in and returns to the requested page", async () => {
    const user = userEvent.setup();
    let signedIn = false;
    const api = mockApi({
      ...healthyApi,
      "GET /api/v1/auth/session": () => (signedIn ? { status: 200, body: sessionBody() } : signedOut["GET /api/v1/auth/session"]),
      "POST /api/v1/auth/login": () => {
        signedIn = true;
        return { status: 200, body: sessionBody() };
      },
    });
    const { router } = renderApp("/clients");

    await user.type(await screen.findByLabelText("Email"), "owner@example.com");
    await user.type(screen.getByLabelText("Password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Clients" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/clients");
    const login = api.requests.find((r) => r.path === "/api/v1/auth/login");
    expect(JSON.parse(login?.body ?? "{}")).toEqual({ email: "owner@example.com", password: PASSWORD });
  });

  it("shows one generic message for any failed sign-in and clears the password", async () => {
    const user = userEvent.setup();
    mockApi({
      ...healthyApi,
      ...signedOut,
      "POST /api/v1/auth/login": { status: 401, body: errorBody("invalid_credentials", "Invalid email or password.") },
    });
    renderApp("/login");

    await user.type(await screen.findByLabelText("Email"), "owner@example.com");
    await user.type(screen.getByLabelText("Password"), "wrong-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
    expect(screen.getByLabelText("Password")).toHaveValue("");
  });

  it.each([
    {
      failure: "a 502 from the proxy",
      response: { status: 502 },
      message: "Sign-in is temporarily unavailable. Try again shortly.",
    },
    {
      failure: "a 503 from the API",
      response: { status: 503, body: errorBody("service_unavailable", "Sign-in is temporarily unavailable.") },
      message: "Sign-in is temporarily unavailable. Try again shortly.",
    },
    {
      failure: "a dropped connection",
      response: "network-error" as const,
      message: "The Larkova API could not be reached.",
    },
  ])("does not blame the credentials for $failure", async ({ response, message }) => {
    const user = userEvent.setup();
    mockApi({ ...healthyApi, ...signedOut, "POST /api/v1/auth/login": response });
    renderApp("/login");

    await user.type(await screen.findByLabelText("Email"), "owner@example.com");
    await user.type(screen.getByLabelText("Password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(message);
    expect(alert).not.toHaveTextContent("Invalid email or password.");
    expect(screen.getByLabelText("Password")).toHaveValue("");
  });
});

describe("CSRF protection", () => {
  it("sends the session CSRF token on state-changing requests and adopts rotated tokens", async () => {
    const user = userEvent.setup();
    const api = mockApi({
      ...healthyApi,
      "GET /api/v1/clients": { status: 200, body: [], headers: { "X-CSRF-Token": "rotated-csrf-token-000000000000000000000" } },
      "POST /api/v1/clients": { status: 201, body: { id: "c1", name: "Acme", slug: "acme", status: "active",
                                                     access_role: "client_manager", access_basis: "owner" } },
    });
    renderApp("/clients");

    await user.type(await screen.findByLabelText("New client name"), "Acme");
    await user.click(screen.getByRole("button", { name: /Create client/ }));

    await waitFor(() => expect(api.requests.some((r) => r.method === "POST")).toBe(true));
    const post = api.requests.find((r) => r.method === "POST" && r.path === "/api/v1/clients");
    expect(post?.headers.get("X-CSRF-Token")).toBe("rotated-csrf-token-000000000000000000000");
    const reads = api.requests.filter((r) => r.method === "GET");
    expect(reads.every((r) => r.headers.get("X-CSRF-Token") === null)).toBe(true);
  });
});

describe("one-time setup link page", () => {
  beforeEach(() => {
    resetSetupTokenForTests();
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  function storageContents(): string {
    const dump = (storage: Storage) =>
      Array.from({ length: storage.length }, (_, i) => `${storage.key(i)}=${storage.getItem(storage.key(i) ?? "")}`);
    return [...dump(window.localStorage), ...dump(window.sessionStorage), document.cookie].join("|");
  }

  it("strips the token from the URL immediately and sends it only in the POST body", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", `/setup#token=${TOKEN}`);
    const api = mockApi({ ...healthyApi, ...signedOut, "POST /api/v1/auth/setup": { status: 200, body: sessionBody() } });
    renderApp("/setup");

    expect(await screen.findByRole("heading", { name: "Set up your account" })).toBeVisible();
    expect(window.location.hash).toBe("");
    expect(window.location.href).not.toContain(TOKEN);

    await user.type(screen.getByLabelText("New password"), PASSWORD);
    await user.type(screen.getByLabelText("Confirm password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Activate account" }));

    await waitFor(() => expect(api.requests.some((r) => r.path === "/api/v1/auth/setup")).toBe(true));
    const carrying = api.requests.filter((r) => r.body.includes(TOKEN) || r.path.includes(TOKEN));
    expect(carrying.map((r) => `${r.method} ${r.path}`)).toEqual(["POST /api/v1/auth/setup"]);
    expect(JSON.parse(carrying[0]?.body ?? "{}")).toMatchObject({ token: TOKEN, password: PASSWORD });
    expect(storageContents()).not.toContain(TOKEN);
  });

  it("never shows the token in error messages", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", `/setup#token=${TOKEN}`);
    mockApi({
      ...healthyApi,
      ...signedOut,
      "POST /api/v1/auth/setup": { status: 400, body: errorBody("invalid_setup_link", `bad ${TOKEN}`) },
    });
    renderApp("/setup");

    await user.type(await screen.findByLabelText("New password"), PASSWORD);
    await user.type(screen.getByLabelText("Confirm password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Activate account" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("invalid or has expired");
    expect(document.body.textContent).not.toContain(TOKEN);
  });

  it("explains what to do when opened without a token", async () => {
    window.history.replaceState(null, "", "/setup");
    mockApi({ ...healthyApi, ...signedOut });
    renderApp("/setup");

    expect(await screen.findByRole("heading", { name: "Setup link required" })).toBeVisible();
  });
});

describe("signed-in experience", () => {
  it("signs out through the API and returns to the login page", async () => {
    const user = userEvent.setup();
    let signedIn = true;
    const api = mockApi({
      ...healthyApi,
      "GET /api/v1/auth/session": () => (signedIn ? { status: 200, body: sessionBody() } : signedOut["GET /api/v1/auth/session"]),
      "POST /api/v1/auth/logout": () => {
        signedIn = false;
        return { status: 204 };
      },
    });
    const { router } = renderApp("/dashboard");

    await user.click(await screen.findByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeVisible();
    expect(router.state.location.pathname).toBe("/login");
    const logout = api.requests.find((r) => r.path === "/api/v1/auth/logout");
    expect(logout?.headers.get("X-CSRF-Token")).toBe(sessionBody().csrf_token);
  });

  it("hides actions the user is not permitted to perform", async () => {
    mockApi({ ...healthyApi, "GET /api/v1/auth/session": { status: 200, body: sessionBody("member") } });
    renderApp("/clients");

    expect(await screen.findByRole("heading", { level: 1, name: "Clients" })).toBeVisible();
    expect(screen.queryByRole("form", { name: "Create client" })).not.toBeInTheDocument();
  });

  it("shows a new member's setup link once, then forgets it", async () => {
    const user = userEvent.setup();
    const link = `http://127.0.0.1:5173/setup#token=${TOKEN}`;
    mockApi({
      ...healthyApi,
      "GET /api/v1/members": { status: 200, body: [] },
      "POST /api/v1/members": {
        status: 201,
        body: { user_id: "u2", email: "new@example.com", display_name: "New", role: "member",
                user_status: "active", activated: false, setup_link: link },
      },
    });
    renderApp("/settings");

    const form = await screen.findByRole("form", { name: "Add member" });
    await user.type(within(form).getByLabelText("Email"), "new@example.com");
    await user.type(within(form).getByLabelText("Display name"), "New");
    await user.click(within(form).getByRole("button", { name: /Add/ }));

    expect(await screen.findByText(link)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByText(link)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain(TOKEN);
  });
});

describe("content security policy", () => {
  it("allows only same-origin resources", () => {
    expect(CONTENT_SECURITY_POLICY).toContain("default-src 'self'");
    expect(CONTENT_SECURITY_POLICY).toContain("script-src 'self'");
    expect(CONTENT_SECURITY_POLICY).toContain("connect-src 'self'");
    expect(CONTENT_SECURITY_POLICY).not.toMatch(/https?:|unsafe-inline|unsafe-eval|\*/);
  });

  it("is injected into production builds only, with a no-referrer policy", () => {
    const plugin = securityHeadersPlugin();
    const html = plugin.transformIndexHtml("<html><head><title>x</title></head></html>");

    expect(plugin.apply).toBe("build");
    expect(html).toContain('http-equiv="Content-Security-Policy"');
    expect(html).toContain('<meta name="referrer" content="no-referrer" />');
    expect(securityMetaTags()).toContain(CONTENT_SECURITY_POLICY);
  });
});

describe("client page denial handling (404 vs 403)", () => {
  const CLIENT = "00000000-0000-0000-0000-0000000000c1";
  const forbidden = { status: 403, body: errorBody("forbidden", "You do not have permission for this action on this client.") };
  const notFound = { status: 404, body: errorBody("not_found", "Client not found.") };

  it("shows the directory-only access view to admins refused client data (403)", async () => {
    mockApi({
      ...healthyApi,
      "GET /api/v1/auth/session": { status: 200, body: sessionBody("admin") },
      "GET /api/v1/clients": {
        status: 200,
        body: [{ id: CLIENT, name: "Acme", slug: "acme", status: "active", access_role: null, access_basis: "directory" }],
      },
      [`GET /api/v1/clients/${CLIENT}`]: forbidden,
      [`GET /api/v1/clients/${CLIENT}/access`]: { status: 200, body: [] },
      "GET /api/v1/members": { status: 200, body: [] },
    });
    renderApp(`/clients/${CLIENT}`);

    expect(await screen.findByRole("heading", { level: 1, name: "Acme" })).toBeVisible();
    expect(screen.getByText("Directory only")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Brand profile" })).not.toBeInTheDocument();
  });

  it("tells a member without access that the client was not found (404)", async () => {
    mockApi({
      ...healthyApi,
      "GET /api/v1/auth/session": { status: 200, body: sessionBody("member") },
      [`GET /api/v1/clients/${CLIENT}`]: notFound,
    });
    renderApp(`/clients/${CLIENT}`);

    expect(await screen.findByRole("heading", { name: "Client not found" })).toBeVisible();
  });
});
