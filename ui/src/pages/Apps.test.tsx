// @vitest-environment jsdom
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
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

it("deletes an app from its row menu; one that has connected wants its name typed", async () => {
  const ok = { tools: 1, tokens: 100, level: "ok" as const };
  const backend = fakeBackend({
    "GET /api/apps": [{ ...app("bot", ok), last_used_at: new Date().toISOString() }, { ...app("files", ok), source: "platform-team" }],
    "DELETE /api/apps/bot": { ok: true },
  });
  renderPage(<AppsPage />, { path: "/apps", url: "/apps" });
  fireEvent.click(await screen.findByRole("button", { name: "Actions for files" }));
  expect(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Delete…" }).getAttribute("aria-disabled")).toBe("true");
  fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: "Actions for bot" }));
  expect(within(screen.getByRole("menu")).getAllByRole("menuitem").map((m) => m.textContent)).toEqual(["Open", "Try it", "Switch off", "Delete…"]);
  fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Delete…" }));
  const dialog = await screen.findByRole("dialog", { name: "Delete bot?" });
  const confirm = within(dialog).getByRole("button", { name: "Delete bot" }) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);
  fireEvent.change(within(dialog).getByLabelText("Type bot to confirm"), { target: { value: "bot" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(backend.calls.filter((c) => c.method === "DELETE").map((c) => c.path)).toEqual(["/api/apps/bot"]));
  expect(await screen.findByText("bot is deleted, with its rules and keys.")).toBeTruthy();
});
