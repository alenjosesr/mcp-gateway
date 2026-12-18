// @vitest-environment jsdom
/** Entries from files in Git, admin keys, allowed-host sources and proposals (ADR sections 7, 10, 12). */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AdminKey, AppDetail, Approval, SettingsPage as SettingsData } from "../api/types";
import { AppDetailPage } from "../pages/AppDetail";
import { ApprovalsPage } from "../pages/Approvals";
import { SettingsPage } from "../pages/Settings";
import { RoleProvider, type Role } from "../lib/role";
import { fakeBackend, renderPage } from "../test/render";
import { canDelete, switchState } from "./SourceBadge";

afterEach(() => vi.unstubAllGlobals());

const connect = { claude_code: "", claude_code_project: "{}", cursor: "{}", vscode: "{}", python: "" };
const FILE_APP: AppDetail = {
  name: "support-assistant",
  title: "Support assistant",
  owner: "support",
  state: "on",
  calls_per_minute: 60,
  source: "support-platform",
  last_used_at: null,
  rules: [
    { server: "tickets", tools: ["get_ticket", "search_tickets"] },
    { server: "tickets", tools: ["delete_ticket"], groups: ["/support-leads"] },
  ],
  keys: [],
  connected: false,
  connect,
  connect_servers: {},
  clients: [],
  oidc_issuer: null,
};

function openApp(app: AppDetail) {
  const backend = fakeBackend({
    [`GET /api/apps/${app.name}`]: app,
    "GET /api/servers": [],
    [`PATCH /api/apps/${app.name}`]: (body: unknown) => ({ ...app, ...(body as object) }),
  });
  renderPage(<AppDetailPage />, { path: "/apps/:name", url: `/apps/${app.name}` });
  return backend;
}

