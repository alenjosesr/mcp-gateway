/**
 * Ready-to-copy settings for common clients, for all servers (`/mcp`) or for
 * one server's own address (`/mcp/{server}`). One server's address shows only
 * that server's tools, named without the server prefix; the app's rules still
 * decide what it may use there.
 */
import { useState } from "react";
import type { ConnectSnippets } from "../api/types";
import { ClaudeCodeConnect } from "./ClaudeCodeConnect";
import { CodeBlock } from "./ui/feedback";
import { Tabs } from "./ui/overlay";
import { Field, Select } from "./ui/primitives";

const ALL = "";

export function ConnectTabs({
  connect,
  servers,
  appKey,
}: {
  connect: ConnectSnippets;
  servers: Record<string, ConnectSnippets>;
  /** Shown in the shell line next to the project .mcp.json, right after a key is made. */
  appKey?: string;
}) {
  const [server, setServer] = useState(ALL);
  const names = Object.keys(servers);
  const c = (server && servers[server]) || connect;
  return (
    <div className="grid gap-3">
      {names.length > 0 && (
        <Field
          label="Address"
          help={
            server
              ? `Only ${server}'s tools that this app may use, named without the "${server}_" prefix. Add one entry per server you want.`
              : "Every server this app may use, behind one entry. Tool names start with the server's name."
          }
        >
          {(p) => (
            <Select {...p} value={server} onChange={(e) => setServer(e.target.value)}>
              <option value={ALL}>All servers (/mcp)</option>
              {names.map((n) => (
                <option key={n} value={n}>
                  {n} only (/mcp/{n})
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
      <Tabs
        label="Client"
        tabs={[
          { id: "claude", label: "Claude Code", content: <ClaudeCodeConnect connect={c} appKey={appKey} /> },
          { id: "cursor", label: "Cursor", content: <><p className="mb-2 text-[13px] text-muted">In <code>~/.cursor/mcp.json</code>:</p><CodeBlock code={c.cursor} label="Cursor settings" /></> },
          { id: "vscode", label: "VS Code", content: <><p className="mb-2 text-[13px] text-muted">In <code>.vscode/mcp.json</code>:</p><CodeBlock code={c.vscode} label="VS Code settings" /></> },
          { id: "python", label: "Python", content: <><p className="mb-2 text-[13px] text-muted">With <code>pip install fastmcp</code>:</p><CodeBlock code={c.python} label="Python code" /></> },
        ]}
      />
    </div>
  );
}
