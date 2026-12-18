// @vitest-environment jsdom
import { screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AppSummary, BudgetSummary } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { AppsPage } from "./Apps";

afterEach(() => vi.unstubAllGlobals());

const app = (name: string, budget: BudgetSummary): AppSummary => ({
  name,
  title: name,
  owner: "",
  state: "on",
  calls_per_minute: 60,
  source: "ui",
  last_used_at: null,
  rules: [],
  budget,
});

it("shows each app's context budget, louder when it is heavy", async () => {
  fakeBackend({
    "GET /api/apps": [app("small", { tools: 4, tokens: 1400, level: "ok" }), app("big", { tools: 64, tokens: 41000, level: "high" })],
  });
  renderPage(<AppsPage />, { path: "/apps", url: "/apps" });
  const small = (await screen.findByText("4 tools · ≈1.4k tokens")).closest("span[title]")!;
  const big = screen.getByText("64 tools · ≈41k tokens").closest("span[title]")!;
  expect(small.className).toContain("text-muted");
  expect(big.className).toContain("text-bad");
  expect(big.textContent).toContain("over budget");
  expect(big.getAttribute("title")).toContain("an estimate");
});
