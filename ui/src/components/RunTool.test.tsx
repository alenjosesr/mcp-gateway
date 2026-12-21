// @vitest-environment jsdom
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { RunResult, ServedTool } from "../api/types";
import { RoleProvider } from "../lib/role";
import { fakeBackend, renderPage } from "../test/render";
import { RunTool } from "./RunTool";

afterEach(() => vi.unstubAllGlobals());

const getTicket: ServedTool = {
  server: "tickets",
  name: "get_ticket",
  description: "Get one ticket by its number.",
  input_schema: { type: "object", properties: { number: { type: "integer", title: "Number" } }, required: ["number"] },
  annotations: { readOnlyHint: true },
  timeout_s: 30,
  cannot_run: null,
};

const deleteTicket: ServedTool = { ...getTicket, name: "delete_ticket", description: "Delete a ticket.", annotations: { readOnlyHint: false, destructiveHint: true } };

const answer: RunResult = {
  call_id: "4f0c5d1e-0000-4000-8000-000000000001",
  ts: "2026-12-21T16:23:02.920176Z",
  result: "ok",
  detail: null,
  duration_ms: 41.7,
  is_error: false,
  content: [{ type: "text", text: '{"number":2,"title":"VPN drops every hour"}' }],
  structured_content: { number: 2, title: "VPN drops every hour" },
  steps: null,
};

function show(served: ServedTool, tool: string) {
  return renderPage(<RunTool app="helper" tool={tool} served={served} />, { path: "/try", url: "/try" });
}

function dialog() {
  return screen.getByRole("dialog");
}

it("asks first, shows exactly what is sent, and runs a read-only tool on one click", async () => {
  const backend = fakeBackend({ "POST /api/try/run": answer });
  show(getTicket, "tickets_get_ticket");
  fireEvent.change(screen.getByLabelText(/number/), { target: { value: "2" } });
  fireEvent.click(screen.getByRole("button", { name: "Run as helper…" }));

  // Nothing is sent before the confirmation.
  expect(backend.calls).toHaveLength(0);
  const d = within(dialog());
  expect(d.getByLabelText("Arguments, exactly as sent").textContent).toBe(JSON.stringify({ number: 2 }, null, 2));
  expect(d.getByText("tickets")).toBeTruthy();
  expect(d.getByText("read-only")).toBeTruthy();
  expect(d.queryByText(/to confirm/)).toBeNull(); // no typed confirmation for read-only

  fireEvent.click(d.getByRole("button", { name: "Run it" }));
  expect(await screen.findByText("The tool answered")).toBeTruthy();
  expect(backend.calls).toEqual([
    { method: "POST", path: "/api/try/run", body: { app: "helper", tool: "tickets_get_ticket", arguments: { number: 2 }, confirm: "tickets_get_ticket" } },
  ]);
  // The time too: with the ID, it is the call log's primary key (#50).
  expect(screen.getByRole("link", { name: "See it in Activity" }).getAttribute("href")).toBe(`/activity?call=${answer.call_id}&ts=2026-12-21T16%3A23%3A02.920176Z`);
  expect(screen.getByText("42 ms")).toBeTruthy();
});

