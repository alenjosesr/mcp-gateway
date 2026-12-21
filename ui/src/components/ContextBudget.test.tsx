// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AppBudget, BudgetTool } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { ContextBudgetPanel } from "./ContextBudget";

afterEach(() => {
  vi.unstubAllGlobals();
  focusManager.setFocused(undefined);
});

const tool = (server: string, name: string, tokens: number, calls: number): BudgetTool => ({
  name: `${server}_${name}`,
  server,
  tool: name,
  tokens,
  calls,
  last_called_at: calls ? "2026-12-18T09:00:00Z" : null,
  unused: calls === 0,
});

function budget(over: Partial<AppBudget> = {}): AppBudget {
  return {
    app: "support",
    state: "on",
    tool_count: 4,
    tokens: 1400,
    level: "ok",
    estimate: "An estimate: about 4 characters per token.",
    chars_per_token: 4,
    thresholds: { warn: { tools: 30, tokens: 15000 }, high: { tools: 50, tokens: 30000 } },
    window: { days: 7, wanted_days: 30, since: "2026-12-11T10:00:00Z", app_created_at: "2026-10-01T00:00:00Z" },
    unused_known: true,
    servers: [
      { server: "tickets", tools: 3, tokens: 1000, covers: ["create_ticket", "delete_ticket", "get_ticket", "slow_report"] },
      { server: "docs", tools: 1, tokens: 400, covers: ["search_docs", "get_page"] },
    ],
    rules: [
      { server: "tickets", tools: "all-approved" },
      { server: "docs", tools: ["get_page", "search_docs"] },
    ],
    tools: [tool("tickets", "delete_ticket", 500, 0), tool("docs", "get_page", 400, 0), tool("tickets", "get_ticket", 300, 12), tool("tickets", "create_ticket", 200, 3)],
    ...over,
  };
}

function open(b: AppBudget, props: { rulesDirty?: boolean } = {}) {
  const onRulesChanged = vi.fn();
  const backend = fakeBackend({
    "GET /api/apps/support/budget": b,
    "PUT /api/apps/support/rules": () => ({ ok: true }),
  });
  renderPage(<ContextBudgetPanel app="support" onRulesChanged={onRulesChanged} {...props} />, { path: "/apps/:name", url: "/apps/support" });
  const puts = () => backend.calls.filter((c) => c.method === "PUT");
  return { backend, puts, onRulesChanged };
}

it("keeps the figures when a background refresh fails", async () => {
  let down = false;
  fakeBackend({
    "GET /api/apps/support/budget": () => {
      if (down) throw new Error("connection refused");
      return budget();
    },
  });
  renderPage(<ContextBudgetPanel app="support" />, { path: "/apps/:name", url: "/apps/support" });
  expect(await screen.findByText("Lean")).toBeTruthy();

  down = true;
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true); // refetches, as coming back to the tab does
  });
  expect(await screen.findByText(/Refreshing the context budget didn't work/)).toBeTruthy();
  expect(screen.getByRole("meter", { name: "Tools" })).toBeTruthy();
});

