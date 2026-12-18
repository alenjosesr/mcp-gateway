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
