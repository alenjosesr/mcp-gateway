/**
 * Context budget: how much of the model's context this app's tool list takes,
 * and the tools it never calls, with a way to take them out (src/mcpgw/budget.py).
 *
 * Many clients put every tool's name, description and inputs into the model's
 * context before the first question, and models choose tools less reliably
 * past about 30 to 50 of them. The gateway knows exactly what it serves each
 * app and which tools get called, so it can show the cost and trim it.
 *
 * Self-contained on purpose: the app page only places it.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { enc, get, put } from "../api/client";
import type { AppBudget, BudgetLevel, BudgetTool } from "../api/types";
import { approxTokens, endsAllApproved, LEVEL, rulesWithout } from "../lib/budget";
import { ago, dateTime } from "../lib/format";
import { LIVE } from "../lib/live";
import { Table, Td, Th } from "./Table";
import { ErrorBox, Notice, RefreshError } from "./ui/feedback";
import { Accordion, ConfirmDialog, useToast } from "./ui/overlay";
import { Badge, Button, cx, Dot, LoadingRows, Panel } from "./ui/primitives";

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const daysOld = (iso: string) => Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000));

export function ContextBudgetPanel({
  app,
  rulesDirty = false,
  onRulesChanged,
  managedBy,
}: {
  app: string;
  rulesDirty?: boolean;
  onRulesChanged?: () => void;
  /** The source whose files own the app's rules: removing happens in Git, not here. */
  managedBy?: string;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const budget = useQuery({ queryKey: ["budget", app], queryFn: () => get<AppBudget>(`/api/apps/${enc(app)}/budget`), refetchInterval: LIVE });
  const [removing, setRemoving] = useState<string[] | null>(null);

  const remove = useMutation({
    mutationFn: (names: string[]) => put(`/api/apps/${enc(app)}/rules`, rulesWithout(budget.data!, names)),
    onSuccess: async (_, names) => {
      // Wait for the new rules before the page resets its editor to them.
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["app", app] }), queryClient.invalidateQueries({ queryKey: ["budget", app] })]);
      queryClient.invalidateQueries({ queryKey: ["apps"] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
      onRulesChanged?.();
      setRemoving(null);
      toast(`${names.length === 1 ? names[0] : plural(names.length, "tool")} removed from ${app}. The app sees the change within seconds.`);
    },
  });

  const b = budget.data;
  const unused = b?.tools.filter((t) => t.unused) ?? [];
  const toRemove = b && removing ? b.tools.filter((t) => removing.includes(t.name)) : [];
  const turnsIntoList = b && removing ? endsAllApproved(b, removing) : [];
  const open = (names: string[]) => {
    remove.reset();
    setRemoving(names);
  };

  return (
    <Panel className="p-5">
      <Accordion
        heading="h2"
        region
        defaultOpen
        summary={
          <span className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-display text-[17px] font-extrabold tracking-[-0.02em] text-ink">Context budget</span>
            {b && <span className="text-[13px] text-muted">{plural(b.tool_count, "tool")} · {approxTokens(b.tokens)} tokens</span>}
          </span>
        }
        aside={b && <LevelBadge level={b.level} />}
        bodyClassName="pt-3"
      >
        <p className="mb-4 text-[13px] text-muted">What the app's model reads before the first question: every tool's name, description and inputs. Fewer tools leave more room for the work, and the model picks the right one more often.</p>
        {budget.isPending ? (
          <LoadingRows rows={3} />
        ) : budget.isError && !b ? (
          <ErrorBox error={budget.error} what="Loading the context budget" onRetry={() => budget.refetch()} />
        ) : (
          b && (
            <div className="grid gap-5">
              <RefreshError error={budget.error} what="the context budget" className="" />
              {b.state === "off" && <Notice>{app} is switched off, so it gets no tools now. These are the figures for when it is on.</Notice>}
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <Meter label="Tools" value={b.tool_count} warn={b.thresholds.warn.tools} high={b.thresholds.high.tools} format={(n) => n.toLocaleString()} />
                <Meter label="Estimated tokens" value={b.tokens} warn={b.thresholds.warn.tokens} high={b.thresholds.high.tokens} format={approxTokens} />
              </div>
              <Advice b={b} />
              {b.servers.length > 1 && <ByServer b={b} />}
              {b.tool_count === 0 ? (
                <p className="text-[13px] text-muted">This app gets no tools yet. Give it some under What it may use.</p>
              ) : (
                <Unused b={b} unused={unused} blocked={rulesDirty || !!managedBy} managedBy={managedBy} onRemove={open} />
              )}
              {b.tool_count > 0 && <AllTools b={b} />}
              <p className="text-[12.5px] text-faint">
                {b.estimate} Clients that load tool descriptions only when needed, like Claude Code, use less.
              </p>
            </div>
          )
        )}
      </Accordion>

      <ConfirmDialog
        open={!!removing}
        onClose={() => setRemoving(null)}
        onConfirm={() => removing && remove.mutate(removing)}
        busy={remove.isPending}
        title={toRemove.length === 1 ? `Remove ${toRemove[0].name} from ${app}?` : `Remove ${plural(toRemove.length, "tool")} from ${app}?`}
        confirmLabel={turnsIntoList.length ? "Remove and switch to a list" : toRemove.length === 1 ? "Remove tool" : "Remove tools"}
      >
        <p>
          {app} stops seeing {toRemove.length === 1 ? "this tool" : "these tools"} within seconds. That saves {approxTokens(toRemove.reduce((n, t) => n + t.tokens, 0))} tokens. You can give {toRemove.length === 1 ? "it" : "them"} back under What it may use.
        </p>
        {toRemove.length > 1 && (
          <ul className="mt-3 max-h-40 overflow-y-auto rounded-lg border border-rule px-3 py-2 font-mono text-[12.5px] text-ink">
            {toRemove.map((t) => (
              <li key={t.name}>{t.name}</li>
            ))}
          </ul>
        )}
        {turnsIntoList.length > 0 && (
          <div className="mt-3">
            <Notice tone="warn" title={`New tools of ${turnsIntoList.join(" and ")} will no longer be added by themselves`}>
              <p className="text-[13px]">
                {app} gets all approved tools of {turnsIntoList.join(" and ")} today. To leave {toRemove.length === 1 ? "this one" : "these"} out, that rule becomes a list of the tools it has now. Tools approved later must then be added by hand.
              </p>
            </Notice>
          </div>
        )}
        <ErrorBox error={remove.error} what="Removing the tools" className="mt-3" />
      </ConfirmDialog>
    </Panel>
  );
}

