/** Apps: what can each app use, and has it connected? */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiError, enc, get, patch } from "../api/client";
import type { AppSummary } from "../api/types";
import { DeleteAppDialog } from "../components/DeleteApp";
import { Table, Td, Th, useRowExit } from "../components/Table";
import { UnknownClients } from "../components/UnknownClients";
import { Empty, ErrorBox, PageHeader } from "../components/ui/feedback";
import { Menu, useToast, type MenuItem } from "../components/ui/overlay";
import { Badge, ButtonLink, cx, Dot, LoadingRows, Panel } from "../components/ui/primitives";
import { approxTokens, LEVEL } from "../lib/budget";
import { ago } from "../lib/format";
import { LIVE } from "../lib/live";
import { useCanEdit, VIEWER_HINT } from "../lib/role";
import { canDelete, SourceBadge, switchState } from "../components/SourceBadge";

const KEY = ["apps"] as const;

export function AppsPage() {
  const apps = useQuery({ queryKey: KEY, queryFn: () => get<AppSummary[]>("/api/apps"), refetchInterval: LIVE });
  const [deleting, setDeleting] = useState<AppSummary | null>(null);
  const rows = useRowExit<AppSummary>(KEY, (a) => a.name);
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
                <Th cardLabel="" className="w-px">
                  <span className="visually-hidden">Actions</span>
                </Th>
              </tr>
            </thead>
            <tbody className="stagger">
              {apps.data?.map((a, i) => (
                <tr key={a.name} style={{ ["--i" as string]: i }} className={cx("hover:bg-[var(--row-hover)]", rows.leaving(a.name) && "row-out")}>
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
                  <Td data-row-menu className="py-2 text-right">
                    <AppActions a={a} onDelete={() => setDeleting(a)} />
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>
      <UnknownClients apps={(apps.data ?? []).map((a) => a.name)} />
      <DeleteAppDialog app={deleting} open={!!deleting} onClose={() => setDeleting(null)} onDeleted={rows.exit} />
    </>
  );
}

/** The "⋯" menu of one app: open it, try it, switch it on or off, delete it. */
function AppActions({ a, onDelete }: { a: AppSummary; onDelete: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const canEdit = useCanEdit();
  const setState = useMutation({
    mutationFn: (state: "on" | "off") => patch(`/api/apps/${enc(a.name)}`, { state }),
    onSuccess: (_, state) => {
      toast(state === "on" ? `${a.name} is switched on.` : `${a.name} is switched off. Its calls are refused.`);
      return Promise.all([queryClient.invalidateQueries({ queryKey: KEY }), queryClient.invalidateQueries({ queryKey: ["app", a.name] })]);
    },
    onError: (e) => toast(`Switching ${a.name} didn't work: ${e instanceof ApiError ? e.detail : String(e)}`, "bad"),
  });
  const locked = canEdit ? undefined : VIEWER_HINT;
  const deletable = canDelete(a.source, a.state);
  const toggle = switchState(a.source, a.state);
  const on = a.state === "on";
  const items: MenuItem[] = [
    { label: "Open", icon: "open", to: `/apps/${enc(a.name)}` },
    { label: "Try it", icon: "try", to: `/try?app=${enc(a.name)}` },
    {
      label: on ? "Switch off" : "Switch on",
      icon: "power",
      onSelect: () => setState.mutate(on ? "off" : "on"),
      disabled: !canEdit || !toggle.canSwitch || setState.isPending,
      hint: locked ?? toggle.why,
    },
    { label: "Delete…", icon: "trash", danger: true, separated: true, onSelect: onDelete, disabled: !canEdit || !deletable.ok, hint: locked ?? deletable.why },
  ];
  return <Menu label={`Actions for ${a.name}`} items={items} busy={setState.isPending} />;
}
