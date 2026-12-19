// @vitest-environment jsdom
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ServerDetail, Stats } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { ServerDetailPage } from "./ServerDetail";

afterEach(() => vi.unstubAllGlobals());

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

function open() {
  const backend = fakeBackend({
    "GET /api/servers/tickets": SERVER,
    "GET /api/activity/changes": [],
    "GET /api/activity/stats": stats("1h"),
  });
  renderPage(<ServerDetailPage />, { path: "/servers/:name", url: "/servers/tickets" });
  const statsCalls = () => backend.calls.filter((c) => c.path.startsWith("/api/activity/stats")).map((c) => new URL(c.path, "http://x").searchParams);
  return { statsCalls };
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
