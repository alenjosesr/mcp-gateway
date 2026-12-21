// @vitest-environment jsdom
/** The server list's row menu: delete with the shared confirmation, file entries, drafts, viewers. */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ServerDetail, ServerSummary } from "../api/types";
import { RoleProvider, VIEWER_HINT, type Role } from "../lib/role";
import { fakeBackend, renderPage } from "../test/render";
import { ServersPage } from "./Servers";

afterEach(() => vi.unstubAllGlobals());

const BASE: ServerSummary = {
  name: "tickets",
  title: "Ticket server",
  description: "",
  owner: "support-platform",
  state: "on",
  source: "ui",
  url: "http://tickets:9001/mcp",
  status: "up",
  last_check_at: null,
  last_ok_at: null,
  last_error: null,
  protocol: null,
  server_version: null,
  sign_in: null,
  timeout_s: 30,
  max_in_flight: 10,
  hide_errors: false,
  on_change: "review",
  tools_approved: 4,
  tools_pending: 0,
};
const TICKETS = BASE;
const SCRATCH: ServerSummary = { ...BASE, name: "scratch", title: "Scratch", tools_approved: 0 };
const WIKI: ServerSummary = { ...BASE, name: "wiki", title: "Wiki", source: "platform-team", tools_approved: 0 };
const DRAFT: ServerSummary = { ...BASE, name: "billing", title: "billing", state: "draft", status: "new", tools_approved: 0 };

const detail = (s: ServerSummary, apps: string[] = []): ServerDetail => ({
  ...s,
  problem: null,
  tools: [],
  apps: apps.map((name) => ({ name, tools: "all-approved" })),
  token: null,
});

function open(role: Role = "admin") {
  let list = [TICKETS, SCRATCH, WIKI, DRAFT];
  const backend = fakeBackend({
    "GET /api/servers": () => list,
    "GET /api/servers/tickets": detail(TICKETS, ["support-assistant"]),
    "GET /api/servers/scratch": detail(SCRATCH),
    "PATCH /api/servers/tickets": { ok: true },
    "POST /api/servers/tickets/test": { steps: [{ ok: true, text: "Reached the server" }], warnings: [] },
    ...Object.fromEntries(
      ["tickets", "scratch", "billing"].map((n) => [
        `DELETE /api/servers/${n}`,
        () => {
          list = list.filter((s) => s.name !== n);
          return { ok: true };
        },
      ]),
    ),
  });
  renderPage(
    <RoleProvider role={role}>
      <ServersPage />
    </RoleProvider>,
    { path: "/servers", url: "/servers" },
  );
  const deletes = () => backend.calls.filter((c) => c.method === "DELETE").map((c) => c.path);
  return { backend, deletes };
}

async function menuOf(name: string) {
  fireEvent.click(await screen.findByRole("button", { name: `Actions for ${name}` }));
  return screen.getByRole("menu");
}

