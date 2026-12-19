/** Overview: "Is anything wrong, and what needs me?" first; numbers second (ADR section 15). */
import { lazy, Suspense, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get } from "../api/client";
import type { NeedsYou, Overview, Stats } from "../api/types";
import { Bars, CallsLegend, WindowPicker, type Window } from "../components/Charts";

const CallsChart = lazy(() => import("../components/CallsChart"));
import { CountUp, ErrorBox, PageHeader, SectionTitle } from "../components/ui/feedback";
import { Accordion } from "../components/ui/overlay";
import { ButtonLink, cx, Dot, LoadingRows, Panel, Skeleton } from "../components/ui/primitives";
import { ago, percent } from "../lib/format";
import { LIVE } from "../lib/live";

const NEED_ACTION: Record<string, { label: string; why: string }> = {
  approvals: { label: "Review", why: "Apps don't see these tools until someone approves them." },
  sign_in: { label: "Fix the sign-in", why: "Calls to the servers that use this sign-in fail until it works again." },
  server: { label: "Open the server", why: "Apps can't use this server's tools right now." },
  left_out: { label: "Open settings", why: "This entry from a file source has a mistake, so the gateway runs without it." },
  key: { label: "Add a new key", why: "When the key expires, the app gets 401. Add a second key, switch the app over, then delete the old one." },
  notify: {
    label: "Open settings",
    why: "Review requests and alerts sent to this channel don't arrive. Check its address in Settings, then send a test.",
  },
  budget: {
    label: "Trim its tools",
    why: "Many clients put every tool into the model's context before the first question, and models choose tools less reliably past about 50. The app's page shows the tools it never calls, ready to remove.",
  },
};

