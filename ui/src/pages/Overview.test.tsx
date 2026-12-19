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

it("points a failing notification channel to Settings > Notifications", async () => {
  const needs = [{ kind: "notify", text: "Notification channel ops can't deliver: tokens answered HTTP 404", link: "/settings#notifications", since: "2026-12-19T09:00:00Z" }];
  fakeBackend({ "GET /api/overview": { ...OVERVIEW, needs_you: needs }, "GET /api/activity/stats": stats(0) });
  renderPage(<OverviewPage />, { path: "/", url: "/" });
  const item = (await screen.findByText(/Notification channel ops/)).closest("li")!;
  expect(within(item).getByRole("link", { name: "Open settings" }).getAttribute("href")).toBe("/settings#notifications");
  expect(item.textContent).toContain("don't arrive");
  expect(item.querySelector(".dot")?.className).toContain("text-bad");
});

it("puts each item's button under its text on a phone, beside it from 640 px", async () => {
  const needs = [{ kind: "approvals", text: "2 tool definitions wait for review", link: "/approvals" }];
  fakeBackend({ "GET /api/overview": { ...OVERVIEW, needs_you: needs }, "GET /api/activity/stats": stats(0) });
  renderPage(<OverviewPage />, { path: "/", url: "/" });
  const item = (await screen.findByText(/wait for review/)).closest("li")!;
  const below = within(item).getByRole("link", { name: "Review" }).parentElement!;
  expect(below.hasAttribute("data-aside-below")).toBe(true);
  // Full width (so on its own line) under 640 px, its natural width beside the text above.
  expect(below.className.split(" ")).toEqual(expect.arrayContaining(["basis-full", "sm:basis-auto"]));
  expect(below.parentElement!.className).toContain("flex-wrap");
});
