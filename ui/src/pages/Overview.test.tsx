// @vitest-environment jsdom
import { screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { Overview, Stats } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { OverviewPage } from "./Overview";

afterEach(() => vi.unstubAllGlobals());

const OVERVIEW: Overview = {
  needs_you: [],
  servers: { working: 2 },
  checklist: { server: true, approved: true, app: true, connected: true },
  gateways: [],
  local_setup: false,
};

function stats(errors: number): Stats {
  return {
    window: "1h",
    calls: 100,
    errors,
    error_rate: errors / 100,
    p95_ms: 12,
    series: [],
    by_server: [],
    by_app: [],
  } as Stats;
}

it("says '1 call failed', not '1 calls failed'", async () => {
  fakeBackend({ "GET /api/overview": OVERVIEW, "GET /api/activity/stats": stats(1) });
  renderPage(<OverviewPage />, { path: "/", url: "/" });
  expect(await screen.findByText("1 call failed")).toBeTruthy();
});

it("uses the plural for other counts", async () => {
  fakeBackend({ "GET /api/overview": OVERVIEW, "GET /api/activity/stats": stats(3) });
  renderPage(<OverviewPage />, { path: "/", url: "/" });
  expect(await screen.findByText("3 calls failed")).toBeTruthy();
});

it("asks to trim an app whose tool list is too heavy", async () => {
  const needs = [{ kind: "budget", text: "support gets 64 tools, about 41,000 tokens of its model's context", link: "/apps/support" }];
  fakeBackend({ "GET /api/overview": { ...OVERVIEW, needs_you: needs }, "GET /api/activity/stats": stats(0) });
  renderPage(<OverviewPage />, { path: "/", url: "/" });
  const item = (await screen.findByText(/support gets 64 tools/)).closest("li")!;
  const link = within(item).getByRole("link", { name: "Trim its tools" });
  expect(link.getAttribute("href")).toBe("/apps/support");
  expect(item.textContent).toContain("models choose tools less reliably");
  expect(item.querySelector(".dot")?.className).toContain("text-warn");
});
