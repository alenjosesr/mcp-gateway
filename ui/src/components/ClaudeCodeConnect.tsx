/**
 * The Claude Code tab of the connect settings: the `claude mcp add` command
 * for one person, and a project `.mcp.json` that reads the key from the
 * MCPGW_KEY environment variable, so a key never lands in a committed file.
 */
import type { ConnectSnippets } from "../api/types";
import { CodeBlock } from "./ui/feedback";

export function ClaudeCodeConnect({ connect, appKey }: { connect: ConnectSnippets; appKey?: string }) {
  return (
    <div className="grid gap-4">
      <div>
        <p className="mb-2 text-[13px] text-muted">For yourself: run this once. Claude Code keeps the key in your own settings.</p>
        <CodeBlock code={connect.claude_code} label="Claude Code command" />
      </div>
      <div>
        <p className="mb-2 text-[13px] text-muted">
          For a project: save this as <code>.mcp.json</code> in the project folder. It holds no key, so it is safe to commit. Claude Code reads the key from the <code>MCPGW_KEY</code> environment variable; each person sets it in their own shell.
        </p>
        <CodeBlock code={connect.claude_code_project} label="Project .mcp.json" />
        <div className="mt-2">
          <CodeBlock code={`export MCPGW_KEY=${appKey ?? "<your key>"}`} label="Shell (not in the project)" />
        </div>
      </div>
    </div>
  );
}
