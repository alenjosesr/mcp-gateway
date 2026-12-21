// @vitest-environment jsdom
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CallRow } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { ActivityPage, PAGE_SIZE } from "./Activity";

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

function open(rows: CallRow[] | ((body: unknown, path: string) => unknown)) {
  const calls = typeof rows === "function" ? rows : { items: rows, next: null };
  const backend = fakeBackend({ "GET /api/activity/calls": calls, "GET /api/apps": [], "GET /api/servers": [], "GET /api/activity/changes": [] });
  return backend;
}

function renderAt(url: string) {
  renderPage(<ActivityPage />, { path: "/activity", url });
}

describe("calls", () => {
  it("shows refusals in amber and errors in red, each row faintly tinted", async () => {
    open([call(1, "ok"), call(2, "not_allowed"), call(3, "tool_error")]);
    renderAt("/activity");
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
    renderAt("/activity");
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
    renderAt("/activity");
    const link = await screen.findByRole("link", { name: "abc123", hidden: true });
    expect(link.getAttribute("href")).toBe("https://traces.example/trace/abc123");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(screen.queryByRole("link", { name: "def456", hidden: true })).toBeNull();
    expect(screen.getByText("def456").tagName).toBe("CODE");
  });

  it("loads the next page after the last row, keeps the filters, and pauses live updates", async () => {
    const first = Array.from({ length: PAGE_SIZE }, (_, i) => call(i, "ok"));
    const backend = open((_body, path) => {
      const q = new URL(path, "http://x").searchParams;
      return q.get("cursor") === "c1" ? { items: [call(900, "tool_error")], next: null } : { items: first, next: "c1" };
    });
    renderAt("/activity?app=support-assistant&result=ok");
    const more = await screen.findByRole("button", { name: `Load ${PAGE_SIZE} more` });
    expect(screen.getByRole("button", { name: "Live, every 5 s" })).toBeTruthy();
    fireEvent.click(more);
    await waitFor(() => expect(screen.getAllByText("tool error").some((el) => el.closest("li"))).toBe(true));
    const paged = backend.calls.filter((c) => c.path.includes("cursor="));
    expect(paged).toHaveLength(1);
    const q = new URL(paged[0].path, "http://x").searchParams;
    expect(Object.fromEntries(q)).toEqual({ app: "support-assistant", result: "ok", limit: String(PAGE_SIZE), cursor: "c1" });
    expect(screen.getAllByRole("listitem").filter((li) => li.closest("[aria-label=Calls]"))).toHaveLength(PAGE_SIZE + 1);
    expect(screen.queryByRole("button", { name: /Load \d+ more/ })).toBeNull();
    expect(screen.getByText(/51 calls, all of them/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Paused" })).toBeTruthy();
  });

  it("offers no more when the server says there is no next page", async () => {
    open([call(1, "ok")]);
    renderAt("/activity");
    await screen.findAllByText("12 ms"); // in the row on wide screens, in the details on phones
    expect(screen.queryByRole("button", { name: /Load \d+ more/ })).toBeNull();
    expect(screen.getByText(/1 call, all of them/)).toBeTruthy();
  });

  it("keeps the one-call link from Try it working with paging", async () => {
    const backend = open([call(7, "ok")]);
    renderAt("/activity?call=7");
    await screen.findByText(/Showing one call/);
    const q = new URL(backend.calls.find((c) => c.path.startsWith("/api/activity/calls"))!.path, "http://x").searchParams;
    expect(q.get("call")).toBe("7");
    expect(q.get("limit")).toBe(String(PAGE_SIZE));
  });

  it("asks for the one call by time and ID, and drops both for all calls", async () => {
    const backend = open([call(7, "ok")]);
    renderAt("/activity?call=7&ts=2026-12-21T16%3A23%3A02.920176Z");
    await screen.findByText(/Showing one call/);
    const q = new URL(backend.calls.find((c) => c.path.startsWith("/api/activity/calls"))!.path, "http://x").searchParams;
    expect([q.get("call"), q.get("ts")]).toEqual(["7", "2026-12-21T16:23:02.920176Z"]);

    fireEvent.click(screen.getByRole("button", { name: "Show all calls" }));
    await waitFor(() => expect(screen.queryByText(/Showing one call/)).toBeNull());
    const last = new URL(backend.calls.filter((c) => c.path.startsWith("/api/activity/calls")).at(-1)!.path, "http://x").searchParams;
    expect([last.get("call"), last.get("ts")]).toEqual([null, null]);
  });

  it("keeps the one-call banner's full stop next to the call ID", async () => {
    open([call(7, "ok")]);
    renderAt("/activity?call=7");
    const banner = (await screen.findByText(/Showing one call/)).closest("p")!;
    const code = banner.querySelector("code")!;
    expect(banner.textContent).not.toContain(" .");
    expect(banner.textContent).toContain("Showing one call, 7. It appears");
    // The banner is a wrapping flex row: loose text in it would be a flex item of its
    // own, set apart by the gap. The ID and its full stop stay together on one line.
    expect([...banner.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.textContent!.trim())).toBe(false);
    expect(code.parentElement!.textContent).toBe("7.");
    expect(code.parentElement!.className).toContain("whitespace-nowrap");
  });
});
