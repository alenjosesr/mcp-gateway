// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AppDetail, Stats } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { RoleProvider, VIEWER_HINT, type Role } from "../lib/role";
import { AppDetailPage } from "./AppDetail";

afterEach(() => {
  vi.unstubAllGlobals();
  focusManager.setFocused(undefined);
});

const connect = { claude_code: "claude mcp add", claude_code_project: "{}", cursor: "{}", vscode: "{}", python: "print()" };
const APP: AppDetail = {
  name: "support-assistant",
  title: "Support assistant",
  owner: "support",
  state: "on",
  calls_per_minute: 60,
  source: "ui",
  last_used_at: null,
  rules: [],
  keys: [{ id: "k1", name: "first key", prefix: "mgw_abc", expires_at: "2027-03-01T00:00:00Z", last_used_at: null, expires_soon: false }],
  connected: false,
  connect,
  connect_servers: {},
  clients: [],
  oidc_issuer: null,
};

const STATS: Stats = { window: "1h", calls: 42, errors: 5, error_rate: 5 / 42, p95_ms: null, series: [], by_server: [], by_app: [] };

function open(role: Role = "admin", app: AppDetail = APP) {
  const backend = fakeBackend({
    "GET /api/apps/support-assistant": app,
    "GET /api/servers": [],
    "GET /api/activity/stats": STATS,
    "POST /api/apps/support-assistant/keys": () => ({ key: "mgw_new_secret_key", key_prefix: "mgw_new", expires_at: "2027-06-01T00:00:00Z", connect, connect_servers: {} }),
  });
  const page = renderPage(
    <RoleProvider role={role}>
      <AppDetailPage />
    </RoleProvider>,
    { path: "/apps/:name", url: "/apps/support-assistant" },
  );
  return { backend, ...page };
}

describe("adding a second key", () => {
  it("asks for a name and expiry first, then shows the key once", async () => {
    const { backend } = open();
    fireEvent.click(await screen.findByRole("button", { name: "Add a second key" }));

    // Nothing is created by the click itself.
    expect(backend.calls.filter((c) => c.method === "POST")).toEqual([]);
    const dialog = screen.getByRole("dialog", { name: /Add a key/ });
    const name = within(dialog).getByLabelText("Name") as HTMLInputElement;
    expect(name.value).toBe("second key");
    expect((within(dialog).getByRole("radio", { name: "90 days" }) as HTMLInputElement).checked).toBe(true);
    expect(within(dialog).getAllByRole("radio").map((r) => (r as HTMLInputElement).value)).toEqual(["30", "90", "180", "365"]);

    fireEvent.change(name, { target: { value: "laptop" } });
    fireEvent.click(within(dialog).getByRole("radio", { name: "180 days" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));

    await waitFor(() => expect(screen.getByText("mgw_new_secret_key")).toBeTruthy());
    expect(backend.calls.filter((c) => c.method === "POST")).toEqual([{ method: "POST", path: "/api/apps/support-assistant/keys", body: { name: "laptop", days: 180 } }]);
  });

  it("creates nothing when cancelled", async () => {
    const { backend } = open();
    fireEvent.click(await screen.findByRole("button", { name: "Add a second key" }));
    fireEvent.click(within(screen.getByRole("dialog", { name: /Add a key/ })).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /Add a key/ })).toBeNull());
    expect(backend.calls.filter((c) => c.method === "POST")).toEqual([]);
  });
});

it("keeps the page and an open dialog when a background refresh fails", async () => {
  let down = false;
  fakeBackend({
    "GET /api/apps/support-assistant": () => {
      if (down) throw new Error("connection refused");
      return APP;
    },
    "GET /api/servers": [],
    "GET /api/activity/stats": STATS,
  });
  renderPage(
    <RoleProvider role="admin">
      <AppDetailPage />
    </RoleProvider>,
    { path: "/apps/:name", url: "/apps/support-assistant" },
  );
  fireEvent.click(await screen.findByRole("button", { name: "Add a second key" }));
  const name = () => within(screen.getByRole("dialog", { name: /Add a key/ })).getByLabelText("Name") as HTMLInputElement;
  fireEvent.change(name(), { target: { value: "laptop" } });

  down = true;
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true); // refetches, as coming back to the tab does
  });
  expect(await screen.findByText(/Refreshing support-assistant didn't work/)).toBeTruthy();
  expect(name().value).toBe("laptop");
});

describe("unsaved changes", () => {
  it("shows a hint and asks before leaving the page", async () => {
    const { router } = open();
    const title = (await screen.findByLabelText("Title")) as HTMLInputElement;
    expect(screen.queryByText("Unsaved changes")).toBeNull();

    fireEvent.change(title, { target: { value: "Support bot" } });
    expect(screen.getByText("Unsaved changes")).toBeTruthy();

    // Leaving is blocked and asks first; staying keeps the edit.
    fireEvent.click(screen.getByRole("link", { name: "Go elsewhere" }));
    const ask = await screen.findByRole("dialog", { name: "Leave without saving?" });
    expect(router.state.location.pathname).toBe("/apps/support-assistant");
    fireEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Leave without saving?" })).toBeNull());
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Support bot");

    // Leaving on purpose works.
    fireEvent.click(screen.getByRole("link", { name: "Go elsewhere" }));
    fireEvent.click(within(await screen.findByRole("dialog", { name: "Leave without saving?" })).getByRole("button", { name: "Leave and discard" }));
    await screen.findByRole("heading", { name: "Elsewhere" });
  });

  it("warns when the tab is closed with edits, and not without", async () => {
    open();
    const title = (await screen.findByLabelText("Title")) as HTMLInputElement;
    const clean = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);

    fireEvent.change(title, { target: { value: "Support bot" } });
    const dirty = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });

  it("lets you leave freely when nothing changed", async () => {
    open();
    await screen.findByLabelText("Title");
    fireEvent.click(screen.getByRole("link", { name: "Go elsewhere" }));
    await screen.findByRole("heading", { name: "Elsewhere" });
  });
});

