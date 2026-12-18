/** Tools: "Who can call delete_ticket?" */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get } from "../api/client";
import type { ToolRow } from "../api/types";
import { Table, Td, Th } from "../components/Table";
import { ChangesData, Empty, ErrorBox, PageHeader, ToolState } from "../components/ui/feedback";
import { Badge, Input, LoadingRows, Panel } from "../components/ui/primitives";
import { LIVE } from "../lib/live";

export function ToolsPage() {
  const tools = useQuery({ queryKey: ["tools"], queryFn: () => get<ToolRow[]>("/api/tools"), refetchInterval: LIVE });
  const [q, setQ] = useState("");
  const needle = q.trim().toLowerCase();
  const rows = (tools.data ?? []).filter(
    (t) => !needle || [t.name, t.server, t.tool, t.description, ...t.apps].some((x) => x.toLowerCase().includes(needle)),
  );
  return (
    <>
      <PageHeader title="Tools" question={<>Who can call <code className="text-ink">delete_ticket</code>? Search by tool, server or app.</>} />
      <div className="mb-4 max-w-[420px]">
        <label htmlFor="tool-search" className="visually-hidden">
          Search tools
        </label>
        <Input id="tool-search" type="search" placeholder="Search tools, servers, apps" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <ErrorBox error={tools.error} what="Loading the tools" onRetry={() => tools.refetch()} className="mb-4" />
      <Panel className="overflow-hidden">
        {tools.isPending ? (
          <LoadingRows />
        ) : tools.data?.length === 0 ? (
          <Empty title="No tools yet" text="Tools appear when a server is switched on and its tools are approved." action={{ label: "Add a server", to: "/servers/new" , edits: true }} />
        ) : rows.length === 0 ? (
          <Empty title="Nothing matches" text={`No tool, server or app contains “${q}”.`} action={{ label: "Clear the search", onClick: () => setQ("") }} />
        ) : (
          <Table label="Tools">
            <thead>
              <tr>
                <Th>Tool as apps see it</Th>
                {/* The tool name starts with its server, so narrow screens drop this column. */}
                <Th className="hidden lg:table-cell">Server</Th>
                <Th>State</Th>
                <Th cardLabel="Apps">Apps that can call it</Th>
                <Th cardLabel="">Description</Th>
              </tr>
            </thead>
            <tbody className="stagger">
              {rows.map((t, i) => (
                <tr key={t.name} style={{ ["--i" as string]: i }} className="hover:bg-[var(--row-hover)]">
                  <Td primary className="whitespace-nowrap">
                    {/* Identifiers never break at a hyphen or underscore; a very long one is cut, whole in the tooltip. */}
                    <code title={t.name} className="block w-max max-w-[22rem] truncate font-mono text-[12.5px] font-medium text-ink">
                      {t.name}
                    </code>
                    {(t.may_change_data || t.destructive) && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {t.may_change_data && <ChangesData />}
                        {t.destructive && (
                          <Badge tone="bad" title="The server doesn't say otherwise, so treat it as able to delete or overwrite data">
                            may delete data
                          </Badge>
                        )}
                      </div>
                    )}
                  </Td>
                  <Td className="hidden lg:table-cell">
                    <Link to={`/servers/${t.server}`} title={t.server} className="block max-w-[12rem] truncate font-mono text-[12.5px] text-muted hover:text-ink hover:underline">
                      {t.server}
                    </Link>
                  </Td>
                  <Td>
                    <ToolState state={t.state} />
                  </Td>
                  <Td className="whitespace-nowrap">
                    {t.apps.length ? (
                      <span className="grid gap-y-0.5">
                        {t.apps.map((a) => (
                          <Link key={a} to={`/apps/${a}`} title={a} className="block w-max max-w-[14rem] truncate font-mono text-[12.5px] text-ink hover:text-accent-ink hover:underline">
                            {a}
                          </Link>
                        ))}
                      </span>
                    ) : (
                      <span className="text-faint">no app</span>
                    )}
                  </Td>
                  <Td className="max-w-[380px] text-[13px] text-muted lg:min-w-[12rem]">
                    <span className="line-clamp-2" title={t.description}>
                      {t.description}
                    </span>
                    {t.definition_pending && <span className="mt-1 block text-[12px] text-faint">From the definition waiting for review</span>}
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
