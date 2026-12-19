/**
 * First-time setup (one-time link with the token in the URL fragment) and login.
 *
 * With company login on (MCPGW_UI_OIDC_CLIENT_ID), the login page leads with
 * "Sign in with <company>", a plain link to /api/auth/oidc/start. The local
 * admin's password stays behind a small "Local admin" link: the way in when
 * the company login is down. A refused company login comes back as
 * /login?error=<code> (src/mcpgw/console_login.py), explained here.
 */
import { useState, type FormEvent, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { AuthState } from "../api/types";
import { ErrorBox, Notice } from "../components/ui/feedback";
import { Chevron } from "../components/ui/overlay";
import { Button, buttonClass, Field, Input } from "../components/ui/primitives";

function AuthShell({ title, intro, children }: { title: string; intro: ReactNode; children: ReactNode }) {
  return (
    <div className="relative grid min-h-screen place-items-center px-4">
      <div className="glow" aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
      <main className="glass glass-strong page-enter relative z-10 w-full max-w-[420px] p-8">
        <div className="mb-6 flex items-center gap-2.5">
          {/* The repository logo, as in the sidebar and the favicon. */}
          <img src="/favicon.svg" className="size-9 flex-none" alt="" />
          <span className="font-display text-[17px] font-extrabold tracking-[-0.03em] text-ink">mcp-gateway</span>
        </div>
        <h1 className="text-[28px]">{title}</h1>
        <div className="mt-2 mb-6 text-muted">{intro}</div>
        {children}
      </main>
    </div>
  );
}

function readToken(): string {
  const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  return hash.get("token") ?? "";
}

export function SetupPage({ setupNeeded }: { setupNeeded: boolean }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [token] = useState(readToken);
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const tooShort = password.length > 0 && password.length < 12;
  const mismatch = again.length > 0 && again !== password;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (password.length < 12 || password !== again) return;
    setBusy(true);
    setError(null);
    try {
      const state = await api<AuthState>("/api/auth/setup", { method: "POST", body: { token, password }, quiet401: true });
      history.replaceState(null, "", "/"); // drop the used token from the address bar
      queryClient.setQueryData(["auth"], state);
      navigate("/");
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (!token) {
    return (
      <AuthShell
        title="Set the admin password"
        intro={setupNeeded ? "This gateway has no admin password yet." : "The admin password is already set."}
      >
        <p className="text-ink">
          Open the one-time setup link the gateway printed when it started. It works once, for 15 minutes.
        </p>
        <p className="mt-3 text-muted">To print a new link, run this where the gateway runs:</p>
        <pre className="mt-2 overflow-x-auto rounded-lg border border-rule bg-[var(--glass-strong)] p-3 font-mono text-[12.5px] text-ink">
          podman compose exec gateway mcpgw admin-link
        </pre>
        {!setupNeeded && (
          <Button variant="quiet" className="mt-5" onClick={() => (window.location.href = "/")}>
            Go to the login page
          </Button>
        )}
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Set the admin password" intro={<>You'll log in as <code className="text-ink">admin</code> with this password.</>}>
      <form onSubmit={submit} className="grid gap-4" noValidate>
        <Field label="New password" help="At least 12 characters." error={tooShort ? "Use at least 12 characters." : undefined}>
          {(p) => <Input {...p} type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus required minLength={12} />}
        </Field>
        <Field label="Type it again" error={mismatch ? "The two passwords are different." : undefined}>
          {(p) => <Input {...p} type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} required />}
        </Field>
        <ErrorBox
          error={error}
          what="Setting the password"
          who="If the link expired or was used, print a new one with: mcpgw admin-link"
        />
        <Button type="submit" busy={busy} disabled={password.length < 12 || password !== again}>
          Set password and log in
        </Button>
      </form>
    </AuthShell>
  );
}

/** What a refused company login means, by the code in /login?error=. */
function companyError(code: string, company: string): { title: string; text: ReactNode } | null {
  switch (code) {
    case "no-access":
      return {
        title: "You don't have access to this console yet",
        text: (
          <>
            You signed in with {company}, but you aren't in a group that may use this console. Ask an admin of this
            gateway to add you to its admin or viewer group, then sign in again.
          </>
        ),
      };
    case "unavailable":
      return { title: `${cap(company)} isn't answering`, text: "Try again in a moment. If it stays down, an admin can use the local admin below." };
    case "expired":
      return { title: "The sign-in took too long", text: "It started more than 10 minutes ago, or in another browser. Please sign in again." };
    case "refused":
      return { title: "The sign-in was cancelled", text: `${cap(company)} didn't sign you in. You can try again.` };
    case "state":
    case "token":
    case "exchange":
      return {
        title: "The sign-in couldn't be checked",
        text: "So it was stopped, and nobody was signed in. Please try again. If it keeps happening, the gateway's log says why.",
      };
    default:
      return null;
  }
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

export function LoginPage({ companyLogin = null, setupNeeded = false }: { companyLogin?: string | null; setupNeeded?: boolean }) {
  const [localAdmin, setLocalAdmin] = useState(!companyLogin);
  const errorCode = new URLSearchParams(window.location.search).get("error") ?? "";
  const refused = companyLogin ? companyError(errorCode, companyLogin) : null;

  if (!companyLogin) {
    return (
      <AuthShell title="Log in" intro={<>Log in as <code className="text-ink">admin</code>.</>}>
        <PasswordForm />
      </AuthShell>
    );
  }
  return (
    <AuthShell title="Sign in" intro="Sign in to the gateway's console.">
      <div className="grid gap-4">
        {refused && (
          <Notice tone={errorCode === "no-access" ? "info" : "warn"} title={refused.title}>
            <p className="text-[13px]">{refused.text}</p>
          </Notice>
        )}
        <a href="/api/auth/oidc/start" className={buttonClass("primary", "md", "w-full")}>
          Sign in with {companyLogin}
        </a>
      </div>
      <div className="mt-6 border-t border-rule pt-4">
        {localAdmin ? (
          <div className="grid gap-3">
            <p className="text-[12.5px] text-muted">
              Local admin: the way in when {companyLogin} is down.
              {setupNeeded && " Its password isn't set yet: run mcpgw admin-link where the gateway runs."}
            </p>
            {!setupNeeded && <PasswordForm autoFocus />}
          </div>
        ) : (
          <p className="flex flex-wrap items-center gap-x-2 text-[12.5px] text-faint">
            <button
              type="button"
              onClick={() => setLocalAdmin(true)}
              className="group inline-flex items-center gap-1 rounded-md py-1 text-[13px] font-medium text-muted hover:text-ink"
            >
              <Chevron className="size-3.5 transition-transform group-hover:translate-x-0.5" />
              Local admin
            </button>
            <span>if {companyLogin} is down</span>
          </p>
        )}
      </div>
    </AuthShell>
  );
}

/** The local admin's password. */
function PasswordForm({ autoFocus = true }: { autoFocus?: boolean }) {
  const queryClient = useQueryClient();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const state = await api<AuthState>("/api/auth/login", {
        method: "POST",
        body: { username: "admin", password },
        quiet401: true,
      });
      history.replaceState(null, "", "/"); // drop any ?error= from a company login
      queryClient.setQueryData(["auth"], state);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="grid gap-4">
      <input type="hidden" name="username" value="admin" autoComplete="username" />
      <Field label="Password">
        {(p) => <Input {...p} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus={autoFocus} required />}
      </Field>
      <ErrorBox error={error} what="Logging in" who="Forgot the password? Run mcpgw admin-link where the gateway runs to set a new one." />
      <Button type="submit" busy={busy} disabled={!password}>
        Log in
      </Button>
    </form>
  );
}