it("draws the key's Delete button in the same danger style as the app's", async () => {
  open();
  const buttons = await screen.findAllByRole("button", { name: "Delete" });
  expect(buttons).toHaveLength(2); // the app, and its one key
  for (const b of buttons) expect(b.className).toContain("border-bad");
});

it("shows the traffic of this app only", async () => {
  const { backend } = open();
  const traffic = await screen.findByRole("region", { name: "Traffic" });
  expect(await within(traffic).findByText("42", {}, { timeout: 2000 })).toBeTruthy();
  expect(within(traffic).getByText("5 failed")).toBeTruthy();
  expect(within(traffic).getByText("–")).toBeTruthy(); // no timings yet
  const asked = backend.calls.filter((c) => c.path.startsWith("/api/activity/stats")).map((c) => new URL(c.path, "http://x").searchParams);
  expect(asked.map((p) => [p.get("app"), p.get("window"), p.get("server")])).toEqual([["support-assistant", "1h", null]]);
  expect(within(traffic).getByRole("link", { name: "See the calls" }).getAttribute("href")).toBe("/activity?app=support-assistant");
});

describe("saving the rules", () => {
  it("shows the stored rules afterwards, with nothing left to save", async () => {
    // The server stores what was sent, sorted, and returns it on the next GET,
    // a little later, as a real network would.
    let saved = false;
    let stored: AppDetail = { ...APP, rules: [{ server: "tickets", tools: ["get_ticket"] }] };
    const tool = (name: string) => ({ id: name, name, exposed_name: `tickets_${name}`, state: "approved", offered: true, description: "", may_change_data: false, destructive: false, decided_by: null, decided_at: null });
    const backend = fakeBackend({
      "GET /api/apps/support-assistant": () => (saved ? new Promise((done) => setTimeout(() => done(stored), 50)) : stored),
      "GET /api/apps/support-assistant/budget": () => {
        throw new Error("not needed");
      },
      "GET /api/servers": [],
      "GET /api/servers/tickets": { name: "tickets", tools: [tool("get_ticket"), tool("create_ticket")], apps: [], token: null, problem: null },
      "GET /api/activity/stats": STATS,
      "PUT /api/apps/support-assistant/rules": (body: unknown) => {
        const rules = (body as AppDetail["rules"]).map((r) => ({ ...r, tools: r.tools === "all-approved" ? r.tools : [...r.tools].sort() }));
        stored = { ...stored, rules };
        saved = true;
        return rules;
      },
    });
    renderPage(<AppDetailPage />, { path: "/apps/:name", url: "/apps/support-assistant" });

    const create = (await screen.findByRole("checkbox", { name: /tickets_create_ticket/ })) as HTMLInputElement;
    expect(create.checked).toBe(false);
    fireEvent.click(create);
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    const save = screen.getByRole("button", { name: "Save rules" }) as HTMLButtonElement;
    fireEvent.click(save);

    await waitFor(() => expect(backend.calls.some((c) => c.method === "PUT")).toBe(true));
    await waitFor(() => expect(screen.queryByText("Unsaved changes")).toBeNull());
    expect((screen.getByRole("checkbox", { name: /tickets_create_ticket/ }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("checkbox", { name: /tickets_get_ticket/ }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("button", { name: "Save rules" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("a viewer", () => {
  it("sees the app, its keys and its client IDs, and can change none of them", async () => {
    const { backend } = open("viewer", { ...APP, oidc_issuer: "https://sso.example.com/realms/acme" });
    await screen.findByRole("button", { name: "Add a second key" });
    const locked = (el: HTMLElement) => el.getAttribute("aria-disabled") === "true" && el.getAttribute("title") === VIEWER_HINT;
    expect(locked(screen.getByRole("switch", { name: "support-assistant switched on" }))).toBe(true);
    expect(locked(screen.getByRole("button", { name: "Add a second key" }))).toBe(true);
    for (const del of screen.getAllByRole("button", { name: "Delete" })) expect(locked(del)).toBe(true);
    // Rules and details read as text, not as a form that can't be saved.
    expect(screen.queryByRole("button", { name: "Save rules" })).toBeNull();
    expect(screen.getByText("Viewers see the rules; an admin changes them.")).toBeTruthy();
    expect((screen.getByLabelText("Title") as HTMLInputElement).readOnly).toBe(true);
    expect(screen.getByText("first key")).toBeTruthy();
    expect(screen.queryByLabelText("Add a client ID")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add a second key" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(backend.calls.filter((c) => c.method !== "GET")).toEqual([]);
  });
});
