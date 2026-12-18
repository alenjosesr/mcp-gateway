/**
 * Groups on one rule: "only for people in these groups". Groups are matched by
 * the ID the company login sends (Keycloak: the group path, Entra ID: the
 * object ID), so the text field takes IDs, separated by commas.
 */
import { useId, useState } from "react";
import type { Rule } from "../api/types";
import { Checkbox, Input } from "./ui/primitives";

/** "a, b ,c" → ["a", "b", "c"]. */
export const parseGroups = (text: string) => [...new Set(text.split(",").map((g) => g.trim()).filter(Boolean))];

export function RuleGroups({ rule, onChange }: { rule: Rule; onChange: (rule: Rule) => void }) {
  const id = useId();
  const limited = rule.groups != null;
  const [text, setText] = useState((rule.groups ?? []).join(", "));
  // Typed text is kept as typed; a change from outside (undo, reload) replaces it.
  const groups = rule.groups ?? [];
  const typed = parseGroups(text);
  const shown = typed.length === groups.length && typed.every((g, i) => g === groups[i]) ? text : groups.join(", ");
  return (
    <div className="grid gap-2">
      <Checkbox
        label="Only for people in these groups"
        help="Needs a company token with a person. App keys and client-credentials tokens never match such a rule."
        checked={limited}
        onChange={(e) => {
          setText("");
          onChange({ ...rule, groups: e.target.checked ? [] : null });
        }}
      />
      {limited && (
        <div className="grid gap-1 pl-6">
          <label htmlFor={id} className="visually-hidden">
            Group IDs for {rule.server}
          </label>
          <Input
            id={id}
            mono
            placeholder="/support-leads, 4f0c2a1e-…"
            value={shown}
            onChange={(e) => {
              setText(e.target.value);
              onChange({ ...rule, groups: parseGroups(e.target.value) });
            }}
          />
          <p className="text-[12.5px] text-muted">Group IDs as your company login sends them, separated by commas.</p>
        </div>
      )}
    </div>
  );
}

/** Rules limited to groups but naming none; the API refuses them. */
export function emptyGroups(rules: Rule[]): string[] {
  return rules.filter((r) => r.groups != null && r.groups.length === 0).map((r) => r.server);
}
