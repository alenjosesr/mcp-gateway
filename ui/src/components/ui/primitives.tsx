/**
 * Small local components in the spirit of shadcn/ui: plain elements, Tailwind
 * classes, no runtime dependency. Every control is a real button, link or input,
 * so keyboard use and screen readers work without extra code.
 */
import {
  forwardRef,
  useEffect,
  useId,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { Link, type LinkProps } from "react-router-dom";
import { useCanEdit, VIEWER_HINT } from "../../lib/role";
import { LockGlyph, useReducedMotion } from "./icons";

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

type Variant = "primary" | "quiet" | "danger" | "ghost";
/** `icon`: a square icon-only button, 44 px on touch screens and 32 px with a mouse. */
type Size = "sm" | "md" | "icon";

// `icon-host`: hovering or focusing the button plays the motion of an Icon inside it (icons.tsx).
const base =
  "icon-host inline-flex items-center justify-center gap-2 rounded-lg font-medium whitespace-nowrap select-none " +
  "transition-[background,border-color,color,filter,transform] duration-150 active:translate-y-px " +
  "disabled:opacity-50 disabled:pointer-events-none";
const variants: Record<Variant, string> = {
  primary: "bg-accent text-on-accent border border-accent hover:brightness-110",
  quiet: "border border-rule-strong text-ink hover:border-accent hover:text-accent-ink bg-transparent",
  danger: "border border-bad text-bad hover:bg-bad-soft bg-transparent",
  ghost: "text-muted hover:text-ink hover:bg-[var(--row-hover)] border border-transparent",
};
const sizes: Record<Size, string> = {
  sm: "h-8 px-3 text-[13px]",
  md: "h-10 px-4 text-sm",
  icon: "size-11 flex-none px-0 text-[13px] [@media(pointer:fine)]:size-8",
};

export function buttonClass(variant: Variant = "primary", size: Size = "md", extra?: string) {
  return cx(base, variants[variant], sizes[size], extra);
}

/**
 * `edits`: the button changes something, so a viewer can't use it (lib/role.tsx).
 * It stays visible and focusable, dimmed, with the reason as its tooltip:
 * `aria-disabled` rather than `disabled`, because a disabled button shows no tooltip.
 */
export const Button = forwardRef<
  HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: Size; busy?: boolean; edits?: boolean }
>(function Button({ variant = "primary", size = "md", busy, className, children, disabled, type, edits, ...rest }, ref) {
  const locked = useLocked(edits);
  return (
    <button
      ref={ref}
      type={locked ? "button" : (type ?? "button")}
      className={buttonClass(variant, size, cx(className, locked && "opacity-60 cursor-not-allowed active:translate-y-0"))}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
      {...(locked && lockedProps)}
    >
      {busy && <Spinner />}
      {locked && size !== "icon" && <LockGlyph />}
      {children}
    </button>
  );
});

/** `edits`: the link leads to a form that changes something, so viewers don't see it. */
export function ButtonLink({
  variant = "primary",
  size = "md",
  className,
  edits,
  ...rest
}: LinkProps & { variant?: Variant; size?: Size; edits?: boolean }) {
  if (useLocked(edits)) return null;
  return <Link className={buttonClass(variant, size, className)} {...rest} />;
}

/** Whether a control marked `edits` is locked for the signed-in person. */
function useLocked(edits: boolean | undefined): boolean {
  const canEdit = useCanEdit();
  return !!edits && !canEdit;
}

/** What a locked control gets instead of its own click handler and title. */
const lockedProps = {
  "aria-disabled": true,
  title: VIEWER_HINT,
  onClick: (e: { preventDefault: () => void }) => e.preventDefault(),
} as const;

