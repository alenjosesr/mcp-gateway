/**
 * Context budget helpers: labels for the levels, token figures, and the rules
 * an app gets when tools are taken out of its list (src/mcpgw/budget.py).
 *
 * Removing a tool never has its own write path: the new rules go through
 * PUT /api/apps/{name}/rules like the rules editor, so the change log and the
 * "tool list changed" notices work as for any rules change.
 */
import type { AppBudget, BudgetLevel, Rule } from "../api/types";
import type { Tone } from "../components/ui/primitives";

export const LEVEL: Record<BudgetLevel, { tone: Tone; label: string }> = {
  ok: { tone: "ok", label: "Light" },
  warn: { tone: "warn", label: "Getting heavy" },
  high: { tone: "bad", label: "Too heavy" },
};

/** "≈840", "≈3.4k", "≈31k": an estimate never pretends to be exact. */
export function approxTokens(n: number): string {
  if (n < 1000) return `≈${n}`;
  return `≈${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
}

/** Removed tools grouped by server: server → original tool names. */
function byServer(b: AppBudget, removed: string[]): Map<string, Set<string>> {
  const out = new Map<string, Set<string>>();
  for (const t of b.tools) {
    if (!removed.includes(t.name)) continue;
    if (!out.has(t.server)) out.set(t.server, new Set());
    out.get(t.server)!.add(t.tool);
  }
  return out;
}

/**
 * The app's rules without some served tools (by the names apps see).
 *
 * A rule with a list loses those tools. An "all-approved" rule becomes a list
 * of every other tool it gives today (`covers`, including tools that are only
 * briefly unlisted), so nothing else is lost. A rule left with no tools is dropped.
 * Everything else about a rule stays as it was, above all its `groups`: a rule
 * for some groups must never turn into a rule for everyone.
 */
export function rulesWithout(b: AppBudget, removed: string[]): Rule[] {
  const gone = byServer(b, removed);
  const covers = new Map(b.servers.map((s) => [s.server, s.covers]));
  const out: Rule[] = [];
  for (const rule of b.rules) {
    const drop = gone.get(rule.server);
    if (!drop) {
      out.push(rule);
      continue;
    }
    const base = rule.tools === "all-approved" ? (covers.get(rule.server) ?? []) : rule.tools;
    const left = base.filter((t) => !drop.has(t));
    if (left.length) out.push({ ...rule, tools: left });
  }
  return out;
}

/** Servers whose "all-approved" rule would turn into a fixed list. */
export function endsAllApproved(b: AppBudget, removed: string[]): string[] {
  const gone = byServer(b, removed);
  const servers = b.rules.filter((r) => r.tools === "all-approved" && gone.has(r.server)).map((r) => r.server);
  return [...new Set(servers)];
}
