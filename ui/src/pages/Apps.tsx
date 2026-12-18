/** Apps: what can each app use, and has it connected? */
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get } from "../api/client";
import type { AppSummary } from "../api/types";
import { Table, Td, Th } from "../components/Table";
import { UnknownClients } from "../components/UnknownClients";
import { Empty, ErrorBox, PageHeader } from "../components/ui/feedback";
import { Badge, ButtonLink, Dot, LoadingRows, Panel } from "../components/ui/primitives";
import { approxTokens, LEVEL } from "../lib/budget";
import { ago } from "../lib/format";
import { LIVE } from "../lib/live";
import { SourceBadge } from "../components/SourceBadge";

export function AppsPage() {
  const apps = useQuery({ queryKey: ["apps"], queryFn: () => get<AppSummary[]>("/api/apps"), refetchInterval: LIVE });
  return (
    <>
      <PageHeader title="Apps" question="What can each app use? Rules, keys, limits, and how to connect it." actions={<ButtonLink to="/apps/new" edits>Create an app</ButtonLink>} />
      <ErrorBox error={apps.error} what="Loading the apps" onRetry={() => apps.refetch()} className="mb-4" />
      <Panel className="overflow-hidden">
        {apps.isPending ? (
          <LoadingRows />
        ) : apps.data?.length === 0 ? (
          <Empty
            title="No apps yet"
            text="An app is anything that calls the gateway: Claude Code, Cursor, a script. Create one, choose its tools, and you get its key."
            action={{ label: "Create an app", to: "/apps/new" , edits: true }}
          />
        ) : (
          <Table label="Apps">
            <thead>
              <tr>
                <Th>Name</Th>
                <Th>State</Th>
                <Th>May use</Th>
                <Th>Context</Th>
                <Th>Limit</Th>
                <Th>Last call</Th>
              </tr>
            </thead>
            <tbody className="stagger">
              {apps.data?.map((a, i) => (
                <tr key={a.name} style={{ ["--i" as string]: i }} className="hover:bg-[var(--row-hover)]">
                  <Td primary>
                    <Link to={`/apps/${a.name}`} className="font-mono font-medium text-ink hover:text-accent-ink hover:underline">
                      {a.name}
                    </Link>
                    <SourceBadge source={a.source} />
                    {a.owner && <div className="text-[12.5px] text-muted">{a.owner}</div>}
                  </Td>
                  <Td>{a.state === "on" ? <Badge tone="ok">on</Badge> : <Badge tone={a.state === "pruned" ? "warn" : "neutral"}>{a.state}</Badge>}</Td>
                  <Td>
                    {a.rules.length === 0 ? (
                      <span className="text-faint">nothing yet</span>
                    ) : (
                      <ul className="grid gap-0.5 text-[13px]">
                        {a.rules.map((r, j) => (
                          <li key={j}>
                            <code className="font-mono text-ink">{r.server}</code>
                            <span className="text-muted">: {r.tools === "all-approved" ? "all approved tools" : `${r.tools.length} tool${r.tools.length === 1 ? "" : "s"}`}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </Td>
                  <Td>
                    <Badge
                      tone={a.budget.level === "ok" ? "neutral" : LEVEL[a.budget.level].tone}
                      title={`${LEVEL[a.budget.level].label}: ${a.budget.tools} tools, about ${a.budget.tokens.toLocaleString()} tokens of tool definitions (an estimate) in the model's context.`}
                    >
                      {a.budget.level !== "ok" && <Dot tone={LEVEL[a.budget.level].tone} />}
                      <span className="tabular-nums">
                        {a.budget.tools} {a.budget.tools === 1 ? "tool" : "tools"} · {approxTokens(a.budget.tokens)} tokens
                      </span>
                      {a.budget.level !== "ok" && <span className="visually-hidden">, {LEVEL[a.budget.level].label.toLowerCase()}</span>}
                    </Badge>
                  </Td>
                  <Td className="tabular-nums text-muted">{a.calls_per_minute} / min</Td>
                  <Td>
                    {a.last_used_at ? (
                      <span className="flex items-center gap-2 text-ink">
                        <Dot tone="ok" /> {ago(a.last_used_at)}
                      </span>
                    ) : (
                      <span className="text-faint">never connected</span>
                    )}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
      <UnknownClients apps={(apps.data ?? []).map((a) => a.name)} />
    </>
  );
}
