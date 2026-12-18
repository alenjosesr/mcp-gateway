// @vitest-environment jsdom
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { NotificationsPage, NotifyChannel, SettingsPage as SettingsData } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { SettingsPage } from "./Settings";

afterEach(() => vi.unstubAllGlobals());

const SECRET_URL = "https://hooks.slack.com/services/T000/B000/s3cr3tPart";
const SETTINGS: SettingsData = {
  version: "0.1.0",
  hosts: [],
  copies: [],
  runtime: {
    public_url: "https://mcp.example.com",
    ui_url: "https://mcp.example.com",
    audience: "https://mcp.example.com/mcp",
    max_stale: "0:05:00",
    log_days: 7,
    log_people: "id",
    local_setup: false,
    company_login: {
      issuer: null,
      preset: null,
      apps: false,
      console: false,
      name: null,
      client_id: null,
      admin_groups: [],
      viewer_groups: [],
      answers: null,
    },
    metrics: true,
    trace_link: "https://grafana.example.com/explore?trace={trace_id}",
    proxy: true,
    secrets_dir: "/run/secrets/mcpgw",
    notify_retry: "0:00:30",
    notify_attempts: 6,
    notify_repeat: "0:30:00",
  },
  left_out: [],
};
const EVENTS: NotificationsPage["events"] = [
  { id: "review_needed", label: "New or changed tools wait for review" },
  { id: "alert", label: "Alerts, and when they are resolved" },
];
const CHANNEL: NotifyChannel = {
  name: "platform-team",
  kind: "slack",
  host: "hooks.slack.com",
  events: ["review_needed", "alert"],
  enabled: true,
  created_at: "2026-12-19T09:00:00Z",
  updated_at: "2026-12-19T09:00:00Z",
  last: null,
  last_ok_at: null,
  waiting: 0,
  sent_24h: 0,
  failed_24h: 0,
  recent: [],
};

function open(channels: NotifyChannel[], extra: Record<string, unknown> = {}) {
  const backend = fakeBackend({
    "GET /api/settings": SETTINGS,
    "GET /api/notifications": () => ({ events: EVENTS, channels }),
    ...extra,
  });
  renderPage(<SettingsPage />, { path: "/settings", url: "/settings" });
  return backend;
}

describe("notification channels", () => {
  it("adds a channel and never shows its address afterwards", async () => {
    const channels: NotifyChannel[] = [];
    const backend = open(channels, {
      "POST /api/notifications": () => {
        channels.push(CHANNEL);
        return { name: "platform-team", host: "hooks.slack.com" };
      },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Add channel" }));
    const dialog = screen.getByRole("dialog", { name: "Add a notification channel" });
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "platform-team" } });
    fireEvent.change(within(dialog).getByLabelText("Address"), { target: { value: SECRET_URL } });
    fireEvent.click(within(dialog).getByLabelText("Alerts, and when they are resolved"));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save channel" }));

    await screen.findByText("hooks.slack.com");
    expect(backend.calls.filter((c) => c.method === "POST")).toEqual([
      {
        method: "POST",
        path: "/api/notifications",
        body: { name: "platform-team", kind: "slack", url: SECRET_URL, events: ["review_needed"], host_kind: "public", allow_http: false },
      },
    ]);
    expect(screen.queryByRole("dialog", { name: "Add a notification channel" })).toBeNull();
    expect(document.body.textContent).not.toContain("s3cr3tPart");
    const values = [...document.querySelectorAll("input")].map((i) => i.value);
    expect(values.join(" ")).not.toContain("s3cr3tPart");
  });

  it("can't be saved without an event", async () => {
    open([]);
    fireEvent.click(await screen.findByRole("button", { name: "Add channel" }));
    const dialog = screen.getByRole("dialog", { name: "Add a notification channel" });
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "x" } });
    fireEvent.change(within(dialog).getByLabelText("Address"), { target: { value: SECRET_URL } });
    fireEvent.click(within(dialog).getByLabelText("New or changed tools wait for review"));
    fireEvent.click(within(dialog).getByLabelText("Alerts, and when they are resolved"));
    expect(within(dialog).getByText("Choose at least one.")).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: "Save channel" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows the test result inline", async () => {
    let answer = { ok: true, text: "Delivered to hooks.slack.com." };
    const backend = open([CHANNEL], { "POST /api/notifications/platform-team/test": () => answer });
    fireEvent.click(await screen.findByRole("button", { name: "Send test" }));
    const result = () => screen.getAllByRole("status").find((s) => s.textContent?.startsWith("Test"))?.textContent;
    await waitFor(() => expect(result()).toBe("Test message delivered to hooks.slack.com."));

    answer = { ok: false, text: "hooks.slack.com answered HTTP 404" };
    fireEvent.click(screen.getByRole("button", { name: "Send test" }));
    await waitFor(() => expect(result()).toBe("Test failed: hooks.slack.com answered HTTP 404"));
    expect(backend.calls.filter((c) => c.path.endsWith("/test"))).toHaveLength(2);
  });

  it("shows the last delivery, counts and failed messages with their error", async () => {
    const failing: NotifyChannel = {
      ...CHANNEL,
      last: { at: "2026-12-19T10:00:00Z", ok: false, error: "hooks.slack.com answered HTTP 500" },
      last_ok_at: "2026-12-19T08:00:00Z",
      sent_24h: 4,
      failed_24h: 1,
      recent: [
        {
          id: 9,
          event: "alert",
          title: "docs is down",
          state: "failed",
          attempts: 6,
          created_at: "2026-12-19T09:30:00Z",
          sent_at: null,
          next_attempt_at: null,
          error: "hooks.slack.com answered HTTP 500",
        },
        {
          id: 8,
          event: "review_needed",
          title: "tickets: 1 tool definition waits for review",
          state: "sent",
          attempts: 1,
          created_at: "2026-12-19T09:00:00Z",
          sent_at: "2026-12-19T09:00:01Z",
          next_attempt_at: null,
          error: null,
        },
      ],
    };
    open([failing]);
    const toggle = await screen.findByRole("button", { name: /platform-team/ });
    expect(toggle.textContent).toContain("failed");
    expect(within(toggle).getByRole("img", { name: "Last delivery failed" })).toBeTruthy();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("4 sent")).toBeTruthy();
    expect(screen.getByText("1 failed")).toBeTruthy();
    const recent = screen.getByRole("list", { name: "Recent messages to platform-team" });
    const rows = within(recent).getAllByRole("listitem");
    expect(rows[0].textContent).toContain("docs is down");
    expect(rows[0].textContent).toContain("6 tries");
    expect(rows[0].textContent).toContain("hooks.slack.com answered HTTP 500");
    expect(within(rows[1]).getByText("sent")).toBeTruthy();
  });

  it("switches a channel off", async () => {
    const backend = open([CHANNEL], { "PATCH /api/notifications/platform-team": () => ({ ok: true }) });
    fireEvent.click(await screen.findByRole("switch", { name: "Send to platform-team" }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(backend.calls.find((c) => c.method === "PATCH")?.body).toEqual({ enabled: false });
  });
});

