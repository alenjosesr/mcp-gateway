// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import type { ServerDetail, Stats } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { RoleProvider, VIEWER_HINT, type Role } from "../lib/role";
import { ServerDetailPage } from "./ServerDetail";

afterEach(() => {
  vi.unstubAllGlobals();
  focusManager.setFocused(undefined);
});

const SERVER: ServerDetail = {
  name: "tickets",
  title: "Ticket server",
  description: "",
  owner: "support-platform",
  state: "on",
  source: "ui",
  url: "http://tickets:9001/mcp",
  status: "up",
  last_check_at: null,
  last_ok_at: null,
  last_error: null,
  protocol: null,
  server_version: null,
  sign_in: null,
  timeout_s: 30,
  max_in_flight: 10,
  hide_errors: false,
  on_change: "review",
  tools_approved: 0,
  tools_pending: 0,
  problem: null,
  tools: [
    {
      id: "d1",
      name: "delete_ticket",
      exposed_name: "tickets_delete_ticket",
      state: "rejected",
      offered: true,
      description: "Delete a ticket for good.",
      may_change_data: true,
      destructive: true,
      decided_by: "admin",
      decided_at: null,
    },
  ],
  apps: [],
  token: null,
};

function stats(window: Stats["window"]): Stats {
  return { window, calls: 1234, errors: 3, error_rate: 3 / 1234, p95_ms: 87, series: [], by_server: [], by_app: [] };
}

function open(role: Role = "admin", server: ServerDetail = SERVER) {
  const backend = fakeBackend({
    "GET /api/servers/tickets": server,
    "PATCH /api/servers/tickets": { ok: true },
    "GET /api/activity/changes": [],
    "GET /api/activity/stats": stats("1h"),
  });
  renderPage(
    <RoleProvider role={role}>
      <ServerDetailPage />
    </RoleProvider>,
    { path: "/servers/:name", url: "/servers/tickets" },
  );
  const statsCalls = () => backend.calls.filter((c) => c.path.startsWith("/api/activity/stats")).map((c) => new URL(c.path, "http://x").searchParams);
  return { statsCalls, backend };
}

it("shows the traffic of this server only, and switches the time window", async () => {
  const { statsCalls } = open();
  const traffic = await screen.findByRole("region", { name: "Traffic" });
  expect(await within(traffic).findByText("1,234", {}, { timeout: 2000 })).toBeTruthy();
  expect(within(traffic).getByText("3 failed")).toBeTruthy();
  expect(await within(traffic).findByText("87 ms", {}, { timeout: 2000 })).toBeTruthy();
  expect(statsCalls().map((p) => [p.get("server"), p.get("window"), p.get("app")])).toEqual([["tickets", "1h", null]]);
  expect(within(traffic).getByRole("link", { name: "See the calls" }).getAttribute("href")).toBe("/activity?server=tickets");

  fireEvent.click(within(traffic).getByRole("button", { name: "24 hours" }));
  await waitFor(() => expect(statsCalls().at(-1)?.get("window")).toBe("24h"));
  expect(statsCalls().at(-1)?.get("server")).toBe("tickets");
});

it("labels a rejected definition 'rejected'", async () => {
  open();
  const tools = await screen.findByRole("table", { name: "Tools of tickets" });
  expect(within(tools).getByText("rejected")).toBeTruthy();
});