it("deletes a server from the list: the menu opens the confirmation, which wants the name typed", async () => {
  const { deletes } = open();
  const menu = await menuOf("tickets");
  expect(within(menu).getAllByRole("menuitem").map((m) => m.textContent)).toEqual(["Open", "Test", "Switch off", "Delete…"]);
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Delete…" }));
  expect(screen.queryByRole("menu")).toBeNull();
  const dialog = await screen.findByRole("dialog", { name: "Delete tickets?" });
  // What goes: the apps that lose its tools, and its rules and approvals.
  expect(await within(dialog).findByText("support-assistant")).toBeTruthy();
  expect(within(dialog).getByText(/rules and approvals are deleted too \(4 approved tools\)/)).toBeTruthy();
  const confirm = within(dialog).getByRole("button", { name: "Delete tickets" });
  expect((confirm as HTMLButtonElement).disabled).toBe(true);
  const typed = within(dialog).getByLabelText("Type tickets to confirm");
  fireEvent.change(typed, { target: { value: "ticket" } });
  expect((confirm as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(confirm);
  expect(deletes()).toEqual([]);
  fireEvent.change(typed, { target: { value: "tickets" } });
  expect((confirm as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(confirm);
  await waitFor(() => expect(deletes()).toEqual(["/api/servers/tickets"]));
  expect(await screen.findByText("tickets is deleted, with its rules and approvals.")).toBeTruthy();
  // The row leaves the list.
  await waitFor(() => expect(screen.queryByRole("link", { name: "tickets" })).toBeNull(), { timeout: 2000 });
});

it("doesn't ask for the name when nothing would be lost", async () => {
  const { deletes } = open();
  fireEvent.click(within(await menuOf("scratch")).getByRole("menuitem", { name: "Delete…" }));
  const dialog = await screen.findByRole("dialog", { name: "Delete scratch?" });
  expect(await within(dialog).findByText("No app uses it.")).toBeTruthy();
  expect(within(dialog).queryByLabelText(/Type scratch/)).toBeNull();
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete scratch" }));
  await waitFor(() => expect(deletes()).toEqual(["/api/servers/scratch"]));
});

it("keeps Delete in the menu of a file entry, off, with the reason", async () => {
  const { deletes } = open();
  const menu = await menuOf("wiki");
  const item = within(menu).getByRole("menuitem", { name: "Delete…" });
  const reason = "Managed by platform-team; remove it from the files and apply with --prune, or switch it off.";
  expect(item.getAttribute("aria-disabled")).toBe("true");
  expect(item.getAttribute("title")).toBe(reason);
  expect(within(menu).getByText(reason).id).toBe(item.getAttribute("aria-describedby"));
  fireEvent.click(item);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(deletes()).toEqual([]);
  // Switching off is still allowed for a file entry.
  expect(within(menu).getByRole("menuitem", { name: "Switch off" }).hasAttribute("aria-disabled")).toBe(false);
});

it("discards a draft from the list", async () => {
  const { deletes } = open();
  const menu = await menuOf("billing");
  expect(within(menu).getAllByRole("menuitem").map((m) => m.textContent)).toEqual(["Continue setup", "Discard draft…"]);
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Discard draft…" }));
  const dialog = await screen.findByRole("dialog", { name: "Discard the draft billing?" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Discard draft" }));
  await waitFor(() => expect(deletes()).toEqual(["/api/servers/billing"]));
  expect(await screen.findByText("The draft billing is discarded.")).toBeTruthy();
});

it("locks every change in the menu for a viewer, and keeps Open", async () => {
  open("viewer");
  const menu = await menuOf("tickets");
  for (const name of ["Test", "Switch off", "Delete…"]) {
    const item = within(menu).getByRole("menuitem", { name });
    expect(item.getAttribute("aria-disabled")).toBe("true");
    expect(item.getAttribute("title")).toBe(VIEWER_HINT);
  }
  expect(within(menu).getByRole("menuitem", { name: "Open" }).hasAttribute("aria-disabled")).toBe(false);
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Delete…" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("offers a draft's Continue setup link only to people who may change things", async () => {
  open("viewer");
  await screen.findByRole("button", { name: "Actions for billing" });
  expect(screen.queryByRole("link", { name: "Continue setup" })).toBeNull(); // it ends in a 403 for a viewer
});

it("keeps a draft's Continue setup link for an admin", async () => {
  open("admin");
  const link = await screen.findByRole("link", { name: "Continue setup" });
  expect(link.getAttribute("href")).toBe("/servers/new?continue=billing");
});

it("works from the keyboard: arrows open and move, Esc closes and returns focus", async () => {
  open();
  const button = await screen.findByRole("button", { name: "Actions for tickets" });
  fireEvent.keyDown(button, { key: "ArrowDown" });
  const menu = screen.getByRole("menu");
  expect(button.getAttribute("aria-expanded")).toBe("true");
  expect(document.activeElement).toBe(within(menu).getByRole("menuitem", { name: "Open" }));
  fireEvent.keyDown(menu, { key: "ArrowDown" });
  expect(document.activeElement).toBe(within(menu).getByRole("menuitem", { name: "Test" }));
  fireEvent.keyDown(menu, { key: "End" });
  expect(document.activeElement).toBe(within(menu).getByRole("menuitem", { name: "Delete…" }));
  fireEvent.keyDown(menu, { key: "Escape" });
  expect(screen.queryByRole("menu")).toBeNull();
  expect(document.activeElement).toBe(button);
});

it("tests and switches a server from the menu, with a toast", async () => {
  const { backend } = open();
  fireEvent.click(within(await menuOf("tickets")).getByRole("menuitem", { name: "Test" }));
  expect(await screen.findByText("tickets works: 1 check passed.")).toBeTruthy();
  fireEvent.click(within(await menuOf("tickets")).getByRole("menuitem", { name: "Switch off" }));
  await waitFor(() => expect(backend.calls.find((c) => c.method === "PATCH")?.body).toEqual({ state: "off" }));
  expect(await screen.findByText("tickets is switched off. Apps can't call it.")).toBeTruthy();
});
