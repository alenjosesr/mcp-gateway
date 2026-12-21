// @vitest-environment jsdom
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AuthState } from "../api/types";
import { Layout } from "../components/Layout";
import { fakeBackend, renderPage } from "../test/render";
import { LoginPage } from "./Auth";

afterEach(() => {
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

it("shows the repository logo, like the sidebar", () => {
  const { container } = renderPage(<LoginPage />, { path: "/", url: "/" });
  expect(container.querySelector("main img")?.getAttribute("src")).toBe("/favicon.svg");
  expect(container.querySelector("main svg rect")).toBeNull(); // the old lime square
});

describe("with company login", () => {
  it("leads with the company login and keeps the local admin as the way in when it is down", () => {
    renderPage(<LoginPage companyLogin="Acme" />, { path: "/", url: "/" });
    const signIn = screen.getByRole("link", { name: "Sign in with Acme" });
    expect(signIn.getAttribute("href")).toBe("/api/auth/oidc/start"); // a plain link: no script needed
    expect(screen.queryByLabelText("Password")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Local admin" }));
    expect(screen.getByText(/the way in when Acme is down/)).toBeTruthy();
    expect(screen.getByLabelText("Password")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Log in" })).toBeTruthy();
  });

  it("logs in the local admin", async () => {
    const backend = fakeBackend({
      "POST /api/auth/login": { setup_needed: false, user: "admin", role: "admin", method: "password", company_login: "Acme" },
    });
    renderPage(<LoginPage companyLogin="Acme" />, { path: "/", url: "/" });
    fireEvent.click(screen.getByRole("button", { name: "Local admin" }));
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse battery" } });
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));
    await vi.waitFor(() => expect(backend.calls).toHaveLength(1));
    expect(backend.calls[0]).toMatchObject({ method: "POST", path: "/api/auth/login", body: { username: "admin" } });
  });

  it("explains a refused sign-in: no access is friendly, and nobody is signed in", () => {
    history.replaceState(null, "", "/login?error=no-access");
    renderPage(<LoginPage companyLogin="Acme" />, { path: "*", url: "/login?error=no-access" });
    expect(screen.getByText("You don't have access to this console yet")).toBeTruthy();
    expect(screen.getByText(/aren't in a group that may use this console/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Sign in with Acme" })).toBeTruthy(); // try another account
  });

  it.each([
    ["unavailable", "Acme isn't answering"],
    ["expired", "The sign-in took too long"],
    ["state", "The sign-in couldn't be checked"],
    ["token", "The sign-in couldn't be checked"],
  ])("explains %s", (code, title) => {
    history.replaceState(null, "", `/login?error=${code}`);
    renderPage(<LoginPage companyLogin="Acme" />, { path: "*", url: `/login?error=${code}` });
    expect(screen.getByText(title)).toBeTruthy();
  });

  it("says when the local admin's password isn't set yet", () => {
    renderPage(<LoginPage companyLogin="Acme" setupNeeded />, { path: "/", url: "/" });
    fireEvent.click(screen.getByRole("button", { name: "Local admin" }));
    expect(screen.getByText(/run mcpgw admin-link/)).toBeTruthy();
    expect(screen.queryByLabelText("Password")).toBeNull();
  });
});

it("without company login, shows only the password", () => {
  renderPage(<LoginPage />, { path: "/", url: "/" });
  expect(screen.queryByRole("link", { name: /Sign in with/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "Local admin" })).toBeNull();
  expect(screen.getByLabelText("Password")).toBeTruthy();
});

describe("the sidebar", () => {
  const sidebar = async (auth: AuthState) => {
    fakeBackend({ "GET /api/approvals/count": { pending: 0 } });
    renderPage(
      <Layout auth={auth}>
        <h1>Page</h1>
      </Layout>,
      { path: "/", url: "/" },
    );
    return within(await screen.findByRole("complementary", { name: "Main" }));
  };

  it("shows the waiting approvals from the count alone, not the whole list", async () => {
    const backend = fakeBackend({ "GET /api/approvals/count": { pending: 3 } });
    renderPage(
      <Layout auth={{ setup_needed: false, user: "admin", display_name: "admin", role: "admin", method: "password" }}>
        <h1>Page</h1>
      </Layout>,
      { path: "/", url: "/" },
    );
    const aside = within(await screen.findByRole("complementary", { name: "Main" }));
    expect(await aside.findByLabelText("3 waiting")).toBeTruthy();
    expect(backend.calls.map((c) => c.path)).not.toContain("/api/approvals");
  });

  it("names a company user and their role", async () => {
    const aside = await sidebar({ setup_needed: false, user: "dave", display_name: "Dave Test", role: "viewer", method: "oidc", company_login: "Acme" });
    expect(aside.getByText("Dave Test")).toBeTruthy();
    expect(aside.getByText("Viewer")).toBeTruthy();
    expect(aside.getByTitle("Signed in as dave (viewer, company login)")).toBeTruthy();
  });

  it("labels the local admin as such", async () => {
    const aside = await sidebar({ setup_needed: false, user: "admin", display_name: "admin", role: "admin", method: "password", company_login: "Acme" });
    expect(aside.getByText("Local admin")).toBeTruthy();
  });

  it("sends a company user to the login's logout after ending the session", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const backend = fakeBackend({
      "GET /api/approvals/count": { pending: 0 },
      "POST /api/auth/logout": { ok: true, logout_url: "https://sso.example.com/logout?client_id=console" },
    });
    renderPage(
      <Layout auth={{ setup_needed: false, user: "carol", display_name: "Carol", role: "admin", method: "oidc", company_login: "Acme" }}>
        <h1>Page</h1>
      </Layout>,
      { path: "/", url: "/" },
    );
    const aside = within(await screen.findByRole("complementary", { name: "Main" }));
    fireEvent.click(aside.getByRole("button", { name: "Log out" }));
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("https://sso.example.com/logout?client_id=console"));
    expect(backend.calls.some((c) => c.method === "POST" && c.path === "/api/auth/logout")).toBe(true);
  });
});