it("needs the tool's name typed before running a tool not marked read-only", async () => {
  const backend = fakeBackend({ "POST /api/try/run": answer });
  show(deleteTicket, "tickets_delete_ticket");
  fireEvent.change(screen.getByLabelText(/number/), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Run as helper…" }));

  const d = within(dialog());
  expect(d.getByText("may change data")).toBeTruthy();
  expect(d.getByText("may delete data")).toBeTruthy();
  const run = d.getByRole("button", { name: "Run it" }) as HTMLButtonElement;
  expect(run.disabled).toBe(true);
  const typed = d.getByLabelText(/to confirm/);
  fireEvent.change(typed, { target: { value: "delete_ticket" } }); // the server's name isn't enough
  expect(run.disabled).toBe(true);
  fireEvent.click(run);
  expect(backend.calls).toHaveLength(0);

  fireEvent.change(typed, { target: { value: "tickets_delete_ticket" } });
  expect(run.disabled).toBe(false);
  fireEvent.click(run);
  await waitFor(() => expect(backend.calls).toHaveLength(1));
  expect(backend.calls[0].body).toMatchObject({ tool: "tickets_delete_ticket", confirm: "tickets_delete_ticket", arguments: { number: 3 } });
});

it("checks JSON arguments against the input schema before asking, and sends nothing", () => {
  const backend = fakeBackend({ "POST /api/try/run": answer });
  show(getTicket, "tickets_get_ticket");
  fireEvent.click(screen.getByRole("button", { name: "JSON" }));
  fireEvent.change(screen.getByLabelText("Arguments (JSON)"), { target: { value: '{"number": "two", "extra": 1}' } });
  fireEvent.click(screen.getByRole("button", { name: "Run as helper…" }));
  expect(screen.getByRole("alert").textContent).toContain("arguments.number: should be integer, not string");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(backend.calls).toHaveLength(0);
});

it("carries values between the form and the JSON editor", () => {
  fakeBackend({});
  show(getTicket, "tickets_get_ticket");
  fireEvent.change(screen.getByLabelText(/number/), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "JSON" }));
  expect((screen.getByLabelText("Arguments (JSON)") as HTMLTextAreaElement).value).toBe('{\n  "number": 5\n}');
  fireEvent.change(screen.getByLabelText("Arguments (JSON)"), { target: { value: '{"number": 9}' } });
  fireEvent.click(screen.getByRole("button", { name: "Form" }));
  expect((screen.getByLabelText(/number/) as HTMLInputElement).value).toBe("9");
});

it("shows a refusal with explain's steps", async () => {
  fakeBackend({
    "POST /api/try/run": {
      ...answer,
      result: "not_allowed",
      is_error: true,
      content: [{ type: "text", text: "Unknown tool: 'tickets_get_ticket'" }],
      structured_content: null,
      steps: [
        { ok: true, text: "The app is switched on" },
        { ok: false, text: "No rule gives helper get_ticket on tickets." },
      ],
    },
  });
  show(getTicket, "tickets_get_ticket");
  fireEvent.change(screen.getByLabelText(/number/), { target: { value: "1" } });
  fireEvent.click(screen.getByRole("button", { name: "Run as helper…" }));
  fireEvent.click(within(dialog()).getByRole("button", { name: "Run it" }));
  expect(await screen.findByText("The gateway refused the call")).toBeTruthy();
  expect(screen.getByText("No rule gives helper get_ticket on tickets.")).toBeTruthy();
  expect(screen.getByText("not allowed")).toBeTruthy();
});

it("cancels a run in progress", async () => {
  // A backend that answers only when the request is aborted.
  vi.stubGlobal(
    "fetch",
    vi.fn((_path: string, init: RequestInit) => new Promise((_resolve, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))))),
  );
  show(getTicket, "tickets_get_ticket");
  fireEvent.change(screen.getByLabelText(/number/), { target: { value: "1" } });
  fireEvent.click(screen.getByRole("button", { name: "Run as helper…" }));
  fireEvent.click(within(dialog()).getByRole("button", { name: "Run it" }));
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(await screen.findByText("Cancelled")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull(); // not shown as a failure
});

it("says why it can't run a tool behind a per-person sign-in, and offers no button", () => {
  fakeBackend({});
  show({ ...getTicket, cannot_run: "tickets signs in as the person who calls. Try it never uses another person's account." }, "tickets_get_ticket");
  expect(screen.getByText(/never uses another person's account/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Run as/ })).toBeNull();
});

it("offers viewers no way to run a tool, only the reason", () => {
  fakeBackend({});
  renderPage(
    <RoleProvider role="viewer">
      <RunTool app="helper" tool="tickets_get_ticket" served={getTicket} />
    </RoleProvider>,
    { path: "/try", url: "/try" },
  );
  expect(screen.getByText("Only admins can run tools")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Run as/ })).toBeNull();
});