it("locks every change for a viewer, and keeps reading open", async () => {
  const { statsCalls } = open("viewer");
  await screen.findByRole("table", { name: "Tools of tickets" });
  for (const name of ["Test", "Edit", "Delete"]) {
    const button = screen.getByRole("button", { name });
    expect(button.getAttribute("aria-disabled"), name).toBe("true");
    expect(button.getAttribute("title"), name).toBe(VIEWER_HINT);
  }
  expect(screen.getByRole("switch", { name: "tickets switched on" }).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(screen.queryByRole("dialog")).toBeNull(); // no "delete tickets?" question
  // Reading isn't a change: the time window still switches.
  const traffic = screen.getByRole("region", { name: "Traffic" });
  fireEvent.click(within(traffic).getByRole("button", { name: "24 hours" }));
  await waitFor(() => expect(statsCalls().at(-1)?.get("window")).toBe("24h"));
});

it("leaves every control usable for an admin", async () => {
  open("admin");
  await screen.findByRole("table", { name: "Tools of tickets" });
  for (const name of ["Test", "Edit", "Delete"]) {
    expect(screen.getByRole("button", { name }).getAttribute("aria-disabled"), name).toBeNull();
  }
});

it("lets an admin, not the files, choose automatic approval for a server from files", async () => {
  const { backend } = open("admin", { ...SERVER, source: "support-platform" });
  const choice = await screen.findByRole("combobox", { name: "When a tool changes" });
  expect((choice as HTMLSelectElement).value).toBe("review");
  fireEvent.change(choice, { target: { value: "accept" } });
  await waitFor(() => expect(backend.calls.filter((c) => c.method === "PATCH")).toEqual([{ method: "PATCH", path: "/api/servers/tickets", body: { on_change: "accept" } }]));
});

it("locks that choice for a viewer", async () => {
  open("viewer", { ...SERVER, source: "support-platform" });
  const choice = await screen.findByRole("combobox", { name: "When a tool changes" });
  expect((choice as HTMLSelectElement).disabled).toBe(true);
});

it("keeps that choice in Edit for a server made in the UI", async () => {
  open("admin");
  await screen.findByRole("table", { name: "Tools of tickets" });
  expect(screen.queryByRole("combobox", { name: "When a tool changes" })).toBeNull();
});

it("doesn't choose automatic approval again for a new address unless the admin does", async () => {
  const { backend } = open("admin", { ...SERVER, on_change: "accept" });
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Address"), { target: { value: "http://tickets:9002/mcp" } });
  expect(within(dialog).getByText(/A new address switches automatic approval off/)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(backend.calls.some((c) => c.method === "PATCH")).toBe(true));
  const body = backend.calls.find((c) => c.method === "PATCH")?.body as Record<string, unknown>;
  expect(body.url).toBe("http://tickets:9002/mcp");
  expect("on_change" in body && body.on_change !== undefined).toBe(false);
});

it("ends with a danger zone that opens the shared delete confirmation", async () => {
  const { backend } = open();
  const zone = await screen.findByRole("region", { name: "Delete this server" });
  fireEvent.click(within(zone).getByRole("button", { name: "Delete this server…" }));
  const dialog = await screen.findByRole("dialog", { name: "Delete tickets?" });
  expect(await within(dialog).findByText("No app uses it.")).toBeTruthy();
  expect(backend.calls.some((c) => c.method === "DELETE")).toBe(false);
});

it("explains in the danger zone why a file entry can't be deleted here", async () => {
  open("admin", { ...SERVER, source: "platform-team" });
  const zone = await screen.findByRole("region", { name: "Delete this server" });
  expect(within(zone).getByText("Managed by platform-team; remove it from the files and apply with --prune, or switch it off.")).toBeTruthy();
  expect((within(zone).getByRole("button", { name: "Delete this server…" }) as HTMLButtonElement).disabled).toBe(true);
});

it("keeps the page and an open Edit dialog when a background refresh fails", async () => {
  let down = false;
  fakeBackend({
    "GET /api/servers/tickets": () => {
      if (down) throw new Error("connection refused");
      return SERVER;
    },
    "GET /api/activity/stats": stats("1h"),
  });
  renderPage(
    <RoleProvider role="admin">
      <ServerDetailPage />
    </RoleProvider>,
    { path: "/servers/:name", url: "/servers/tickets" },
  );
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  const owner = within(await screen.findByRole("dialog")).getByLabelText("Owner") as HTMLInputElement;
  fireEvent.change(owner, { target: { value: "half-typed" } });

  down = true;
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true); // refetches, as coming back to the tab does
  });
  expect(await screen.findByText(/Refreshing tickets didn't work/)).toBeTruthy();
  expect((within(screen.getByRole("dialog")).getByLabelText("Owner") as HTMLInputElement).value).toBe("half-typed");
  expect(screen.getByRole("table", { name: "Tools of tickets" })).toBeTruthy();
});

it("asks the gateway for this server's history only, once the panel opens", async () => {
  const { backend } = open();
  await screen.findByRole("table", { name: "Tools of tickets" });
  const changeCalls = () => backend.calls.filter((c) => c.path.startsWith("/api/activity/changes"));
  expect(changeCalls()).toEqual([]); // nothing while History is closed

  fireEvent.click(screen.getByRole("button", { name: /History/ }));
  await waitFor(() => expect(changeCalls().map((c) => c.path)).toEqual(["/api/activity/changes?server=tickets&limit=200"]));
  expect(await screen.findByText("No changes recorded.")).toBeTruthy();
});
