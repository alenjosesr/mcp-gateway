import { cx } from "./ui/primitives";

export type Window = "1h" | "24h" | "7d";
export const WINDOWS: { id: Window; label: string }[] = [
  { id: "1h", label: "1 hour" },
  { id: "24h", label: "24 hours" },
  { id: "7d", label: "7 days" },
];

export function WindowPicker({ value, onChange }: { value: Window; onChange: (w: Window) => void }) {
  return (
    <div role="group" aria-label="Time window" className="glass inline-flex rounded-lg p-0.5">
      {WINDOWS.map((w) => (
        <button
          key={w.id}
          type="button"
          aria-pressed={value === w.id}
          onClick={() => onChange(w.id)}
          className={cx(
            "rounded-md px-3 py-1.5 text-[13px] font-medium transition-colors",
            value === w.id ? "bg-accent text-on-accent" : "text-muted hover:text-ink",
          )}
        >
          {w.label}
        </button>
      ))}
    </div>
  );
}

/**
 * Horizontal bars for "by server" / "by app". The API names the group of calls
 * without a server or app "-"; `blank` is what to show for it instead.
 */
export function Bars({ items, label, blank = "none" }: { items: { name: string; calls: number }[]; label: string; blank?: string }) {
  const max = Math.max(1, ...items.map((i) => i.calls));
  if (!items.length) return <p className="text-[13px] text-faint">No calls yet.</p>;
  return (
    <ul className="grid gap-2 stagger" aria-label={label}>
      {items.map((i, n) => (
        <li key={i.name} style={{ ["--i" as string]: n }} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1">
          {i.name === "-" ? <span className="truncate text-[12.5px] italic text-muted">{blank}</span> : <span className="truncate font-mono text-[12.5px] text-ink">{i.name}</span>}
          <span className="text-[12.5px] tabular-nums text-muted">{i.calls.toLocaleString()}</span>
          <span className="col-span-2 h-1.5 overflow-hidden rounded-full bg-[var(--row-hover)]">
            <span className="block h-full rounded-full bg-accent" style={{ width: `${(i.calls / max) * 100}%`, transition: "width .6s var(--ease-out)" }} />
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The key for the calls chart: which line is which. */
export function CallsLegend() {
  return (
    <ul className="flex items-center gap-4 text-[12.5px] text-muted" aria-label="Chart key">
      <li className="flex items-center gap-1.5">
        <span className="h-[3px] w-4 rounded-full bg-accent" aria-hidden="true" /> Calls
      </li>
      <li className="flex items-center gap-1.5">
        <span className="h-[3px] w-4 rounded-full bg-bad" aria-hidden="true" /> Errors
      </li>
    </ul>
  );
}
