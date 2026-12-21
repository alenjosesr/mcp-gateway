/** Servers: what do we have, does it work, who owns it? */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiError, enc, get, patch, post } from "../api/client";
import type { ServerSummary, TestOut } from "../api/types";
import { DeleteServerDialog } from "../components/DeleteServer";
import { Empty, ErrorBox, PageHeader, ServerStatus } from "../components/ui/feedback";
import { Menu, useToast, type MenuItem } from "../components/ui/overlay";
import { Badge, ButtonLink, cx, LoadingRows, Panel } from "../components/ui/primitives";
import { Table, Td, Th, useRowExit } from "../components/Table";
import { ago } from "../lib/format";
import { LIVE } from "../lib/live";
import { EditOnly, useCanEdit, VIEWER_HINT } from "../lib/role";
import { TYPE_LABELS } from "../lib/schemaForm";
import { canDelete, PrunedBadge, SourceBadge, switchState } from "../components/SourceBadge";

const KEY = ["servers"] as const;

export function ServersPage() {
  const servers = useQuery({ queryKey: KEY, queryFn: () => get<ServerSummary[]>("/api/servers"), refetchInterval: LIVE });
  const [deleting, setDeleting] = useState<ServerSummary | null>(null);
  const rows = useRowExit<ServerSummary>(KEY, (s) => s.name);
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
                <Th cardLabel="" className="w-px">
                  <span className="visually-hidden">Actions</span>
                </Th>
              </tr>
            </thead>
            <tbody className="stagger">
              {servers.data?.map((s, i) => (
                <tr key={s.name} style={{ ["--i" as string]: i }} className={cx("hover:bg-[var(--row-hover)]", rows.leaving(s.name) && "row-out")}>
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
                      <EditOnly>
                        <Link to={`/servers/new?continue=${encodeURIComponent(s.name)}`} className="mt-1 block text-[12.5px] text-accent-ink underline underline-offset-2">
                          Continue setup
                        </Link>
                      </EditOnly>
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
                  <Td data-row-menu className="py-2 text-right">
                    <ServerActions s={s} onDelete={() => setDeleting(s)} />
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
      <DeleteServerDialog server={deleting} open={!!deleting} onClose={() => setDeleting(null)} onDeleted={rows.exit} />
    </>
  );
}

/**
 * The "⋯" menu of one server: open it, test it, switch it on or off, delete it
 * (or, for a draft, continue or discard it). What a viewer or a file entry
 * can't do stays in the menu, dimmed, with the reason.
 */
function ServerActions({ s, onDelete }: { s: ServerSummary; onDelete: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const canEdit = useCanEdit();
  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: KEY }),
      queryClient.invalidateQueries({ queryKey: ["server", s.name] }),
      queryClient.invalidateQueries({ queryKey: ["overview"] }),
    ]);
  const test = useMutation({
    mutationFn: () => post<TestOut>(`/api/servers/${enc(s.name)}/test`),
    onSuccess: (r) => {
      const failed = r.steps.find((step) => !step.ok);
      if (failed) toast(`Testing ${s.name} failed: ${failed.text}${failed.hint ? `\n${failed.hint}` : ""}`, "bad");
      else toast(`${s.name} works: ${r.steps.length} check${r.steps.length === 1 ? "" : "s"} passed.`);
    },
    onError: (e) => toast(`Testing ${s.name} didn't work: ${e instanceof ApiError ? e.detail : String(e)}`, "bad"),
    onSettled: refresh,
  });
  const setState = useMutation({
    mutationFn: (state: "on" | "off") => patch(`/api/servers/${enc(s.name)}`, { state }),
    onSuccess: (_, state) => {
      toast(state === "on" ? `${s.name} is switched on.` : `${s.name} is switched off. Apps can't call it.`);
      return refresh();
    },
    onError: (e) => toast(`Switching ${s.name} didn't work: ${e instanceof ApiError ? e.detail : String(e)}`, "bad"),
  });
  const locked = canEdit ? undefined : VIEWER_HINT;
  const draft = s.state === "draft";
  const deletable = canDelete(s.source, s.state);
  const toggle = switchState(s.source, s.state);
  const on = s.state === "on";
  const items: MenuItem[] = draft
    ? [
        { label: "Continue setup", icon: "continue", to: `/servers/new?continue=${enc(s.name)}`, disabled: !canEdit, hint: locked },
        { label: "Discard draft…", icon: "trash", danger: true, separated: true, onSelect: onDelete, disabled: !canEdit, hint: locked },
      ]
    : [
        { label: "Open", icon: "open", to: `/servers/${enc(s.name)}` },
        { label: "Test", icon: "test", onSelect: () => test.mutate(), disabled: !canEdit || test.isPending, hint: locked },
        {
          label: on ? "Switch off" : "Switch on",
          icon: "power",
          onSelect: () => setState.mutate(on ? "off" : "on"),
          disabled: !canEdit || !toggle.canSwitch || setState.isPending,
          hint: locked ?? toggle.why,
        },
        {
          label: "Delete…",
          icon: "trash",
          danger: true,
          separated: true,
          onSelect: onDelete,
          disabled: !canEdit || !deletable.ok,
          hint: locked ?? deletable.why,
        },
      ];
  return <Menu label={`Actions for ${s.name}`} items={items} busy={test.isPending || setState.isPending} />;
}