describe("an app from files in Git", () => {
  it("names its source, shows its rules read-only and offers no edits", async () => {
    openApp(FILE_APP);
    const badge = await screen.findByTitle("Managed by support-platform; change it in Git.");
    expect(badge.textContent).toContain("Git: support-platform");
    expect(document.body.textContent).toContain("get_ticket, search_tickets");
    expect(document.body.textContent).toContain("delete_ticket (only for people in /support-leads)");
    expect(screen.queryByRole("button", { name: "Save rules" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect((screen.getByLabelText("Title") as HTMLInputElement).readOnly).toBe(true);
  });

  it("can still be switched off by an admin", async () => {
    const backend = openApp(FILE_APP);
    fireEvent.click(await screen.findByRole("switch", { name: "support-assistant switched on" }));
    await waitFor(() => expect(backend.calls.filter((c) => c.method === "PATCH")).toEqual([{ method: "PATCH", path: "/api/apps/support-assistant", body: { state: "off" } }]));
  });

  it("when pruned, can't be switched on here but can be deleted", async () => {
    openApp({ ...FILE_APP, state: "pruned" });
    const toggle = await screen.findByRole("switch", { name: "support-assistant switched on" });
    expect((toggle as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: "Delete" })).toBeTruthy();
    expect(screen.getByText("pruned")).toBeTruthy();
  });

  it("made in the UI stays editable", async () => {
    openApp({ ...FILE_APP, source: "ui" });
    expect(await screen.findByRole("button", { name: "Save rules" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Delete" })).toBeTruthy();
    expect(screen.queryByText(/Git:/)).toBeNull();
    expect((screen.getByLabelText("Title") as HTMLInputElement).readOnly).toBe(false);
  });
});

describe("the rules for file entries", () => {
  it("lets an admin switch any entry, except a pruned one on, and delete only pruned ones", () => {
    expect(switchState("ui", "pruned").canSwitch).toBe(true);
    expect(switchState("team-a", "on").canSwitch).toBe(true);
    expect(switchState("team-a", "off").canSwitch).toBe(true);
    expect(switchState("team-a", "pruned")).toEqual({ canSwitch: false, why: "Removed from the files of team-a. Add it back there to switch it on." });
    expect(canDelete("ui", "on").ok).toBe(true);
    expect(canDelete("team-a", "pruned").ok).toBe(true);
    expect(canDelete("team-a", "on").ok).toBe(false);
    expect(canDelete("team-a", "off").ok).toBe(false);
  });
});

const SETTINGS: SettingsData = {
  version: "0.2.0",
  hosts: [{ host: "tickets.internal", kind: "internal", allow_http: false, sources: ["support-platform", "ui"], channels: [] }],
  copies: [],
  runtime: {
    public_url: "https://mcp.example.com",
    ui_url: "https://mcp.example.com",
    audience: "https://mcp.example.com/mcp",
    max_stale: "0:05:00",
    log_days: 7,
    log_people: "id",
    local_setup: false,
    company_login: { issuer: null, preset: null, apps: false, console: false, name: null, client_id: null, admin_groups: [], viewer_groups: [], answers: null },
    metrics: true,
    trace_link: null,
    proxy: false,
    secrets_dir: "/run/secrets/mcpgw",
    notify_retry: "0:00:30",
    notify_attempts: 6,
    notify_repeat: "0:30:00",
  },
  left_out: [],
};
const KEY: AdminKey = {
  id: "k1",
  name: "docs CI",
  prefix: "mgwa_abc123",
  source: "docs-team",
  permissions: ["apply", "propose"],
  servers: ["docs", "search"],
  expires_at: "2027-03-19T00:00:00Z",
  expired: false,
  expires_soon: false,
  created_at: "2026-12-19T00:00:00Z",
  last_used_at: null,
};

function openSettings(keys: AdminKey[], extra: Record<string, unknown> = {}, role: Role = "admin") {
  const backend = fakeBackend({
    "GET /api/settings": SETTINGS,
    "GET /api/notifications": { events: [], channels: [] },
    "GET /api/admin-keys": () => keys,
    ...extra,
  });
  renderPage(
    <RoleProvider role={role}>
      <SettingsPage />
    </RoleProvider>,
    { path: "/settings", url: "/settings" },
  );
  return backend;
}

describe("admin keys in Settings", () => {
  it("makes a key for one source and shows it once", async () => {
    const keys: AdminKey[] = [];
    const backend = openSettings(keys, {
      "POST /api/admin-keys": () => {
        keys.push(KEY);
        return { ...KEY, key: "mgwa_the_secret_key" };
      },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Make an admin key" }));
    const dialog = screen.getByRole("dialog", { name: "Make an admin key" });
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "docs CI" } });
    const source = within(dialog).getByLabelText("Source");
    fireEvent.change(source, { target: { value: "ui" } });
    expect(within(dialog).getByText(/not 'ui'/)).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: "Make key" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(source, { target: { value: "docs-team" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /^propose/ }));
    fireEvent.change(within(dialog).getByLabelText("Other servers its rules may name"), { target: { value: "docs, search" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Make key" }));

    const reveal = await screen.findByRole("dialog", { name: "The admin key for docs-team" });
    expect(within(reveal).getByLabelText("The new admin key").textContent).toBe("mgwa_the_secret_key");
    expect(backend.calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/api/admin-keys", body: { name: "docs CI", source: "docs-team", permissions: ["apply", "propose"], days: 90, servers: ["docs", "search"] } },
    ]);
    fireEvent.click(within(reveal).getByRole("button", { name: "I copied it" }));
    await waitFor(() => expect(document.body.textContent).not.toContain("mgwa_the_secret_key"));
    expect(screen.getByText("mgwa_abc123…")).toBeTruthy();
  });

  it("makes a plan-only key for pull requests", async () => {
    const backend = openSettings([], { "POST /api/admin-keys": () => ({ ...KEY, permissions: ["plan"], key: "mgwa_plan_key" }) });
    fireEvent.click(await screen.findByRole("button", { name: "Make an admin key" }));
    const dialog = screen.getByRole("dialog", { name: "Make an admin key" });
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "docs PR plan" } });
    fireEvent.change(within(dialog).getByLabelText("Source"), { target: { value: "docs-team" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /^apply/ }));
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /^plan/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Make key" }));
    await screen.findByRole("dialog", { name: "The admin key for docs-team" });
    expect(backend.calls.filter((c) => c.method === "POST").map((c) => (c.body as { permissions: string[] }).permissions)).toEqual([["plan"]]);
  });

  it("lets a viewer see the keys but not make or revoke one", async () => {
    openSettings([KEY], {}, "viewer");
    await screen.findByText("mgwa_abc123…");
    for (const name of ["Make an admin key", "Revoke"]) {
      const button = screen.getByRole("button", { name });
      expect(button.getAttribute("aria-disabled")).toBe("true");
      expect(button.getAttribute("title")).toBe("Viewers can't change this");
    }
  });

  it("revokes a key after asking", async () => {
    const backend = openSettings([KEY], { "DELETE /api/admin-keys/k1": { ok: true } });
    fireEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    fireEvent.click(within(screen.getByRole("dialog", { name: "Revoke docs CI?" })).getByRole("button", { name: "Revoke key" }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === "DELETE" && c.path === "/api/admin-keys/k1")).toBe(true));
  });
});

describe("allowed hosts and sources", () => {
  it("shows which sources may use a host and sends the sources an admin adds", async () => {
    const backend = openSettings([], { "POST /api/settings/hosts": { ok: true } });
    expect(await screen.findByText("support-platform, UI")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Host"), { target: { value: "wiki.internal" } });
    fireEvent.change(screen.getByLabelText(/^Sources/), { target: { value: " team-b, ui ,," } });
    fireEvent.click(screen.getByRole("button", { name: "Allow host" }));
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.path === "/api/settings/hosts")).toEqual([
        { method: "POST", path: "/api/settings/hosts", body: { host: "wiki.internal", kind: "internal", allow_http: false, sources: ["team-b", "ui"] } },
      ]),
    );
  });

  it("keeps a host's sources when the field is left empty", async () => {
    const backend = openSettings([], { "POST /api/settings/hosts": { ok: true } });
    fireEvent.change(await screen.findByLabelText("Host"), { target: { value: "tickets.internal" } });
    fireEvent.click(screen.getByRole("button", { name: "Allow host" }));
    await waitFor(() => expect(backend.calls.filter((c) => c.path === "/api/settings/hosts").map((c) => c.body)).toEqual([{ host: "tickets.internal", kind: "internal", allow_http: false }]));
  });
});

