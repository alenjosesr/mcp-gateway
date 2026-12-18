/**
 * Entries that come from a source's files in Git (`mcpgw apply`): a badge that
 * names the source, and the rules for what an admin may still do with them
 * (ADR section 7). They are read-only here, with one exception: an admin can
 * switch any entry off, and `apply` never switches it back on. A *pruned*
 * entry (removed from the files) returns through the files; only then may it
 * be deleted here.
 */
import { Badge } from "./ui/primitives";

/** The source of everything made in this UI. */
export const UI_SOURCE = "ui";

export const fromFile = (source: string) => source !== UI_SOURCE;

export function managedText(source: string) {
  return `Managed by ${source}; change it in Git.`;
}

export function SourceBadge({ source }: { source: string }) {
  if (!fromFile(source)) return null;
  return (
    <Badge tone="neutral" title={managedText(source)}>
      Git: {source}
      <span className="visually-hidden">: {managedText(source)}</span>
    </Badge>
  );
}

/** What the on/off switch of a file entry may do, and why not. */
export function switchState(source: string, state: string): { canSwitch: boolean; why?: string } {
  if (!fromFile(source)) return { canSwitch: true };
  if (state === "pruned") return { canSwitch: false, why: `Removed from the files of ${source}. Add it back there to switch it on.` };
  return { canSwitch: true };
}

/** Whether an admin may delete this entry here. */
export function canDelete(source: string, state: string): { ok: boolean; why?: string } {
  if (!fromFile(source) || state === "pruned") return { ok: true };
  return { ok: false, why: `Still in the files of ${source}. Switch it off here, or remove it from the files and apply with --prune.` };
}

export function PrunedBadge({ source }: { source: string }) {
  return (
    <Badge tone="warn" title={`Not in the files of ${source} any more. Add it back there to switch it on, or delete it here.`}>
      pruned
    </Badge>
  );
}