export function OverviewPage() {
  const [window, setWindow] = useState<Window>("1h");
  const overview = useQuery({ queryKey: ["overview"], queryFn: () => get<Overview>("/api/overview"), refetchInterval: LIVE });
  const stats = useQuery({
    queryKey: ["stats", window],
    queryFn: () => get<Stats>(`/api/activity/stats?window=${window}`),
    refetchInterval: LIVE,
  });
  const o = overview.data;
  const allDone = o ? Object.values(o.checklist).every(Boolean) : true;

  return (
    <>
      <PageHeader title="Overview" question="Is anything wrong, and what needs me?" actions={<WindowPicker value={window} onChange={setWindow} />} />
      <ErrorBox error={overview.error} what="Loading the overview" onRetry={() => overview.refetch()} className="mb-6" />

      {o && !allDone && <Checklist o={o} />}

      <section aria-labelledby="needs-you" className="mb-6">
        <Panel className="p-5" strong>
          <SectionTitle id="needs-you" aside={o ? `${o.needs_you.length} open` : undefined}>
            Needs you
          </SectionTitle>
          {!o ? (
            <LoadingRows rows={2} />
          ) : o.needs_you.length === 0 ? (
            <p className="flex items-center gap-2.5 text-ink">
              <Dot tone="ok" pulse /> Nothing needs you right now.
            </p>
          ) : (
            <ul className="stagger divide-y divide-rule">
              {o.needs_you.map((n, i) => (
                <li key={i} style={{ ["--i" as string]: i }} className="py-1.5">
                  <NeedItem item={n} />
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </section>

      <section aria-label="Numbers" className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-3">
        <Stat label="Calls" value={stats.data?.calls} />
        <Stat label="Errors" value={stats.data?.error_rate} format={percent} tone={stats.data && stats.data.error_rate > 0.05 ? "bad" : undefined} sub={stats.data ? `${stats.data.errors.toLocaleString()} ${stats.data.errors === 1 ? "call" : "calls"} failed` : undefined} />
        <Stat
          label="Slowest 5%"
          value={stats.data?.p95_ms ?? undefined}
          empty={stats.data && stats.data.p95_ms === null ? "–" : undefined}
          format={(n) => `${Math.round(n).toLocaleString()} ms`}
          sub="95% of calls were faster"
        />
      </section>

      <div className="mb-6 grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Panel className="p-5">
          <SectionTitle aside={<CallsLegend />}>Calls</SectionTitle>
          <ErrorBox error={stats.error} what="Loading the numbers" />
          {stats.data ? (
            <Suspense fallback={<Skeleton className="h-[200px]" />}>
              <CallsChart stats={stats.data} window={window} />
            </Suspense>
          ) : (
            <Skeleton className="h-[200px]" />
          )}
        </Panel>
        <Panel className="p-5">
          <SectionTitle>By server</SectionTitle>
          <Bars items={stats.data?.by_server ?? []} label="Calls by server" blank="unknown tool" />
          <div className="mt-5">
            <SectionTitle>By app</SectionTitle>
            <Bars items={stats.data?.by_app ?? []} label="Calls by app" blank="no app" />
          </div>
        </Panel>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Panel className="p-5">
          <SectionTitle aside={<Link to="/servers" className="underline-offset-2 hover:underline">All servers</Link>}>Servers</SectionTitle>
          {o ? (
            <ul className="flex flex-wrap gap-x-6 gap-y-2">
              <StatusCount tone="ok" n={o.servers.working ?? 0} label="working" pulse />
              <StatusCount tone="bad" n={o.servers.down ?? 0} label="down" />
              <StatusCount tone="bad" n={o.servers.sign_in_failed ?? 0} label="can't sign in" />
              <StatusCount tone="info" n={o.servers.new ?? 0} label="being checked" />
            </ul>
          ) : (
            <Skeleton />
          )}
          <p className="mt-3 text-[12.5px] text-faint">Servers that are switched on. Drafts and switched-off servers aren't counted.</p>
        </Panel>
        <Panel className="p-5">
          <SectionTitle aside={<Link to="/settings" className="underline-offset-2 hover:underline">Settings</Link>}>Gateway copies</SectionTitle>
          {o ? (
            o.gateways.length ? (
              <ul className="grid gap-1.5">
                {o.gateways.map((g) => (
                  <li key={g.id} className="flex items-center gap-2.5 text-[13px]">
                    <Dot tone="ok" pulse />
                    <span className="truncate font-mono text-ink">{g.id}</span>
                    <span className="text-muted">
                      {g.role} · v{g.version} · seen {ago(g.last_seen_at)}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-muted">No copy reported in the last 2 minutes.</p>
            )
          ) : (
            <Skeleton />
          )}
        </Panel>
      </div>
    </>
  );
}

function NeedItem({ item }: { item: NeedsYou }) {
  const action = NEED_ACTION[item.kind] ?? { label: "Open", why: "" };
  const tone = item.kind === "approvals" ? "info" : item.kind === "key" || item.kind === "left_out" || item.kind === "budget" ? "warn" : "bad";
  return (
    <Accordion
      summary={
        <span className="flex items-center gap-2.5">
          <Dot tone={tone} pulse={tone === "bad"} />
          <span className="text-ink">{item.text}</span>
        </span>
      }
      aside={
        <ButtonLink to={item.link} size="sm" variant="quiet">
          {action.label}
        </ButtonLink>
      }
      asideBelow
      bodyClassName="pl-[30px] pb-2 pt-1 text-[13px] text-muted"
    >
      <p>{action.why}</p>
      {item.since && <p className="mt-1">Since {ago(item.since)}.</p>}
    </Accordion>
  );
}

function Stat({
  label,
  value,
  format,
  sub,
  tone,
  empty,
}: {
  label: string;
  value: number | undefined;
  format?: (n: number) => string;
  sub?: string;
  tone?: "bad";
  empty?: string;
}) {
  return (
    <Panel className="p-5" lift>
      <p className="text-[13px] text-muted">{label}</p>
      {/* A div, not a p: the loading skeleton inside it is a div. */}
      <div className={cx("mt-1 font-display text-[34px] font-extrabold tracking-[-0.03em] tabular-nums", tone === "bad" ? "text-bad" : "text-ink")}>
        {empty ?? (value === undefined ? <Skeleton className="mt-2 h-8 w-24" /> : <CountUp value={value} format={format} />)}
      </div>
      {sub && <p className="text-[12.5px] text-faint">{sub}</p>}
    </Panel>
  );
}

function StatusCount({ tone, n, label, pulse }: { tone: "ok" | "bad" | "info"; n: number; label: string; pulse?: boolean }) {
  return (
    <li className={cx("flex items-center gap-2", n === 0 && "opacity-60")}>
      <Dot tone={n === 0 ? "neutral" : tone} pulse={pulse && n > 0} />
      <span className="font-display text-[20px] font-extrabold tabular-nums text-ink">{n}</span>
      <span className="text-muted">{label}</span>
    </li>
  );
}

function Checklist({ o }: { o: Overview }) {
  const steps = [
    { done: o.checklist.server, label: "Add a server", text: "Enter its address and how the gateway signs in to it.", to: "/servers/new", cta: "Add a server" },
    { done: o.checklist.approved, label: "Approve its tools", text: "Read each tool's description and inputs before apps can see it.", to: "/approvals", cta: "Review tools" },
    { done: o.checklist.app, label: "Create an app", text: "Choose which tools the app may use. You get its key once.", to: "/apps/new", cta: "Create an app" },
    { done: o.checklist.connected, label: "Connect", text: "Paste the settings into Claude Code, Cursor, VS Code or Python, and make a call.", to: "/apps", cta: "Open apps" },
  ];
  const next = steps.findIndex((s) => !s.done);
  return (
    <Panel className="mb-6 p-6" strong aria-labelledby="first-run">
      <h2 id="first-run" className="text-[22px]">
        Get your first app connected
      </h2>
      <p className="mt-1 text-muted">Four steps. Each one is saved as you go.</p>
      <ol className="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {steps.map((s, i) => (
          <li key={s.label} className={cx("relative rounded-xl border p-4", i === next ? "border-accent bg-accent-soft" : "border-rule")}>
            <div className="flex items-center gap-2">
              <span
                className={cx(
                  "grid size-6 place-items-center rounded-full text-[12px] font-semibold",
                  s.done ? "bg-accent text-on-accent" : i === next ? "border border-accent text-accent-ink" : "border border-rule-strong text-muted",
                )}
                aria-hidden="true"
              >
                {s.done ? "✓" : i + 1}
              </span>
              <span className="font-medium text-ink">{s.label}</span>
              <span className="visually-hidden">{s.done ? "(done)" : i === next ? "(next)" : "(to do)"}</span>
            </div>
            <p className="mt-2 text-[13px] text-muted">{s.text}</p>
            {i === next && (
              <ButtonLink to={s.to} size="sm" className="mt-3" edits>
                {s.cta}
              </ButtonLink>
            )}
          </li>
        ))}
      </ol>
      {o.local_setup && (
        <p className="mt-4 text-[13px] text-muted">
          Local setup: two sample servers are running.{" "}
          {o.samples && o.samples.length > 0 ? (
            <>
              The add-server form offers them with their credentials filled in:{" "}
              {o.samples.map((s, i) => (
                <span key={s.name}>
                  {i > 0 && " and "}
                  <code className="text-ink">{s.url}</code>
                </span>
              ))}
              .
            </>
          ) : (
            <>
              Their addresses are <code className="text-ink">http://tickets:9001/mcp</code> and <code className="text-ink">http://docs:9002/mcp</code>; the credentials are in the compose file.
            </>
          )}
        </p>
      )}
    </Panel>
  );
}
