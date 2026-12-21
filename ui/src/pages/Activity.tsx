/** Activity: every call and every settings change, live, with filters. */
import { useEffect, useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { get } from "../api/client";
import type { AppSummary, CallPage, ChangeRow, ServerSummary } from "../api/types";
import { CopyButton, Empty, ErrorBox, PageHeader, RESULTS, ResultBadge, resultKind } from "../components/ui/feedback";
import { Accordion, Tabs } from "../components/ui/overlay";
import { Badge, Button, cx, Dot, Input, LoadingRows, Panel, Select } from "../components/ui/primitives";
import { dateTime, time } from "../lib/format";
import { LIVE } from "../lib/live";

export function ActivityPage() {
  const [live, setLive] = useState(true);
  return (
    <>
      <PageHeader
        title="Activity"
        question="Every call and every settings change. Arguments and results are never stored."
        actions={
          <Button variant="quiet" size="sm" onClick={() => setLive(!live)} aria-pressed={live}>
            <Dot tone={live ? "ok" : "neutral"} pulse={live} />
            {live ? "Live, every 5 s" : "Paused"}
          </Button>
        }
      />
      <Tabs
        label="Activity"
        tabs={[
          { id: "calls", label: "Calls", content: <Calls live={live} onOlder={() => setLive(false)} /> },
          { id: "changes", label: "Changes", content: <Changes live={live} /> },
        ]}
      />
    </>
  );
}

/** Calls per page; "Load more" asks the server for the next page after the last row. */
export const PAGE_SIZE = 50;
/** The tool filter waits this long after the last key press before it reloads. */
export const TYPING_DELAY = 300;

const ROW_TINT = {
  ok: "",
  refused: "bg-[color-mix(in_srgb,var(--warn)_6%,transparent)]",
  error: "bg-[color-mix(in_srgb,var(--bad)_7%,transparent)]",
};

/**
 * `onOlder`: the person asked for older calls. Live updates then pause, so the
 * rows they are reading stay where they are.
 */
function Calls({ live, onOlder }: { live: boolean; onOlder: () => void }) {
  const [params, setParams] = useSearchParams();
  // `call`: one call, from Try it's "See it in Activity"; `ts`, its time, makes that a primary-key lookup.
  const filters = { app: params.get("app") ?? "", server: params.get("server") ?? "", tool: params.get("tool") ?? "", result: params.get("result") ?? "", call: params.get("call") ?? "", ts: params.get("ts") ?? "" };
  const qs = new URLSearchParams(Object.entries(filters).filter(([, v]) => v)).toString();
  // Pages chain by cursor: each asks for the calls after the last row of the one before.
  const calls = useInfiniteQuery({
    queryKey: ["calls", qs],
    queryFn: ({ pageParam }) => {
      const page = new URLSearchParams(qs);
      page.set("limit", String(PAGE_SIZE));
      if (pageParam) page.set("cursor", pageParam);
      return get<CallPage>(`/api/activity/calls?${page}`);
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next ?? undefined,
    refetchInterval: live ? LIVE : false,
  });
  const rows = calls.data?.pages.flatMap((p) => p.items);
  const apps = useQuery({ queryKey: ["apps"], queryFn: () => get<AppSummary[]>("/api/apps") });
  const servers = useQuery({ queryKey: ["servers"], queryFn: () => get<ServerSummary[]>("/api/servers") });
  const setFilter = (key: string, value: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  const showAll = () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("call");
        next.delete("ts");
        return next;
      },
      { replace: true },
    );
  // The tool box updates the URL (and so reloads) only after a pause in typing.
  const [tool, setTool] = useState(filters.tool);
  useEffect(() => {
    setTool((typed) => (typed.trim() === filters.tool ? typed : filters.tool)); // e.g. Clear
  }, [filters.tool]);
  useEffect(() => {
    if (tool.trim() === filters.tool) return;
    const timer = window.setTimeout(() => setFilter("tool", tool.trim()), TYPING_DELAY);
    return () => window.clearTimeout(timer);
    // Only a new key press restarts the wait.
  }, [tool]);
  const anyFilter = Object.values(filters).some(Boolean);

  return (
    <>
      <div className="mb-4 grid grid-cols-2 items-end gap-3 lg:grid-cols-[repeat(4,minmax(0,1fr))_auto]">
        <FilterSelect label="App" value={filters.app} onChange={(v) => setFilter("app", v)} options={(apps.data ?? []).map((a) => a.name)} />
        <FilterSelect label="Server" value={filters.server} onChange={(v) => setFilter("server", v)} options={(servers.data ?? []).map((s) => s.name)} />
        <div className="grid gap-1">
          <label htmlFor="f-tool" className="text-[12.5px] text-muted">
            Tool (server's own name)
          </label>
          <Input id="f-tool" mono placeholder="get_ticket" value={tool} onChange={(e) => setTool(e.target.value)} />
        </div>
        <FilterSelect label="Result" value={filters.result} onChange={(v) => setFilter("result", v)} options={Object.keys(RESULTS)} labels={Object.fromEntries(Object.entries(RESULTS).map(([k, v]) => [k, v.label]))} />
        <Button variant="ghost" className="justify-self-start lg:justify-self-auto" onClick={() => setParams(new URLSearchParams(), { replace: true })} disabled={!anyFilter}>
          Clear
        </Button>
      </div>
      {filters.call && (
        <p className="mb-4 flex flex-wrap items-center gap-2 text-[13px] text-muted">
          {/* One flex item: loose text would become its own items, with the gap before the full stop. */}
          <span>
            Showing one call,{" "}
            <span className="whitespace-nowrap">
              <code className="font-mono text-[12.5px] text-ink">{filters.call}</code>.
            </span>{" "}
            It appears a second or two after it ends.
          </span>
          <Button variant="ghost" size="sm" onClick={showAll}>
            Show all calls
          </Button>
        </p>
      )}
      <ErrorBox error={calls.isFetchNextPageError ? null : calls.error} what="Loading the calls" onRetry={() => calls.refetch()} className="mb-4" />
      <Panel className="overflow-hidden">
        {calls.isPending ? (
          <LoadingRows />
        ) : rows?.length === 0 ? (
          anyFilter ? (
            <Empty title="No calls match" text="Nothing matches these filters in the stored calls." action={{ label: "Clear the filters", onClick: () => setParams(new URLSearchParams(), { replace: true }) }} />
          ) : (
            <Empty title="No calls yet" text="Calls appear here a few seconds after an app makes them. Create an app and connect it." action={{ label: "Create an app", to: "/apps/new" , edits: true }} />
          )
        ) : (
          <div aria-label="Calls" className="text-[13.5px]">
            <div aria-hidden="true" className="hidden grid-cols-[110px_minmax(0,1fr)_minmax(0,1.4fr)_140px_80px] gap-3 border-b md:grid border-rule px-4 py-2.5 pl-11 text-[12.5px] font-medium text-muted">
              <span>Time</span>
              <span>App</span>
              <span>Tool</span>
              <span>Result</span>
              <span className="text-right">
                Took
              </span>
            </div>
            <ul className="stagger divide-y divide-rule">
              {rows?.map((c, i) => (
                <li key={c.id} style={{ ["--i" as string]: i % PAGE_SIZE }} data-result={resultKind(c.result) ?? undefined} className={cx("px-4 py-1.5 hover:bg-[var(--row-hover)]", ROW_TINT[resultKind(c.result) ?? "ok"])}>
                  <Accordion
                    summary={
                      <span className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-0.5 md:grid-cols-[110px_minmax(0,1fr)_minmax(0,1.4fr)_140px_80px] md:gap-3">
                        <span className="col-start-1 row-start-1 tabular-nums text-muted md:col-start-auto md:row-start-auto" title={dateTime(c.ts)}>
                          <span className="visually-hidden">Time: </span>
                          {time(c.ts)}
                        </span>
                        <span className="col-start-2 row-start-1 truncate font-mono text-[12.5px] text-ink md:col-start-auto md:row-start-auto">
                          <span className="visually-hidden">App: </span>
                          {c.app ?? "–"}
                        </span>
                        <span className="col-span-3 row-start-2 truncate font-mono text-[12.5px] md:col-span-1 md:row-start-auto">
                          <span className="visually-hidden">Tool: </span>
                          {c.server && <span className="text-muted">{c.server} · </span>}
                          <span className="text-ink">{c.tool ?? "–"}</span>
                          {c.via === "try_it" && (
                            <Badge tone="accent" className="ml-2 font-sans" title="An admin ran this from Try it">
                              Try it
                            </Badge>
                          )}
                        </span>
                        <span className="col-start-3 row-start-1 md:col-start-auto md:row-start-auto">
                          <span className="visually-hidden">Result: </span>
                          <ResultBadge result={c.result} />
                        </span>
                        <span className="hidden text-right tabular-nums text-muted md:block">
                          {c.duration_ms != null ? `${Math.round(c.duration_ms)} ms` : "–"}
                        </span>
                      </span>
                    }
                    bodyClassName="pl-7 pb-2 pt-2"
                  >
                    <dl className="grid grid-cols-[100px_minmax(0,1fr)] gap-x-3 gap-y-1.5 rounded-lg sm:grid-cols-[120px_minmax(0,1fr)] bg-[var(--row-hover)] p-3 text-[13px]">
                      <dt className="text-muted">Detail</dt>
                      <dd className="whitespace-pre-line text-ink">{c.detail || "–"}</dd>
                      <dt className="text-muted md:hidden">Took</dt>
                      <dd className="tabular-nums text-ink md:hidden">{c.duration_ms != null ? `${Math.round(c.duration_ms)} ms` : "–"}</dd>
                      <dt className="text-muted">Server</dt>
                      <dd className="font-mono text-[12.5px] text-ink">{c.server ?? "–"}</dd>
                      {(c.person || c.via === "try_it") && (
                        <>
                          <dt className="text-muted">{c.via === "try_it" ? "Run by" : "Person"}</dt>
                          <dd className="font-mono text-[12.5px] text-ink [overflow-wrap:anywhere]">
                            {c.person ?? "not logged (MCPGW_LOG_PEOPLE=none)"}
                            {c.via === "try_it" && <span className="font-sans text-muted"> · an admin, from Try it</span>}
                          </dd>
                        </>
                      )}
                      <dt className="text-muted">Trace ID</dt>
                      <dd className="flex items-center gap-2">
                        {c.trace_id && c.trace_url ? (
                          <a href={c.trace_url} target="_blank" rel="noopener noreferrer" className="[overflow-wrap:anywhere] font-mono text-[12.5px] text-accent-ink underline underline-offset-2" title="Open the trace in your tracing tool">
                            {c.trace_id}
                          </a>
                        ) : (
                          <code className="[overflow-wrap:anywhere] font-mono text-[12.5px] text-ink">{c.trace_id ?? "–"}</code>
                        )}
                        {c.trace_id && <CopyButton text={c.trace_id} label="Copy" />}
                      </dd>
                      <dt className="text-muted">Gateway copy</dt>
                      <dd className="font-mono text-[12.5px] text-ink">{c.gateway_copy ?? "–"}</dd>
                      <dt className="text-muted">When</dt>
                      <dd className="text-ink">{dateTime(c.ts)}</dd>
                    </dl>
                  </Accordion>
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-rule px-4 py-3 text-[12.5px] text-muted">
              <span aria-live="polite">
                {rows?.length === 1 ? "1 call" : `${rows?.length.toLocaleString()} calls`}
                {calls.hasNextPage ? ", newest first" : ", all of them"}
                {calls.hasNextPage && live && ". Live updates pause while you look at older calls."}
              </span>
              {calls.hasNextPage && (
                <Button
                  variant="quiet"
                  size="sm"
                  busy={calls.isFetchingNextPage}
                  onClick={() => {
                    onOlder();
                    calls.fetchNextPage();
                  }}
                >
                  Load {PAGE_SIZE} more
                </Button>
              )}
            </div>
            <ErrorBox error={calls.isFetchNextPageError ? calls.error : null} what="Loading more calls" onRetry={() => calls.fetchNextPage()} className="m-4" />
          </div>
        )}
      </Panel>
    </>
  );
}

function FilterSelect({ label, value, onChange, options, labels }: { label: string; value: string; onChange: (v: string) => void; options: string[]; labels?: Record<string, string> }) {
  const id = `f-${label.toLowerCase()}`;
  return (
    <div className="grid gap-1">
      <label htmlFor={id} className="text-[12.5px] text-muted">
        {label}
      </label>
      <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">All</option>
        {options.map((o) => (
          <option key={o} value={o}>
            {labels?.[o] ?? o}
          </option>
        ))}
      </Select>
    </div>
  );
}

function Changes({ live }: { live: boolean }) {
  const changes = useQuery({ queryKey: ["changes"], queryFn: () => get<ChangeRow[]>("/api/activity/changes?limit=200"), refetchInterval: live ? LIVE : false });
  return (
    <>
      <ErrorBox error={changes.error} what="Loading the changes" onRetry={() => changes.refetch()} className="mb-4" />
      <Panel className="overflow-hidden">
        {changes.isPending ? (
          <LoadingRows />
        ) : changes.data?.length === 0 ? (
          <Empty title="No changes yet" text="Every change to servers, apps, sign-ins and approvals is recorded here, with who made it." action={{ label: "Add a server", to: "/servers/new" , edits: true }} />
        ) : (
          <ul className="stagger divide-y divide-rule">
            {changes.data?.map((c, i) => (
              <li key={`${c.ts}|${c.action}|${c.kind}|${c.name}`} style={{ ["--i" as string]: i }} className="px-4 py-1.5 hover:bg-[var(--row-hover)]">
                <Accordion
                  summary={
                    <span className="grid grid-cols-1 gap-0.5 text-[13.5px] md:grid-cols-[170px_100px_minmax(0,1fr)] md:items-center md:gap-3">
                      <span className="tabular-nums text-muted">{dateTime(c.ts)}</span>
                      <span className="text-ink">{c.actor}</span>
                      <span className="truncate">
                        <span className="text-muted">{c.action}</span> <span className="text-muted">{c.kind.replace("_", "-")}</span>{" "}
                        <code className="font-mono text-[12.5px] text-ink">{c.name}</code>
                      </span>
                    </span>
                  }
                  bodyClassName="pl-7 pb-2 pt-2"
                >
                  <pre className="overflow-x-auto rounded-lg bg-[var(--row-hover)] p-3 font-mono text-[12px] text-text">{c.after ? JSON.stringify(c.after, null, 2) : "No details."}</pre>
                </Accordion>
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </>
  );
}
