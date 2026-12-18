/**
 * Shows a new key once, with ready-to-copy settings for common clients, and
 * waits for the first call: the page polls the app every 2 s and shows
 * "Connected" once a key was used (ADR section 5, step 6).
 */
import { useQuery } from "@tanstack/react-query";
import { enc, get } from "../api/client";
import type { AppDetail, NewKey } from "../api/types";
import { ClaudeCodeConnect } from "./ClaudeCodeConnect";
import { CodeBlock, CopyButton, Notice } from "./ui/feedback";
import { Tabs } from "./ui/overlay";
import { Dot, Panel } from "./ui/primitives";
import { dateTime } from "../lib/format";

export function KeyReveal({ app, created }: { app: string; created: NewKey }) {
  const detail = useQuery({
    queryKey: ["app", app],
    queryFn: () => get<AppDetail>(`/api/apps/${enc(app)}`),
    refetchInterval: (q) => (q.state.data?.connected ? false : 2000),
  });
  const connected = detail.data?.connected ?? false;
  const c = created.connect;
  return (
    <div className="grid gap-5">
      <Panel strong className="p-6">
        <h2 className="text-[20px]">The key for {app}</h2>
        <p className="mt-1 text-muted">
          Copy it now. It is shown only this once; the gateway keeps only a hash. It expires on {dateTime(created.expires_at)}.
        </p>
        <div className="mt-4 flex items-center gap-2">
          <code className="min-w-0 flex-1 [overflow-wrap:anywhere] rounded-lg border border-accent bg-accent-soft px-3 py-2.5 font-mono text-[13.5px] text-ink" aria-label="The new key">
            {created.key}
          </code>
          <CopyButton text={created.key} label="Copy key" />
        </div>
      </Panel>

      <Panel className="p-6">
        <h2 className="text-[20px]">Connect an app</h2>
        <p className="mt-1 mb-4 text-muted">Paste one of these. The key is already in them, except in the project <code>.mcp.json</code>, which reads it from the <code>MCPGW_KEY</code> environment variable.</p>
        <Tabs
          label="Client"
          tabs={[
            { id: "claude", label: "Claude Code", content: <ClaudeCodeConnect connect={c} appKey={created.key} /> },
            { id: "cursor", label: "Cursor", content: <><p className="mb-2 text-[13px] text-muted">In <code>~/.cursor/mcp.json</code>:</p><CodeBlock code={c.cursor} label="Cursor settings" /></> },
            { id: "vscode", label: "VS Code", content: <><p className="mb-2 text-[13px] text-muted">In <code>.vscode/mcp.json</code>:</p><CodeBlock code={c.vscode} label="VS Code settings" /></> },
            { id: "python", label: "Python", content: <><p className="mb-2 text-[13px] text-muted">With <code>pip install fastmcp</code>:</p><CodeBlock code={c.python} label="Python code" /></> },
          ]}
        />
      </Panel>

      <div aria-live="polite">
        {connected ? (
          <Panel strong className="flex items-center gap-4 p-5">
            <span className="burst grid size-10 place-items-center rounded-full bg-accent text-on-accent">
              <svg viewBox="0 0 20 20" className="tick size-5" aria-hidden="true">
                <path d="M5 10.5 8.5 14 15 6.5" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </span>
            <div>
              <p className="font-display text-[22px] font-extrabold tracking-[-0.02em] text-ink">Connected</p>
              <p className="text-muted">{app} made its first request. You'll find it in Activity.</p>
            </div>
          </Panel>
        ) : (
          <Panel className="flex items-center gap-3 p-5">
            <Dot tone="info" pulse fast />
            <p className="text-ink">Waiting for the first request from {app}…</p>
          </Panel>
        )}
      </div>
      {detail.data && detail.data.rules.length === 0 && <Notice tone="warn">This app may use nothing yet, so it will see an empty tool list. Add rules on the app page.</Notice>}
    </div>
  );
}