function LevelBadge({ level }: { level: BudgetLevel }) {
  const l = LEVEL[level];
  return (
    <Badge tone={l.tone}>
      <Dot tone={l.tone} pulse={level === "high"} /> {l.label}
    </Badge>
  );
}

/**
 * A bar with two marks: where a list gets heavy and where it goes over budget.
 * The scale runs a little past the upper mark, or to the value if it is higher.
 */
function Meter({ label, value, warn, high, format }: { label: string; value: number; warn: number; high: number; format: (n: number) => string }) {
  const max = Math.max(high * 1.25, value);
  const level: BudgetLevel = value > high ? "high" : value > warn ? "warn" : "ok";
  const pct = (n: number) => `${Math.min(100, (n / max) * 100)}%`;
  return (
    <div className="rounded-xl border border-rule p-4">
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-[13px] text-muted">{label}</span>
        <span className={cx("font-display text-[26px] font-extrabold tabular-nums tracking-[-0.03em]", { ok: "text-ink", warn: "text-warn", high: "text-bad" }[level])}>{format(value)}</span>
      </div>
      <div
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={Math.round(max)}
        aria-valuenow={value}
        aria-valuetext={`${format(value)}: ${LEVEL[level].label.toLowerCase()}. Heavy above ${format(warn)}, over budget above ${format(high)}.`}
        className="relative mt-3 h-2 rounded-full bg-[var(--row-hover)]"
      >
        <span
          className={cx("block h-full rounded-full", level === "ok" ? "bg-accent" : level === "warn" ? "bg-warn" : "bg-bad")}
          style={{ width: pct(value), transition: "width .6s var(--ease-out)" }}
        />
        {[warn, high].map((mark) => (
          <span key={mark} className="absolute -top-1 h-4 w-px bg-rule-strong" style={{ left: pct(mark) }} aria-hidden="true" />
        ))}
      </div>
      <div className="relative mt-1.5 h-4 text-[11.5px] tabular-nums text-faint" aria-hidden="true">
        {[warn, high].map((mark) => (
          <span key={mark} className="absolute -translate-x-1/2" style={{ left: pct(mark) }}>
            {format(mark)}
          </span>
        ))}
      </div>
    </div>
  );
}

function Advice({ b }: { b: AppBudget }) {
  if (b.level === "ok") return null;
  const t = b.thresholds[b.level];
  // Say which measure crossed the line: many tools, or a few very long ones.
  const why =
    b.tool_count > t.tools
      ? `Models start choosing tools less reliably past about ${b.thresholds.warn.tools} to ${b.thresholds.high.tools} tools, and clients that load every tool spend context on all of them.`
      : `Clients that load every tool spend about ${approxTokens(b.tokens).slice(1)} tokens of the model's context on these definitions. Long descriptions and schemas cost the most; the biggest tools come first below.`;
  return (
    <Notice tone="warn" title={b.level === "high" ? "This list is too heavy for many clients" : "This list is getting heavy"}>
      <p className="text-[13px]">
        {why} Remove tools the app doesn't call, or split it into apps or server addresses (<code className="font-mono">/mcp/{"{server}"}</code>) that each need less.
      </p>
    </Notice>
  );
}

