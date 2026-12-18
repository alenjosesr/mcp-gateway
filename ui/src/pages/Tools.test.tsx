// @vitest-environment jsdom
import { screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ToolRow } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { ToolsPage } from "./Tools";

afterEach(() => vi.unstubAllGlobals());

it("shows the description and marks of a tool that is only waiting for review", async () => {
  const row: ToolRow = {
    name: "tickets_delete_ticket",
    server: "tickets",
    tool: "delete_ticket",
    state: "needs_review",
    apps: [],
    description: "Delete a ticket for good.",
    may_change_data: true,
    destructive: true,
    definition_pending: true,
  };
  fakeBackend({ "GET /api/tools": [row] });
  renderPage(<ToolsPage />, { path: "/tools", url: "/tools" });
  expect(await screen.findByText("Delete a ticket for good.")).toBeTruthy();
  expect(screen.getByText("may change data")).toBeTruthy();
  expect(screen.getByText("may delete data")).toBeTruthy();
  expect(screen.getByText("From the definition waiting for review")).toBeTruthy();
});

it("says a tool with only rejected definitions is rejected, not waiting for review", async () => {
  const row: ToolRow = {
    name: "tickets_delete_ticket",
    server: "tickets",
    tool: "delete_ticket",
    state: "rejected",
    apps: [],
    description: "",
    may_change_data: null,
    destructive: null,
    definition_pending: false,
  };
  fakeBackend({ "GET /api/tools": [row] });
  renderPage(<ToolsPage />, { path: "/tools", url: "/tools" });
  expect(await screen.findByText("rejected")).toBeTruthy();
  expect(screen.queryByText(/waiting for review/)).toBeNull();
});

it("keeps app and tool names whole: cut with a tooltip, never broken at a hyphen", async () => {
  const row: ToolRow = {
    name: "tickets_search_tickets",
    server: "tickets",
    tool: "search_tickets",
    state: "ok",
    apps: ["support-assistant", "release-notes"],
    description: "Find tickets whose title contains the text, newest first, at most fifty.",
    may_change_data: false,
    destructive: false,
    definition_pending: false,
  };
  fakeBackend({ "GET /api/tools": [row] });
  renderPage(<ToolsPage />, { path: "/tools", url: "/tools" });
  const app = await screen.findByRole("link", { name: "support-assistant" });
  expect(app.className).toContain("truncate"); // nowrap + ellipsis
  expect(app.getAttribute("title")).toBe("support-assistant");
  const tool = screen.getByText("tickets_search_tickets");
  expect(tool.className).toContain("truncate");
  expect(tool.getAttribute("title")).toBe("tickets_search_tickets");
  const description = screen.getByText(/Find tickets whose title/);
  expect(description.className).toContain("line-clamp-2");
  expect(description.getAttribute("title")).toBe(row.description);
});
