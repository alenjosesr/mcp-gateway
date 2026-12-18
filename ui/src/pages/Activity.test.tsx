// @vitest-environment jsdom
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CallRow } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { ActivityPage, CALL_LIMIT } from "./Activity";

afterEach(() => vi.unstubAllGlobals());

const call = (id: number, result: string): CallRow => ({
  ts: "2026-12-18T10:00:00Z",
  id: String(id),
  app: "support-assistant",
  server: "tickets",
  tool: "get_ticket",
  result,
  detail: null,
  duration_ms: 12,
  gateway_copy: "gw-1",
  trace_id: null,
});

function open(rows: CallRow[]) {
  const backend = fakeBackend({ "GET /api/activity/calls": rows, "GET /api/apps": [], "GET /api/servers": [], "GET /api/activity/changes": [] });
  renderPage(<ActivityPage />, { path: "/activity", url: "/activity" });
  return backend;
}

describe("calls", () => {
  it("shows refusals in amber and errors in red, each row faintly tinted", async () => {
    open([call(1, "ok"), call(2, "not_allowed"), call(3, "tool_error")]);
    // The same words are in the Result filter; take the badges in the rows.
    const inRow = (text: string) => screen.getAllByText(text).find((el) => el.closest("li"))!;
    await waitFor(() => expect(inRow("not allowed")).toBeTruthy());
    const refused = inRow("not allowed");
    const error = inRow("tool error");
    expect(refused.className).toContain("text-warn");
    expect(error.className).toContain("text-bad");
    expect(refused.closest("li")?.className).toContain("var(--warn)");
    expect(error.closest("li")?.className).toContain("var(--bad)");
    expect(inRow("ok").closest("li")?.getAttribute("data-result")).toBe("ok");
  });

  it("waits for a pause in typing before filtering by tool", async () => {
    const backend = open([call(1, "ok")]);
    await screen.findAllByText("12 ms"); // in the row on wide screens, in the details on phones
    const box = screen.getByLabelText("Tool (server's own name)");
    for (const text of ["g", "ge", "get"]) fireEvent.change(box, { target: { value: text } });
    const toolCalls = () => backend.calls.filter((c) => c.path.includes("tool="));
    expect(toolCalls()).toEqual([]);
    await waitFor(() => expect(toolCalls().length).toBe(1), { timeout: 1500 });
    expect(toolCalls()[0].path).toContain("tool=get");
  });

  it("links the trace ID to the tracing tool when a trace link is set", async () => {
    open([{ ...call(1, "ok"), trace_id: "abc123", trace_url: "https://traces.example/trace/abc123" }, { ...call(2, "ok"), trace_id: "def456" }]);
    const link = await screen.findByRole("link", { name: "abc123", hidden: true });
    expect(link.getAttribute("href")).toBe("https://traces.example/trace/abc123");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(screen.queryByRole("link", { name: "def456", hidden: true })).toBeNull();
    expect(screen.getByText("def456").tagName).toBe("CODE");
  });

  it("says when the list stops at its limit", async () => {
    open(Array.from({ length: CALL_LIMIT }, (_, i) => call(i, "ok")));
    expect(await screen.findByText(/Showing the latest 200 calls/)).toBeTruthy();
  });

  it("says nothing about a limit below it", async () => {
    open([call(1, "ok")]);
    await screen.findAllByText("12 ms"); // in the row on wide screens, in the details on phones
    expect(screen.queryByText(/Showing the latest/)).toBeNull();
  });
});
