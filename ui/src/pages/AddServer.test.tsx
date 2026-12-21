// @vitest-environment jsdom
/** Add server's Test step, reached from a draft's Continue setup. */
import { screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ServerDetail } from "../api/types";
import { RoleProvider, VIEWER_HINT, type Role } from "../lib/role";
import { fakeBackend, renderPage } from "../test/render";
import { AddServerPage } from "./AddServer";

afterEach(() => vi.unstubAllGlobals());

const DRAFT: ServerDetail = {
  name: "billing",
  title: "billing",
  description: "",
  owner: "",
  state: "draft",
  source: "ui",
  url: "http://billing:9001/mcp",
  status: "new",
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
  tools: [],
  apps: [],
  token: null,
};

function open(role: Role) {
  const backend = fakeBackend({
    "GET /api/servers/billing": DRAFT,
    "POST /api/servers/billing/test": { ok: true, steps: [{ ok: true, text: "Reached the server" }], tools: [], warnings: [] },
  });
  renderPage(
    <RoleProvider role={role}>
      <AddServerPage />
    </RoleProvider>,
    { path: "/servers/new", url: "/servers/new?continue=billing" },
  );
  const tests = () => backend.calls.filter((c) => c.method === "POST" && c.path === "/api/servers/billing/test");
  return { tests };
}

it("doesn't run the test for a viewer, who may not, and locks Test again", async () => {
  const { tests } = open("viewer");
  const again = await screen.findByRole("button", { name: "Test again" });
  expect(again.getAttribute("aria-disabled")).toBe("true");
  expect(again.getAttribute("title")).toBe(VIEWER_HINT);
  await new Promise((r) => setTimeout(r, 50));
  expect(tests()).toEqual([]);
});

it("runs the test once on arrival for an admin", async () => {
  const { tests } = open("admin");
  await waitFor(() => expect(tests()).toHaveLength(1));
  expect(await screen.findByText("Reached the server")).toBeTruthy();
});
