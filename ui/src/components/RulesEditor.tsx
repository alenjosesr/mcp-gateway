/**
 * Rules editor: per server, "all approved tools" or a chosen list, optionally
 * only for people in some groups (RuleGroups). A server has one rule for
 * everyone, plus any number of rules for groups.
 * Tools come from GET /api/servers/{name}; only approved ones can be picked.
 */
import { useQueries, useQuery } from "@tanstack/react-query";
import { enc, get } from "../api/client";
import type { Rule, ServerDetail, ServerSummary } from "../api/types";
import { RuleGroups } from "./RuleGroups";
import { ChangesData, Notice } from "./ui/feedback";
import { Accordion } from "./ui/overlay";
import { Button, Checkbox, cx, Select } from "./ui/primitives";

export function RulesEditor({ rules, onChange }: { rules: Rule[]; onChange: (r: Rule[]) => void }) {
  const servers = useQuery({ queryKey: ["servers"], queryFn: () => get<ServerSummary[]>("/api/servers") });
  const details = useQueries({
    queries: rules.map((r) => ({ queryKey: ["server", r.server], queryFn: () => get<ServerDetail>(`/api/servers/${enc(r.server)}`) })),
  });
  const used = new Set(rules.map((r) => r.server));
  const set = (i: number, rule: Rule) => onChange(rules.map((r, j) => (j === i ? rule : r)));

  return (
    <div className="grid gap-3">
      {rules.length === 0 && <p className="text-[13px] text-muted">This app may use nothing yet. Add a server below.</p>}
      {rules.map((rule, i) => {
        const detail = details[i]?.data;
        const approved = (detail?.tools ?? []).filter((t) => t.state === "approved");
        const all = rule.tools === "all-approved";
        const chosen = new Set(all ? [] : rule.tools);
        const tools = all ? "all approved tools, including ones approved later" : `${chosen.size} of ${approved.length} approved tools`;
        const summary = rule.groups != null ? `${tools}, only for ${rule.groups.length ? rule.groups.join(", ") : "the groups below"}` : tools;
        return (
          <div key={`${rule.server}-${i}`} className="rounded-xl border border-rule px-4 py-2.5">
            <Accordion
              defaultOpen
              summary={
                <span className="flex flex-wrap items-baseline gap-x-3">
                  <code className="font-mono font-medium text-ink">{rule.server}</code>
                  <span className="text-[13px] text-muted">{summary}</span>
                </span>
              }
              aside={
                <Button variant="ghost" size="sm" onClick={() => onChange(rules.filter((_, j) => j !== i))} aria-label={`Remove ${rule.server}`}>
                  Remove
                </Button>
              }
              bodyClassName="grid gap-3 pb-2 pl-7 pt-3"
            >
              <fieldset className="flex flex-wrap gap-2">
                <legend className="visually-hidden">Which tools of {rule.server}</legend>
                {(
                  [
                    [false, "Chosen tools"],
                    [true, "All approved tools"],
                  ] as const
                ).map(([value, label]) => (
                  <label
                    key={label}
                    className={cx(
                      "flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13px] has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--focus)]",
                      all === value ? "border-accent bg-accent-soft text-ink" : "border-rule text-muted",
                    )}
                  >
                    <input type="radio" name={`scope-${rule.server}-${i}`} checked={all === value} onChange={() => set(i, { ...rule, tools: value ? "all-approved" : [] })} className="accent-[var(--accent)]" />
                    {label}
                  </label>
                ))}
              </fieldset>
              {all && <p className="text-[12.5px] text-muted">Tools approved later are included at once. The approval screen lists this app for each new tool.</p>}
              {!all &&
                (approved.length === 0 ? (
                  <Notice tone="warn">No tool of {rule.server} is approved yet. Approve some first, or choose all approved tools.</Notice>
                ) : (
                  <div className="grid gap-2">
                    <div className="flex gap-3 text-[12.5px]">
                      <button type="button" className="text-accent-ink underline underline-offset-2" onClick={() => set(i, { ...rule, tools: approved.map((t) => t.name) })}>
                        Select all
                      </button>
                      <button type="button" className="text-accent-ink underline underline-offset-2" onClick={() => set(i, { ...rule, tools: approved.filter((t) => !t.may_change_data).map((t) => t.name) })}>
                        Only read-only tools
                      </button>
                    </div>
                    {approved.map((t) => (
                      <div key={t.id} className="min-w-0">
                        <Checkbox
                          label={
                            // The badge wraps under a long name on a phone instead of being cut off.
                            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                              <code className="font-mono text-[12.5px] [overflow-wrap:anywhere]">{t.exposed_name}</code>
                              {t.may_change_data && <ChangesData />}
                            </span>
                          }
                          help={t.description ? t.description.slice(0, 140) + (t.description.length > 140 ? "…" : "") : undefined}
                          checked={chosen.has(t.name)}
                          onChange={(e) => {
                            const next = new Set(chosen);
                            if (e.target.checked) next.add(t.name);
                            else next.delete(t.name);
                            set(i, { ...rule, tools: [...next] });
                          }}
                        />
                      </div>
                    ))}
                  </div>
                ))}
              <RuleGroups rule={rule} onChange={(r) => set(i, r)} />
            </Accordion>
          </div>
        );
      })}
      {(servers.data ?? []).length > 0 && (
        <div className="flex items-center gap-2">
          <label htmlFor="add-rule-server" className="text-[13px] text-muted">
            Add a server
          </label>
          <Select
            id="add-rule-server"
            className="max-w-[260px]"
            value=""
            onChange={(e) =>
              e.target.value && onChange([...rules, used.has(e.target.value) ? { server: e.target.value, tools: [], groups: [] } : { server: e.target.value, tools: [] }])
            }
          >
            <option value="">Choose a server</option>
            {(servers.data ?? []).map((s) => (
              <option key={s.name} value={s.name}>
                {s.name}
                {s.state !== "on" ? ` (${s.state})` : ""}
                {used.has(s.name) ? " (another rule, for groups)" : ""}
              </option>
            ))}
          </Select>
        </div>
      )}
      {servers.data?.length === 0 && <Notice tone="info">There are no servers yet. Add one first.</Notice>}
    </div>
  );
}

/** Rules with "chosen tools" but nothing chosen would give the app nothing; point that out. */
export function emptyRules(rules: Rule[]): string[] {
  return rules.filter((r) => r.tools !== "all-approved" && r.tools.length === 0).map((r) => r.server);
}