export function Spinner({ className }: { className?: string }) {
  return (
    <svg className={cx("spinner size-4 animate-spin", className)} viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeOpacity=".25" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

const inputBase =
  "w-full rounded-lg border border-rule-strong bg-[var(--glass-strong)] px-3 text-ink placeholder:text-faint " +
  "focus:border-accent focus:outline-none focus-visible:outline-2 focus-visible:outline-[var(--focus)] " +
  "aria-[invalid=true]:border-bad disabled:opacity-60";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & { mono?: boolean }>(
  function Input({ className, mono, ...rest }, ref) {
    return <input ref={ref} className={cx(inputBase, "h-10", mono && "font-mono text-[13px]", className)} {...rest} />;
  },
);

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement> & { mono?: boolean }>(
  function Textarea({ className, mono, ...rest }, ref) {
    return <textarea ref={ref} className={cx(inputBase, "py-2 min-h-24", mono && "font-mono text-[12px]", className)} {...rest} />;
  },
);

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(function Select(
  { className, ...rest },
  ref,
) {
  return <select ref={ref} className={cx(inputBase, "h-10 pr-8", className)} {...rest} />;
});

/** A labelled form field. The label, help and error are wired to the control with ids. */
export function Field({
  label,
  help,
  error,
  children,
  optional,
  className,
}: {
  label: ReactNode;
  help?: ReactNode;
  error?: ReactNode;
  optional?: boolean;
  className?: string;
  children: (props: { id: string; "aria-describedby"?: string; "aria-invalid"?: boolean }) => ReactNode;
}) {
  const id = useId();
  const helpId = help ? `${id}-help` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [helpId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <div className={cx("grid gap-1.5", className)}>
      <label htmlFor={id} className="text-[13px] font-medium text-ink">
        {label}
        {optional && <span className="ml-1.5 font-normal text-faint">optional</span>}
      </label>
      {children({ id, "aria-describedby": describedBy, "aria-invalid": error ? true : undefined })}
      {help && (
        <p id={helpId} className="text-[12.5px] text-muted">
          {help}
        </p>
      )}
      {error && (
        <p id={errorId} className="text-[12.5px] text-bad whitespace-pre-line">
          {error}
        </p>
      )}
    </div>
  );
}

export function Checkbox({
  label,
  help,
  className,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & { label: ReactNode; help?: ReactNode }) {
  const id = useId();
  return (
    <div className={cx("flex items-start gap-2.5", className)}>
      <input id={id} type="checkbox" className="mt-0.5 size-4 flex-none accent-[var(--accent)]" {...rest} />
      <label htmlFor={id} className="min-w-0 text-[13px] leading-snug">
        <span className="text-ink">{label}</span>
        {help && <span className="block text-muted text-[12.5px]">{help}</span>}
      </label>
    </div>
  );
}

/**
 * On/off switch: a real button with role="switch", so Space and Enter toggle it
 * and screen readers hear "on" or "off". The accent fills the track behind the
 * thumb as it slides, and the dot in the thumb turns into a tick.
 *
 * - `busy`: the change is saving. The switch shows where it is going (the
 *   thumb already moved), a ring turns in the thumb, and clicks wait; it stays
 *   focusable, so keyboard users don't lose their place.
 * - `disabled`, or `edits` for a viewer: dimmed, with a padlock in the thumb.
 *   A viewer's switch stays focusable with the reason as its tooltip, like `Button`.
 * - On touch screens its target is 44 px tall (index.css, `.switch`).
 */
export function Switch({
  checked,
  onChange,
  label,
  disabled,
  busy,
  edits,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  disabled?: boolean;
  busy?: boolean;
  edits?: boolean;
}) {
  const locked = useLocked(edits);
  const reduced = useReducedMotion();
  // Where a click asked to go, shown while the change saves.
  const [want, setWant] = useState<boolean | null>(null);
  useEffect(() => {
    if (!busy) setWant(null);
  }, [busy, checked]);
  const shown = busy && want !== null ? want : checked;
  const padlock = locked || !!disabled;
  return (
    <button
      type="button"
      role="switch"
      aria-checked={shown}
      aria-label={label}
      aria-busy={busy || undefined}
      disabled={disabled}
      data-busy={busy || undefined}
      data-locked={padlock || undefined}
      onClick={() => {
        if (busy) return;
        setWant(!checked);
        onChange(!checked);
      }}
      {...(locked && lockedProps)}
      className={cx("switch", !reduced && "switch-anim")}
    >
      <span className="switch-fill" aria-hidden="true" />
      <span className="switch-thumb" aria-hidden="true">
        {padlock ? (
          <LockGlyph className="size-[11px]" />
        ) : (
          <svg viewBox="0 0 12 12" className="switch-glyph">
            <circle className="sw-dot" cx="6" cy="6" r="1.6" />
            <path className="sw-tick" pathLength={1} d="M3.4 6.3 5.2 8.1 8.7 4.3" />
          </svg>
        )}
      </span>
    </button>
  );
}

export type Tone = "ok" | "warn" | "bad" | "info" | "neutral" | "accent";

const toneClass: Record<Tone, string> = {
  ok: "text-ok bg-ok-soft border-[color-mix(in_srgb,var(--ok)_30%,transparent)]",
  warn: "text-warn bg-warn-soft border-[color-mix(in_srgb,var(--warn)_30%,transparent)]",
  bad: "text-bad bg-bad-soft border-[color-mix(in_srgb,var(--bad)_30%,transparent)]",
  info: "text-info bg-info-soft border-[color-mix(in_srgb,var(--info)_30%,transparent)]",
  neutral: "text-muted bg-[var(--row-hover)] border-rule",
  accent: "text-accent-ink bg-accent-soft border-[color-mix(in_srgb,var(--accent)_30%,transparent)]",
};

export function Badge({ tone = "neutral", children, className, title }: { tone?: Tone; children: ReactNode; className?: string; title?: string }) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center gap-1.5 rounded-md border px-1.5 py-px text-[12px] font-medium whitespace-nowrap",
        toneClass[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/**
 * A status dot. `pulse`: a soft ring goes out from it (alive). `breathe`: the
 * dot itself slowly swells and fades (being checked, waiting). `fast`: a quicker ring.
 */
export function Dot({ tone, pulse, fast, breathe, label }: { tone: Tone; pulse?: boolean; fast?: boolean; breathe?: boolean; label?: string }) {
  const color: Record<Tone, string> = {
    ok: "text-ok",
    warn: "text-warn",
    bad: "text-bad",
    info: "text-info",
    neutral: "text-faint",
    accent: "text-accent",
  };
  return (
    <span className={cx("dot", color[tone], pulse && "pulse", fast && "pulse-fast", breathe && "breathe")} role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true} />
  );
}

export function Panel({
  children,
  className,
  strong,
  lift,
  as: As = "section",
  ...rest
}: {
  children: ReactNode;
  className?: string;
  strong?: boolean;
  lift?: boolean;
  as?: "section" | "div" | "article" | "aside";
  "aria-labelledby"?: string;
  "aria-label"?: string;
}) {
  return (
    <As className={cx("glass", strong && "glass-strong", lift && "lift", className)} {...rest}>
      {children}
    </As>
  );
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <code className={cx("font-mono text-[12.5px] text-ink [overflow-wrap:anywhere]", className)}>{children}</code>;
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded border border-rule-strong px-1 text-[11px] text-muted">{children}</kbd>;
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("shimmer h-4", className)} aria-hidden="true" />;
}

export function LoadingRows({ rows = 4 }: { rows?: number }) {
  return (
    <div className="grid gap-3 p-5" role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className={i % 2 ? "w-2/3" : "w-full"} />
      ))}
    </div>
  );
}