function ByServer({ b }: { b: AppBudget }) {
  const max = Math.max(1, ...b.servers.map((s) => s.tokens));
  return (
    <div>
      <h3 className="mb-2 text-[14px] font-semibold text-ink">By server</h3>
      <ul className="grid gap-2 stagger" aria-label="Context budget by server">
        {b.servers.map((s, i) => (
          <li key={s.server} style={{ ["--i" as string]: i }} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1">
            <code className="truncate font-mono text-[12.5px] text-ink">{s.server}</code>
            <span className="text-[12.5px] tabular-nums text-muted">
              {plural(s.tools, "tool")} · {approxTokens(s.tokens)} tokens
            </span>
            <span className="col-span-2 h-1.5 overflow-hidden rounded-full bg-[var(--row-hover)]" aria-hidden="true">
              <span className="block h-full rounded-full bg-accent" style={{ width: `${(s.tokens / max) * 100}%`, transition: "width .6s var(--ease-out)" }} />
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Rows shown before "Show all": the biggest unused tools come first. */
const FIRST_ROWS = 6;

function Unused({ b, unused, blocked, managedBy, onRemove }: { b: AppBudget; unused: BudgetTool[]; blocked: boolean; managedBy?: string; onRemove: (names: string[]) => void }) {
  const [all, setAll] = useState(false);
  const days = b.window.days;
  const saved = unused.reduce((n, t) => n + t.tokens, 0);
  const shortWindow = days < b.window.wanted_days;
  const age = daysOld(b.window.app_created_at);
  if (unused.length === 0)
    return (
      <p className="flex items-center gap-2.5 text-[13px] text-ink">
        <Dot tone="ok" /> Every tool was called in the last {plural(days, "day")}.
      </p>
    );
  const shown = all ? unused : unused.slice(0, FIRST_ROWS);
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-[14px] font-semibold text-ink">{b.unused_known ? `Not called in the last ${plural(days, "day")}` : "Not called yet"}</h3>
        {unused.length > 1 && (
          <Button variant="danger" size="sm" disabled={blocked} onClick={() => onRemove(unused.map((t) => t.name))} edits>
            Remove all {unused.length} ({approxTokens(saved)} tokens)
          </Button>
        )}
      </div>
      <p className="mb-2 text-[13px] text-muted">
        {b.unused_known
          ? `${b.app} was served these tools and never called them in the last ${plural(days, "day")}.`
          : `${b.app} is ${age < 1 ? "less than a day" : plural(age, "day")} old, less than the ${days}-day window, so these aren't proven unused yet. Remove them only if you know the app doesn't need them.`}
        {shortWindow && ` Calls are kept for ${plural(days, "day")} (MCPGW_LOG_DAYS), so this looks back ${plural(days, "day")}, not ${b.window.wanted_days}.`}
      </p>
      {blocked && <p className="mb-2 text-[13px] text-warn">{managedBy ? `The rules are managed by ${managedBy}; remove tools in Git.` : "Save or undo your rule changes above first."}</p>}
      <ul className="divide-y divide-rule rounded-xl border border-rule">
        {shown.map((t) => (
          <li key={t.name} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
            <code className="min-w-0 flex-1 truncate font-mono text-[12.5px] text-ink" title={t.name}>
              {t.name}
            </code>
            <span className="text-[12.5px] tabular-nums text-muted">{approxTokens(t.tokens)} tokens</span>
            <Button variant="danger" size="sm" disabled={blocked} edits onClick={() => onRemove([t.name])} aria-label={`Remove ${t.name} from ${b.app}`}>
              Remove
            </Button>
          </li>
        ))}
      </ul>
      {unused.length > FIRST_ROWS && (
        <Button variant="ghost" size="sm" className="mt-1" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${unused.length}`}
        </Button>
      )}
    </div>
  );
}

function AllTools({ b }: { b: AppBudget }) {
  return (
    <Accordion summary={<span className="text-[14px] font-semibold text-ink">All {plural(b.tool_count, "tool")}, by size</span>} bodyClassName="pt-2">
      <Table label={`Tools served to ${b.app}`}>
        <thead>
          <tr>
            <Th>Tool</Th>
            <Th className="text-right">Tokens</Th>
            <Th className="text-right">Calls, {b.window.days} days</Th>
            <Th>Last call</Th>
          </tr>
        </thead>
        <tbody>
          {b.tools.map((t) => (
            <tr key={t.name}>
              <Td primary>
                <code className="font-mono text-[12.5px] text-ink">{t.name}</code>
              </Td>
              <Td className="text-right tabular-nums text-muted">{approxTokens(t.tokens)}</Td>
              <Td className={cx("text-right tabular-nums", t.calls ? "text-ink" : "text-faint")}>{t.calls.toLocaleString()}</Td>
              <Td className="text-muted">{t.last_called_at ? <span title={dateTime(t.last_called_at)}>{ago(t.last_called_at)}</span> : <span className="text-faint">not in {b.window.days} days</span>}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
    </Accordion>
  );
}