const PROPOSAL: Approval = {
  id: "d1",
  server: "tickets",
  tool: "search_tickets",
  exposed_name: "tickets_search_tickets",
  first_seen_at: "2026-12-19T09:00:00Z",
  definition: { name: "search_tickets", description: "Search", inputSchema: { type: "object", properties: { q: { type: "string" } }, required: ["q"] } },
  previous: { name: "search_tickets", description: "Search", inputSchema: { type: "object", properties: { q: { type: "string" } } } },
  hidden_characters: [],
  may_change_data: false,
  destructive: false,
  apps: [],
  name_problem: null,
  proposed_by: "admin key ci (support-platform) from https://staging.example.com/mcp",
  refuses_old_inputs: ["q is now required"],
};

describe("a proposal before a rollout", () => {
  it("says who proposed it and warns when old inputs may be refused", async () => {
    fakeBackend({ "GET /api/approvals": [PROPOSAL] });
    renderPage(<ApprovalsPage />, { path: "/approvals", url: "/approvals" });
    const badge = await screen.findByText("proposed before a rollout");
    expect(badge.getAttribute("title")).toContain("from https://staging.example.com/mcp");
    expect(screen.getByText("Apps that still use the approved version may be refused")).toBeTruthy();
    expect(screen.getByText("q is now required")).toBeTruthy();
  });

  it("shows neither for an ordinary change", async () => {
    fakeBackend({ "GET /api/approvals": [{ ...PROPOSAL, proposed_by: null, refuses_old_inputs: [] }] });
    renderPage(<ApprovalsPage />, { path: "/approvals", url: "/approvals" });
    await screen.findByText("tickets_search_tickets");
    expect(screen.queryByText("proposed before a rollout")).toBeNull();
    expect(screen.queryByText(/may be refused/)).toBeNull();
  });
});