describe("levels", () => {
  it("shows a light list as light, with both thresholds on the meters", async () => {
    open(budget());
    expect(await screen.findByText("Lean")).toBeTruthy();
    const tools = screen.getByRole("meter", { name: "Tools" });
    expect(tools.getAttribute("aria-valuenow")).toBe("4");
    expect(tools.getAttribute("aria-valuetext")).toContain("Heavy above 30, over budget above 50");
    expect(screen.getByRole("meter", { name: "Estimated tokens" }).getAttribute("aria-valuetext")).toContain("≈1.4k: lean");
    expect(screen.queryByText(/too heavy for many clients/)).toBeNull();
  });

  it("warns at 'getting heavy' and explains why", async () => {
    open(budget({ tool_count: 34, level: "warn" }));
    expect(await screen.findByText("Heavy")).toBeTruthy();
    expect(screen.getByText("This list is getting heavy")).toBeTruthy();
    expect(screen.getByText(/less reliably past about 30 to 50 tools/)).toBeTruthy();
    expect(screen.getByRole("meter", { name: "Tools" }).getAttribute("aria-valuetext")).toMatch(/^34: heavy/);
  });

  it("flags 'too heavy' when either measure is past the upper mark", async () => {
    open(budget({ tokens: 31000, level: "high" }));
    expect(await screen.findByText("Over budget")).toBeTruthy();
    expect(screen.getByText("This list is too heavy for many clients")).toBeTruthy();
    // Few tools, but long ones: the advice is about size, not count.
    expect(screen.getByText(/spend about 31k tokens of the model's context/)).toBeTruthy();
    expect(screen.queryByText(/less reliably past/)).toBeNull();
    expect(screen.getByRole("meter", { name: "Estimated tokens" }).getAttribute("aria-valuetext")).toMatch(/^≈31k: over budget/);
  });

  it("says the token figure is an estimate", async () => {
    open(budget());
    expect(await screen.findByText(/An estimate: about 4 characters per token/)).toBeTruthy();
  });
});

describe("unused tools", () => {
  it("lists only the tools with no calls, with the window used", async () => {
    open(budget());
    const heading = await screen.findByRole("heading", { name: "Not called in the last 7 days" });
    expect(heading).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove tickets_delete_ticket from support" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove docs_get_page from support" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Remove tickets_get_ticket from support" })).toBeNull();
    // The data window is shorter than 30 days, and the panel says so.
    expect(screen.getByText(/Calls are kept for 7 days \(MCPGW_LOG_DAYS\)/)).toBeTruthy();
  });

  it("doesn't claim 'unused' for an app younger than the window", async () => {
    open(budget({ unused_known: false, window: { days: 7, wanted_days: 30, since: "2026-12-11T10:00:00Z", app_created_at: new Date().toISOString() } }));
    expect(await screen.findByRole("heading", { name: "Not called yet" })).toBeTruthy();
    expect(screen.getByText(/aren't proven unused yet/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /Not called in the last/ })).toBeNull();
  });

  it("shows the biggest six first, and the rest on request", async () => {
    const many = Array.from({ length: 9 }, (_, i) => tool("tickets", `t${i}`, 900 - i * 10, 0));
    open(budget({ tools: many, tool_count: 9 }));
    await screen.findByRole("button", { name: "Remove tickets_t0 from support" });
    expect(screen.queryByRole("button", { name: "Remove tickets_t6 from support" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show all 9" }));
    expect(screen.getByRole("button", { name: "Remove tickets_t8 from support" })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Remove all 9/ })).toBeTruthy();
  });

  it("says so when every tool is used", async () => {
    open(budget({ tools: [tool("tickets", "get_ticket", 300, 12)], tool_count: 1 }));
    expect(await screen.findByText("Every tool was called in the last 7 days.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /Not called/ })).toBeNull();
  });
});

describe("removing tools", () => {
  it("asks first, then drops the tool from a list rule through the rules endpoint", async () => {
    const { puts, onRulesChanged } = open(budget());
    fireEvent.click(await screen.findByRole("button", { name: "Remove docs_get_page from support" }));
    expect(puts()).toEqual([]); // nothing changes on the first click

    const dialog = screen.getByRole("dialog", { name: "Remove docs_get_page from support?" });
    expect(within(dialog).queryByText(/no longer be added by themselves/)).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove tool" }));

    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].path).toBe("/api/apps/support/rules");
    expect(puts()[0].body).toEqual([
      { server: "tickets", tools: "all-approved" },
      { server: "docs", tools: ["search_docs"] },
    ]);
    await waitFor(() => expect(onRulesChanged).toHaveBeenCalled());
  });

  it("changes nothing when cancelled", async () => {
    const { puts } = open(budget());
    fireEvent.click(await screen.findByRole("button", { name: "Remove docs_get_page from support" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(puts()).toEqual([]);
  });

  it("warns that an all-approved rule becomes a fixed list, and keeps every other tool", async () => {
    const { puts } = open(budget());
    fireEvent.click(await screen.findByRole("button", { name: "Remove tickets_delete_ticket from support" }));
    const dialog = screen.getByRole("dialog", { name: "Remove tickets_delete_ticket from support?" });
    expect(within(dialog).getByText("New tools of tickets will no longer be added by themselves")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove and switch to a list" }));

    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].body).toEqual([
      // slow_report isn't served right now (say its server is down), but the rule gave it: it stays.
      { server: "tickets", tools: ["create_ticket", "get_ticket", "slow_report"] },
      { server: "docs", tools: ["get_page", "search_docs"] },
    ]);
  });

  it("keeps a rule for some groups exactly as it was", async () => {
    const crm = budget({
      tool_count: 3,
      servers: [{ server: "crm", tools: 3, tokens: 900, covers: ["delete_customer", "list_customers", "old_report"] }],
      rules: [
        { server: "crm", tools: ["list_customers", "old_report"] },
        { server: "crm", tools: ["delete_customer"], groups: ["crm-admins"] },
      ],
      tools: [tool("crm", "old_report", 400, 0), tool("crm", "delete_customer", 300, 2), tool("crm", "list_customers", 200, 9)],
    });
    const { puts } = open(crm);
    fireEvent.click(await screen.findByRole("button", { name: "Remove crm_old_report from support" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove tool" }));

    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].body).toEqual([
      { server: "crm", tools: ["list_customers"] },
      // Not turned into a rule for everyone.
      { server: "crm", tools: ["delete_customer"], groups: ["crm-admins"] },
    ]);
  });

  it("turns an all-approved rule for some groups into a list for the same groups", async () => {
    const crm = budget({
      tool_count: 3,
      servers: [{ server: "crm", tools: 3, tokens: 900, covers: ["delete_customer", "export_all", "list_customers", "old_report"] }],
      rules: [
        { server: "crm", tools: ["list_customers"] },
        { server: "crm", tools: "all-approved", groups: ["crm-admins"] },
      ],
      tools: [tool("crm", "old_report", 400, 0), tool("crm", "delete_customer", 300, 2), tool("crm", "list_customers", 200, 9)],
    });
    const { puts } = open(crm);
    fireEvent.click(await screen.findByRole("button", { name: "Remove crm_old_report from support" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("New tools of crm will no longer be added by themselves")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove and switch to a list" }));

    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].body).toEqual([
      { server: "crm", tools: ["list_customers"] },
      // Everything else all-approved gave the group, served right now or not (export_all).
      { server: "crm", tools: ["delete_customer", "export_all", "list_customers"], groups: ["crm-admins"] },
    ]);
  });

  it("removes every unused tool at once", async () => {
    const { puts } = open(budget());
    fireEvent.click(await screen.findByRole("button", { name: /Remove all 2/ }));
    const dialog = screen.getByRole("dialog", { name: "Remove 2 tools from support?" });
    expect(within(dialog).getByText("tickets_delete_ticket")).toBeTruthy();
    expect(within(dialog).getByText("docs_get_page")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove and switch to a list" }));

    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].body).toEqual([
      { server: "tickets", tools: ["create_ticket", "get_ticket", "slow_report"] },
      { server: "docs", tools: ["search_docs"] },
    ]);
  });

  it("waits while the rules editor has unsaved changes", async () => {
    open(budget(), { rulesDirty: true });
    const button = await screen.findByRole("button", { name: "Remove docs_get_page from support" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Save or undo your rule changes above first.")).toBeTruthy();
  });

  it("uses the danger style for its remove buttons", async () => {
    open(budget());
    const button = await screen.findByRole("button", { name: "Remove docs_get_page from support" });
    expect(button.className).toContain("border-bad");
  });
});
