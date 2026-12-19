/** Servers: what do we have, does it work, who owns it? */
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get } from "../api/client";
import type { ServerSummary } from "../api/types";
import { Empty, ErrorBox, PageHeader, ServerStatus } from "../components/ui/feedback";
import { Badge, ButtonLink, LoadingRows, Panel } from "../components/ui/primitives";
import { Table, Td, Th } from "../components/Table";
import { ago } from "../lib/format";
import { LIVE } from "../lib/live";
import { TYPE_LABELS } from "../lib/schemaForm";
import { PrunedBadge, SourceBadge } from "../components/SourceBadge";

export function ServersPage() {
  const servers = useQuery({ queryKey: ["servers"], queryFn: () => get<ServerSummary[]>("/api/servers"), refetchInterval: LIVE });
  return (
    <>
      <PageHeader
        title="Servers"
        question="What do we have, does it work, who owns it?"
        actions={<ButtonLink to="/servers/new" edits>Add a server</ButtonLink>}
      />
      <ErrorBox error={servers.error} what="Loading the servers" onRetry={() => servers.refetch()} className="mb-4" />
      <Panel className="overflow-hidden">
        {servers.isPending ? (
          <LoadingRows />
        ) : servers.data?.length === 0 ? (
          <Empty
            title="No servers yet"
            text="Add the address of an MCP server and how the gateway signs in to it. You can test it before anyone uses it."
            action={{ label: "Add a server", to: "/servers/new" , edits: true }}
          />
        ) : (
          <Table label="Servers">
            <thead>
              <tr>
                <Th>Name</Th>
                <Th>Status</Th>
                <Th>Address</Th>
                <Th>Sign-in</Th>
                <Th>Tools</Th>
                <Th>Owner</Th>
                <Th>Checked</Th>
              </tr>
            </thead>
            <tbody className="stagger">
              {servers.data?.map((s, i) => (
                <tr key={s.name} style={{ ["--i" as string]: i }} className="hover:bg-[var(--row-hover)]">
                  <Td primary>
                    <Link to={`/servers/${s.name}`} className="font-mono font-medium text-ink hover:text-accent-ink hover:underline">
                      {s.name}
                    </Link>
                    <SourceBadge source={s.source} />
                    {s.title && s.title !== s.name && <div className="text-[12.5px] text-muted">{s.title}</div>}
                  </Td>
                  <Td>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <ServerStatus status={s.status} state={s.state} />
                      {s.state === "pruned" && <PrunedBadge source={s.source} />}
                      {s.on_change === "accept" && (
                        <Badge tone="warn" title="New and changed tools are approved automatically">
                          auto-approve
                        </Badge>
                      )}
                    </div>
                    {s.state === "draft" && (
                      <Link to={`/servers/new?continue=${encodeURIComponent(s.name)}`} className="mt-1 block text-[12.5px] text-accent-ink underline underline-offset-2">
                        Continue setup
                      </Link>
                    )}
                  </Td>
                  <Td>
                    <span title={s.url ?? undefined} className="block max-w-[260px] truncate whitespace-nowrap font-mono text-[12.5px] text-muted">
                      {s.url ?? "–"}
                    </span>
                  </Td>
                  <Td>{s.sign_in ? <span title={s.sign_in.name}>{TYPE_LABELS[s.sign_in.type]?.label ?? s.sign_in.type}</span> : <span className="text-muted">none</span>}</Td>
                  <Td>
                    <span className="tabular-nums text-ink">{s.tools_approved}</span>
                    <span className="text-muted"> approved</span>
                    {s.tools_pending > 0 && (
                      <Link to="/approvals" className="ml-2">
                        <Badge tone="info">{s.tools_pending} to review</Badge>
                      </Link>
                    )}
                  </Td>
                  <Td>{s.owner || <span className="text-faint">–</span>}</Td>
                  <Td>
                    <span className="text-muted" title={s.last_check_at ?? undefined}>
                      {ago(s.last_check_at)}
                    </span>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
    </>
  );
}