describe("this installation", () => {
  it("shows the release 2 settings honestly, secrets only as on or off", async () => {
    open([]);
    const panel = (await screen.findByText("Company login")).closest("dl") as HTMLElement;
    const row = (label: string) => within(panel).getByText(label).nextElementSibling?.textContent;
    expect(row("Company login")).toBe("not set up");
    expect(row("Metrics")).toBe("on, with a bearer token");
    expect(row("Company proxy")).toBe("on, for public hosts");
    expect(row("Secrets folder")).toBe("/run/secrets/mcpgw");
    expect(row("Notification retries")).toBe("6 attempts, first after 30 s");
    expect(row("Same alert at most")).toBe("once per 30 min");
    expect(row("Runs without database for")).toBe("5 min");
    expect(row("Logs name people")).toBe("by user ID");
    expect(within(panel).getByText("https://grafana.example.com/explore?trace={trace_id}")).toBeTruthy();
    expect(panel.textContent).not.toMatch(/release 2/);
  });

  it("shows company login for the console as it is: issuer, client, groups, and whether it answers", async () => {
    fakeBackend({
      "GET /api/settings": {
        ...SETTINGS,
        runtime: {
          ...SETTINGS.runtime,
          company_login: {
            issuer: "https://sso.example.com/realms/acme",
            preset: "keycloak",
            apps: true,
            console: true,
            name: "Acme",
            client_id: "console",
            admin_groups: ["/console-admins"],
            viewer_groups: [],
            answers: false,
          },
        },
      },
      "GET /api/notifications": () => ({ events: EVENTS, channels: [] }),
    });
    renderPage(<SettingsPage />, { path: "/settings", url: "/settings" });
    const panel = (await screen.findByText("Console sign-in")).closest("dl") as HTMLElement;
    const row = (label: string) => within(panel).getByText(label).nextElementSibling?.textContent;
    expect(within(panel).getByText("https://sso.example.com/realms/acme")).toBeTruthy();
    expect(row("Apps")).toBe("may call /mcp with its tokens");
    expect(row("Console sign-in")).toBe("on, as consolenot answering");
    expect(row("Admin groups")).toBe("/console-admins");
    expect(row("Viewer groups")).toBe("none");
    expect(panel.textContent).not.toMatch(/not set up/);
  });

  it("names the notification channel that added a host", async () => {
    fakeBackend({
      "GET /api/settings": {
        ...SETTINGS,
        hosts: [
          { host: "hooks.slack.com", kind: "public", allow_http: false, sources: ["channel:approvers"], channels: ["approvers"] },
          { host: "tickets", kind: "internal", allow_http: true, sources: ["ui"], channels: ["ops"] },
        ],
      },
      "GET /api/notifications": () => ({ events: EVENTS, channels: [] }),
    });
    renderPage(<SettingsPage />, { path: "/settings", url: "/settings" });
    const table = await screen.findByRole("table", { name: "Allowed hosts" });
    const [slack, tickets] = within(table).getAllByRole("row").slice(1);
    expect(within(slack).getByText("Notification channel approvers")).toBeTruthy();
    expect(within(slack).queryByText(/Used by/)).toBeNull();
    expect(within(tickets).getByText("UI")).toBeTruthy();
    expect(within(tickets).getByText("Used by notification channel ops")).toBeTruthy();
  });
});
