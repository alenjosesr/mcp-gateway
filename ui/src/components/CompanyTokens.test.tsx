// @vitest-environment jsdom
/** Company tokens in the UI: client IDs on an app, unknown apps, and groups on rules. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AppClient, Rule, UnknownClient } from "../api/types";
import { fakeBackend, renderPage } from "../test/render";
import { AppClients } from "./AppClients";
import { emptyGroups, parseGroups, RuleGroups } from "./RuleGroups";
import { UnknownClients } from "./UnknownClients";

afterEach(() => vi.unstubAllGlobals());

const ISSUER = "https://sso.example.com/realms/acme";
const CLIENT: AppClient = { id: "c1", issuer: ISSUER, client_id: "support-assistant", last_seen_at: null };

describe("client IDs on the app page", () => {
  it("adds and removes client IDs", async () => {
    const backend = fakeBackend({
      "POST /api/apps/bot/clients": () => ({ id: "c2", issuer: ISSUER, client_id: "new-client" }),
      "DELETE /api/apps/bot/clients/c1": { ok: true },
    });
    const changed = vi.fn();
    renderPage(<AppClients app="bot" clients={[CLIENT]} issuer={ISSUER} onChange={changed} />, { path: "/", url: "/" });
    expect(screen.getByText("support-assistant")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Add a client ID"), { target: { value: "  new-client " } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Remove support-assistant" }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
    expect(backend.calls.map((c) => [c.method, c.path, c.body])).toEqual([
      ["POST", "/api/apps/bot/clients", { client_id: "new-client" }],
      ["DELETE", "/api/apps/bot/clients/c1", undefined],
    ]);
  });

  it("says how to switch company tokens on", () => {
    fakeBackend({});
    renderPage(<AppClients app="bot" clients={[]} issuer={null} onChange={() => {}} />, { path: "/", url: "/" });
    expect(screen.getByText(/MCPGW_OIDC_ISSUER/)).toBeTruthy();
    expect(screen.queryByLabelText("Add a client ID")).toBeNull();
  });
});

describe("unknown apps", () => {
  const unknown: UnknownClient = { ...CLIENT, id: "u1", client_id: "stranger", first_seen_at: "2026-12-19T09:00:00Z", last_seen_at: "2026-12-19T10:00:00Z" };

  it("adds an unknown client to the chosen app in one click", async () => {
    const backend = fakeBackend({
      "GET /api/unknown-clients": [unknown],
      "POST /api/apps/bot/clients": () => ({ id: "u1", issuer: ISSUER, client_id: "stranger" }),
    });
    renderPage(<UnknownClients apps={["assistant", "bot"]} />, { path: "/", url: "/" });
    const row = (await screen.findByText("stranger")).closest("tr")!;
    fireEvent.change(within(row).getByLabelText("App for stranger"), { target: { value: "bot" } });
    fireEvent.click(within(row).getByRole("button", { name: "Add to bot" }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === "POST")).toBe(true));
    expect(backend.calls.find((c) => c.method === "POST")).toEqual({ method: "POST", path: "/api/apps/bot/clients", body: { client_id: "stranger" } });
  });

  it("shows nothing when there are none", async () => {
    const backend = fakeBackend({ "GET /api/unknown-clients": [] });
    const { container } = renderPage(<UnknownClients apps={["bot"]} />, { path: "/", url: "/" });
    await waitFor(() => expect(backend.calls.length).toBe(1));
    await act(() => new Promise((done) => setTimeout(done, 30))); // let the answer render
    expect(container.textContent).not.toContain("Unknown apps");
  });
});

describe("groups on a rule", () => {
  function Harness({ start, seen }: { start: Rule; seen: (r: Rule) => void }) {
    const [rule, setRule] = useState(start);
    return (
      <RuleGroups
        rule={rule}
        onChange={(r) => {
          setRule(r);
          seen(r);
        }}
      />
    );
  }

  it("limits a rule to groups, keeps commas while typing, and can go back to everyone", () => {
    fakeBackend({});
    const seen = vi.fn();
    renderPage(<Harness start={{ server: "tickets", tools: ["delete_ticket"] }} seen={seen} />, { path: "/", url: "/" });
    fireEvent.click(screen.getByLabelText(/Only for people in these groups/));
    expect(seen).toHaveBeenLastCalledWith({ server: "tickets", tools: ["delete_ticket"], groups: [] });
    const field = screen.getByLabelText("Group IDs for tickets") as HTMLInputElement;
    fireEvent.change(field, { target: { value: "/support-leads," } });
    expect(field.value).toBe("/support-leads,");
    fireEvent.change(field, { target: { value: "/support-leads, 4f0c2a1e" } });
    expect(seen).toHaveBeenLastCalledWith({ server: "tickets", tools: ["delete_ticket"], groups: ["/support-leads", "4f0c2a1e"] });
    fireEvent.click(screen.getByLabelText(/Only for people in these groups/));
    expect(seen).toHaveBeenLastCalledWith({ server: "tickets", tools: ["delete_ticket"], groups: null });
  });

  it("flags a rule limited to groups that names none", () => {
    expect(emptyGroups([{ server: "a", tools: [], groups: [] }, { server: "b", tools: [], groups: ["x"] }, { server: "c", tools: [] }])).toEqual(["a"]);
    expect(parseGroups(" a, ,b,a ")).toEqual(["a", "b"]);
  });
});
