/** First-time setup (one-time link with the token in the URL fragment) and login. */
import { useState, type FormEvent, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { AuthState } from "../api/types";
import { ErrorBox } from "../components/ui/feedback";
import { Button, Field, Input } from "../components/ui/primitives";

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
          <svg viewBox="0 0 32 32" className="size-8" aria-hidden="true">
            <rect width="32" height="32" rx="8" fill="var(--accent)" />
            <path d="M8 9h5v14H8zM16 9h8v6h-8zM16 17h8v6h-8z" fill="var(--on-accent)" />
          </svg>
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

export function LoginPage() {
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
      queryClient.setQueryData(["auth"], state);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell title="Log in" intro={<>Log in as <code className="text-ink">admin</code>.</>}>
      <form onSubmit={submit} className="grid gap-4">
        <input type="hidden" name="username" value="admin" autoComplete="username" />
        <Field label="Password">
          {(p) => <Input {...p} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus required />}
        </Field>
        <ErrorBox error={error} what="Logging in" who="Forgot the password? Run mcpgw admin-link where the gateway runs to set a new one." />
        <Button type="submit" busy={busy} disabled={!password}>
          Log in
        </Button>
      </form>
    </AuthShell>
  );
}
